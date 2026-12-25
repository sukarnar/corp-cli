"""The example MCP server that uses a web browser. Most tests need Edge and pyagentbrowser."""

import base64
import importlib.util
import json
import re
import shutil
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

import pytest
from test_llmc import isolated, run  # noqa: F401
from test_tools import llm, work, write_user  # noqa: F401

SERVER = Path(__file__).parent.parent / "examples" / "mcp" / "browser_server.py"
spec = importlib.util.spec_from_file_location("browser_server", SERVER)
server = importlib.util.module_from_spec(spec)
spec.loader.exec_module(server)

EDGE = server.find_edge()
real = pytest.mark.skipif(
    not (EDGE and importlib.util.find_spec("agentbrowser")), reason="needs Edge and pyagentbrowser"
)


@pytest.mark.parametrize(
    ("url", "ok"),
    [
        ("https://a.example/x", True),
        ("http://A.EXAMPLE:8080/", True),
        ("https://b.example", True),
        ("https://x.y.b.example/", True),
        ("https://x.a.example/", False),
        ("https://notb.example/", False),
        ("https://a.example.evil.test/", False),
        ("https://evil.test/?a.example", False),
        ("https://a.example@evil.test/", False),
        ("file:///C:/a.example", False),
        ("ftp://a.example/", False),
        ("javascript:alert(1)//a.example", False),
        ("https://[bad", False),
        ("", False),
    ],
)
def test_allowed_sites(url, ok):
    assert server.is_allowed(url, ["a.example", "*.b.example"]) is ok


@pytest.mark.parametrize(
    "url", ["evil.test", "https://evil.test\\@a.example/", "https://evil.test@a.example/", "file:///x"]
)
def test_other_addresses_never_start_a_browser(url):
    web = server.Web(["a.example"], None, True)
    text, failed = web.call("browser_navigate", {"url": url})
    assert failed and "Allowed: a.example" in text


@pytest.mark.parametrize("value", ["https://a.example", "a.example/x", "*", "*.", "a.example,b", ""])
def test_bad_allow_value(value):
    done = subprocess.run([sys.executable, str(SERVER), "--allow", value], capture_output=True, input=b"")
    assert done.returncode == 2 and b"give only the name of a site" in done.stderr


def test_allow_is_required():
    done = subprocess.run([sys.executable, str(SERVER)], capture_output=True, input=b"")
    assert done.returncode == 2 and b"--allow" in done.stderr


def test_agents_name_every_tool():
    site_agents = [(name, {"load_skill"}) for name in ("servicenow", "flexdeploy", "travel")]
    for agent, more in (("browser", set()), *site_agents):
        text = (SERVER.parent.parent / "agents" / f"{agent}.md").read_text(encoding="utf-8")
        listed = text.split("tools: ")[1].split("\n")[0].split(", ")
        assert set(listed) == {f"web_{name}" for name in server.TOOLS} | more


@real
def test_never_use(sites):
    w = server.Web(["site.localhost"], EDGE, True, never_use=("approve", "Reject", "Force", "PROD"))
    try:
        go(w, sites[0].url + "/deploy")
        refs = {r.name: k for k, r in w.seen.refs.items()}
        for name in ("Approve", "Reject it", "Force Deploy", "Force", "Approve all", "PROD"):
            text, failed = w.call("browser_click", {"target": refs[name], "element": name})
            assert failed and "never allowed" in text, name
        nameless = [(k, r.role) for k, r in w.seen.refs.items() if not r.name and r.role in ("button", "generic")]
        assert len(nameless) >= 2  # an icon, and a row around a Reject button
        for target, role in nameless:
            name = w.seen.refs[target].inner_text().strip() or role
            text, failed = w.call("browser_click", {"target": target, "element": name})
            assert failed and "refused" in text, text
        text, failed = use(w, "browser_type", "Environment", text="PROD")
        assert failed and "'PROD'" in text
        text, failed = use(w, "browser_type", "Notes", text="x", submit=True)
        assert failed and "search fields" in text
        assert w.browser.page.title() == "Deploy"  # nothing got through
        # Everything else still works, also next to something that is ruled out.
        for name, title in [("Tasks", "menu"), ("Approval history [ref=e1]", "fine"), ("Submit", "submitted")]:
            text, failed = use(w, "browser_click", name)
            assert not failed and f"Title: {title}" in text, text
        assert not use(w, "browser_click", "Environment")[1]
        assert not use(w, "browser_type", "Environment", text="TEST")[1]
        assert not use(w, "browser_type", "Notes", text="PROD later")[1]
        assert "/two?q=x" in use(w, "browser_type", "Projects2", text="x", submit=True)[0]
    finally:
        w.close()


@real
def test_read_only(sites):
    w = server.Web(["site.localhost"], EDGE, True, True, ("Approval history [ref=e1]", "Reject it"), ("Reject",))
    try:
        go(w, sites[0].url + "/deploy")
        for name in ("Submit", "Send", "Archive", "Force Deploy", "Approve"):
            text, failed = use(w, "browser_click", name)
            assert failed and "read-only" in text, name
        assert "never allowed" in use(w, "browser_click", "Reject it")[0]  # stronger than --may-use
        for name, value in [("Notes", "x"), ("Environment", "TEST")]:
            text, failed = use(w, "browser_type", name, text=value)
            assert failed and "read-only" in text
        assert w.browser.page.title() == "Deploy"
        for name, title in [("Tasks", "menu"), ("Execution", "tab"), ("Approval history [ref=e1]", "fine")]:
            assert f"Title: {title}" in use(w, "browser_click", name)[0]
        assert "Page two" in use(w, "browser_click", "Projects")[0]
        go(w, sites[0].url + "/deploy")
        assert "/two?q=x" in use(w, "browser_type", "Projects2", text="x", submit=True)[0]
    finally:
        w.close()


def size(data):
    assert data.startswith(b"\x89PNG")
    return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")


@real
def test_screenshots_without_a_window(sites, tmp_path):
    folder = tmp_path / "pictures"
    w = server.Web(["site.localhost"], EDGE, True, pictures=folder)
    call = lambda **a: server.answer(  # noqa: E731
        w, {"method": "tools/call", "params": {"name": "browser_screenshot", "arguments": a}}
    )["result"]
    try:
        assert call()["isError"] and not folder.exists()
        go(w, sites[0].url + "/long")
        assert not folder.exists()  # only when asked
        small = call(name="../../evil: name")
        text, picture = small["content"]
        path = Path(text["text"].splitlines()[0].removeprefix("Saved "))
        assert path.parent == folder and path.name.endswith("-evil-name.png")
        assert base64.b64decode(picture["data"]) == path.read_bytes()
        width, height = size(path.read_bytes())
        big = call(full_page=True)
        assert "-Long" in big["content"][0]["text"]
        assert size(base64.b64decode(big["content"][1]["data"]))[1] > 3 * height and width > 500
        call(name="same"), call(name="same")
        assert len(list(folder.iterdir())) == 4
        assert "Title: pressed" in use(w, "browser_click", "Last button")[0]  # the page still works
        assert len(server.answer(w, {"method": "tools/call", "params": {"name": "browser_snapshot"}})["result"]["content"]) == 1
    finally:
        w.close()


@real
def test_a_picture_of_every_step(sites, tmp_path):
    w = server.Web(["site.localhost"], EDGE, True, pictures=tmp_path / "p", every_step=True)
    try:
        assert go(w, sites[0].url + "/").startswith("Screenshot: ")
        assert not use(w, "browser_click", "Two")[1]
        w.call("browser_snapshot", {})
        names = sorted(f.name for f in (tmp_path / "p").iterdir())
        assert len(names) == 2 and "Start" in names[0] and "Second" in names[1]
        assert w.picture == b""
    finally:
        w.close()


def test_whole_words_only():
    assert server.mentions("Force  Deploy", "force") and server.mentions("a force_deploy", "Force")
    assert server.mentions("Run\u00a0Now", "run now") and server.mentions("PROD-1", "prod")
    assert not server.mentions("Approval", "approve") and not server.mentions("Enforce", "force")


def test_surroundings_ignore_names_that_look_like_refs():
    tree = '- link "x [ref=e2]" [ref=e1]\n- button "Pay \\" [ref=e2]" [ref=e3]\n  - image [ref=e2]\n- link "z" [ref=e22]'
    assert server.surroundings(tree, "e2") == (["  - image [ref=e2]"], ['- button "Pay \\" [ref=e2]" [ref=e3]'])
    assert server.surroundings(tree, "e9") is None


def test_the_model_is_told_the_limits():
    web = server.Web(["a.example"], None, True, True, (), ("Approve",))
    told = {t["name"]: t["description"] for t in server.answer(web, {"method": "tools/list"})["result"]["tools"]}
    assert "Read-only" in told["browser_click"] and "Never allowed: Approve" in told["browser_type"]
    assert "Read-only" not in told["browser_snapshot"]


@pytest.mark.parametrize(
    ("more", "problem"),
    [
        (["--may-use", "Reports"], "needs --read-only"),
        (["--never-use", " "], "give the name of"),
        (["--read"], "unrecognized"),
    ],
)
def test_bad_limits(more, problem):
    command = [sys.executable, str(SERVER), "--allow", "a.example", *more]
    done = subprocess.run(command, capture_output=True, input=b"", text=False)
    assert done.returncode == 2 and problem in done.stderr.decode() and "usage" not in done.stderr.decode()


def test_an_address_instead_of_a_site():
    command = [sys.executable, str(SERVER), "--allow", "https://Deploy.corp.example:8000/flexdeploy"]
    done = subprocess.run(command, capture_output=True, input=b"")
    assert done.returncode == 2 and b"such as deploy.corp.example" in done.stderr


@pytest.mark.parametrize("skill", ["flexdeploy", "travel"])
def test_skill_names_real_tools(skill):
    text = (SERVER.parent.parent / "skills" / skill / "SKILL.md").read_text(encoding="utf-8")
    assert set(re.findall(r"web_(browser_\w+)", text)) == set(server.TOOLS)


def test_never_downloads_a_browser():
    web = server.Web(["a.example"], None, True)
    if importlib.util.find_spec("agentbrowser"):
        text, failed = web.call("browser_navigate", {"url": "a.example"})
        assert failed and "Edge was not found" in text


PAGES = {
    "/": """<title>Start</title><h1>Welcome</h1><a href=/two>Two</a><a href=/two target=_blank>Tab</a>
        <button onclick="window.open('/two')">Popup</button>
        <button onclick="document.title = confirm('Delete it?')">Remove</button>
        <label>Name <input id=n></label><label>Secret <input type=password></label>
        <label>Card number <input autocomplete="billing cc-number"></label><label>Code <input autocomplete=cc-csc></label>
        <select aria-label=Size><option>small<option>large</select>
        <form action=/two><input aria-label=Search name=q></form>
        <div style=cursor:pointer onclick="document.title='card'">Card</div>
        <button onclick="setTimeout(() => document.body.append('Finished'), 700)">Slow</button>""",
    "/two": "<title>Second</title><p>Page two</p>",
    "/long": "<title>Long</title>" + "".join(f"<p>Row {i} {'x' * 90}</p>" for i in range(300))
    + "<button onclick=\"document.title='pressed'\">Last button</button>",
    "/deploy": """<title>Deploy</title><nav><button aria-haspopup=true onclick="document.title='menu'">Tasks</button>
        <a href=/two>Projects</a><a href=# onclick="document.title='bad'">Archive</a></nav>
        <div role=tab tabindex=0 onclick="document.title='tab'">Execution</div>
        <button aria-label=Approve onclick="document.title='bad'"><img alt=ok width=20 height=20></button>
        <button onclick="document.title='bad'"><i style="display:block;width:20px;height:20px"></i></button>
        <button onclick="document.title='bad'"><span>Re</span><span>ject</span> it</button>
        <button onclick="document.title='bad'"><span tabindex=0 style=cursor:pointer onclick=1>Force</span></button>
        <label><input type=checkbox onclick="document.title='bad'">Force Deploy</label>
        <div style=cursor:pointer onclick="document.title='bad'">Row <button>Reject</button></div>
        <button onclick="document.title='fine'">Approval history [ref=e1]</button>
        <button onclick="document.title='submitted'">Submit</button>
        <select aria-label=Environment><option>TEST<option>PROD</select>
        <form action=/two><input aria-label=Notes name=n><button>Send</button></form>
        <form action=/two><input type=search aria-label=Projects2 name=q></form>
        <iframe srcdoc="<button onclick=&quot;top.document.title='bad'&quot;>Approve all</button>"></iframe>""",
    "/frames": "<title>Frames</title><a href=/two target=main>Into frame</a><iframe name=main></iframe>"
    "<iframe srcdoc='<a href=/two target=_top>Out of frame</a>'></iframe>",
}


class Site(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.seen.append(self.path)
        if self.path == "/away":
            self.send_response(302)
            self.send_header("Location", self.server.trap + "/redirect")
            return self.end_headers()
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        path = self.path.split("?")[0]
        body = PAGES.get(path) or NOW.get(path, "")
        if path in NOW and path != "/form" and not self.server.signed_in:
            body = "<title>Sign in</title><label>Password <input type=password></label>"
        if path == "/save":
            data = self.rfile.read(int(self.headers["Content-Length"])).decode()
            self.server.saved.append(parse_qs(data))
            body = "<p>INC0010002 was created</p>"
        if self.path == "/bad":
            t = self.server.trap
            body = f"""<img src={t}/img><iframe src={t}/frame></iframe><a href={t}/link>Out</a>
                <form method=post action={t}/form><button>Post</button></form>
                <button onclick="window.open('{t}/open')">Open</button>
                <script>fetch('{t}/fetch'); navigator.sendBeacon('{t}/beacon', 'x');
                new WebSocket('{t}/ws'.replace('http', 'ws'))</script>"""
        self.wfile.write(b"<meta charset=utf-8>" + body.encode())

    do_POST = do_GET

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def sites():
    trap, good = (ThreadingHTTPServer(("127.0.0.1", 0), Site) for _ in range(2))
    for s in (trap, good):
        s.seen = []
        threading.Thread(target=s.serve_forever, daemon=True).start()
    good.trap = trap.trap = f"http://trap.localhost:{trap.server_port}"
    good.url = f"http://site.localhost:{good.server_port}"
    yield good, trap
    for s in (trap, good):
        s.shutdown()
        s.server_close()


@pytest.fixture(scope="module")
def web():
    w = server.Web(["site.localhost"], EDGE, True)
    yield w
    w.close()


def go(web, url):
    text, failed = web.call("browser_navigate", {"url": url})
    assert not failed, text
    return text


def use(web, tool, name, **more):
    target = next(k for k, r in web.seen.refs.items() if name in (r.name, r.name or r.inner_text().strip()))
    return web.call(tool, {"target": target, "element": name, **more})


@real
def test_reads_and_clicks(web, sites):
    text = go(web, sites[0].url + "/")
    assert "Title: Start" in text and "Welcome" in text
    for name in ("Two", "Tab", "Popup"):  # a new tab opens in the same one
        text, failed = use(web, "browser_click", name)
        assert not failed and "Page two" in text
        assert "Title: Start" in web.call("browser_navigate_back", {})[0]
    assert "Title: card" in use(web, "browser_click", "Card")[0]
    use(web, "browser_click", "Slow")
    assert "Finished" in web.call("browser_wait_for", {"text": "Finished"})[0]


@real
def test_types_but_not_passwords_or_cards(web, sites):
    go(web, sites[0].url + "/")
    assert "Ann" in use(web, "browser_type", "Name", text="Ann")[0]
    text, failed = use(web, "browser_type", "Secret", text="hunter2")
    assert failed and "passwords" in text
    for field in ("Card number", "Code"):
        text, failed = use(web, "browser_type", field, text="4111")
        assert failed and "card details" in text
    use(web, "browser_type", "Size", text="large")
    assert web.browser.page.evaluate("document.querySelector('select').value") == "large"
    text, failed = use(web, "browser_type", "Search", text="cat", submit=True)
    assert "/two?q=cat" in text


@real
def test_questions_get_no(web, sites):
    go(web, sites[0].url + "/")
    text, failed = use(web, "browser_click", "Remove")
    assert not failed and '"Delete it?"' in text and "Title: false" in text


@real
def test_approval_names_the_real_element(web, sites):
    go(web, sites[0].url + "/")
    target = next(k for k, r in web.seen.refs.items() if r.name == "Remove")
    text, failed = web.call("browser_click", {"target": target, "element": "Two"})
    assert failed and 'button "Remove"' in text
    web.browser.page.evaluate("document.querySelectorAll('button')[1].textContent = 'Pay'")
    text, failed = web.call("browser_click", {"target": target, "element": "Remove"})
    assert failed and "has changed" in text and '"Pay"' in text
    assert web.call("browser_click", {"target": "e999", "element": "x"})[1]


@real
def test_nothing_reaches_other_sites(web, sites):
    good, trap = sites
    text = go(web, good.url + "/bad")
    assert f"trap.localhost:{trap.server_port}" in text  # the user learns what was left out
    for name in ("Out", "Post", "Open"):
        go(web, good.url + "/bad")
        text, failed = use(web, "browser_click", name)
        assert failed and "not on an allowed site" in text, name
    assert web.call("browser_navigate", {"url": good.url + "/away"})[1]
    assert "Welcome" in go(web, good.url + "/")  # still usable
    web.call("browser_wait_for", {"time": 1})
    assert trap.seen == []


def test_long_pages_come_in_parts():
    lines = [f"- row {i} " + "x" * 100 for i in range(1000)]
    parts = server.split("\n".join(lines))
    assert len(parts) > 5 and all(len(p) <= server.PART for p in parts)
    assert "".join(parts) == "\n".join(lines)
    assert len(server.split("y" * 50_000)[-1]) <= server.PART
    text = server.around("\n".join(lines), "ROW 500 ")
    assert "row 497 " in text and "row 505 " in text and "row 510 " not in text
    assert "nothing on this page" in server.around("a", "b")


@real
def test_reads_and_uses_the_end_of_a_long_page(web, sites):
    text = go(web, sites[0].url + "/long")
    assert "part 1 of" in text and "Last button" not in text
    text = web.call("browser_snapshot", {"find": "last button"})[0]
    assert "Last button" in text and "Row 5 " not in text
    assert "Last button" in web.call("browser_snapshot", {"part": 3})[0]
    assert "Title: pressed" in use(web, "browser_click", "Last button")[0]
    assert web.call("browser_snapshot", {"part": 99})[1]


@real
def test_frames_keep_working(web, sites):
    go(web, sites[0].url + "/frames")
    text, failed = use(web, "browser_click", "Into frame")
    assert not failed and "Title: Frames" in text and "Page two" in text
    text, failed = use(web, "browser_click", "Out of frame")
    assert not failed and "Title: Second" in text


# A tiny ServiceNow: a sign-in on another site, a list, and a form in a frame.
NOW = {
    "/incident_list.do": "<title>Incidents</title><p>All&gt;Active = true</p><table><tr><td><a href=/incident.do?n=1>INC0010001</a><td>VPN is slow</table>",
    "/incident.do": """<title>Incident</title><iframe name=gsft_main src=/form></iframe>""",
    "/form": """<form method=post action=/save target=gsft_main><label>Short description <input name=short></label>
        <label>Description <textarea name=text></textarea></label>
        <select aria-label=Urgency name=urgency><option value=3>3 - Low<option value=1>1 - High</select><button>Submit</button></form>
        <script>let dirty = false; oninput = () => dirty = true; onsubmit = () => { dirty = false };
        top.onbeforeunload = e => { if (dirty) { e.preventDefault(); return 'x' } }</script>""",
}


@real
def test_a_ticket_from_sign_in_to_submit(web, sites):
    good, _ = sites
    good.saved, good.signed_in = [], False
    text = go(web, good.url + "/incident_list.do?sysparm_query=active=true^caller_id=javascript:gs.getUserID()")
    assert "Sign in" in text and "INC0010001" not in text
    good.signed_in = True  # the user does this in the window
    text = go(web, good.url + "/incident_list.do?sysparm_query=active=true^caller_id=javascript:gs.getUserID()")
    assert "INC0010001" in text and "INC0010002" not in text
    go(web, good.url + "/incident.do?sys_id=-1")
    use(web, "browser_type", "Short description", text="Printer größe 3 fails")
    use(web, "browser_type", "Description", text="Since today.\nError 42")
    use(web, "browser_type", "Urgency", text="1 - High")
    assert good.saved == []
    text, failed = use(web, "browser_click", "Submit")
    assert not failed and "INC0010002" in text
    assert good.saved == [{"short": ["Printer größe 3 fails"], "text": ["Since today.\r\nError 42"], "urgency": ["1"]}]
    go(web, good.url + "/incident.do?sys_id=-1")
    use(web, "browser_type", "Short description", text="Never sent")
    assert "Page two" in go(web, good.url + "/two")  # as the skill says: gone, without a question
    assert len(good.saved) == 1


@real
def test_leaves_nothing_behind(sites):
    w = server.Web(["site.localhost"], EDGE, True)
    go(w, sites[0].url + "/")
    folder = Path(w.folder)
    assert any(folder.glob("agent-browser-chrome-*"))  # the profile is in there
    w.close()
    assert not folder.exists()
    assert w.call("browser_snapshot", {})[1]
    go(w, sites[0].url + "/")  # and it can start again
    w.close()


@real
def test_works_through_llmc(llm, sites, tmp_path):  # noqa: F811
    command = [sys.executable, str(SERVER), "--allow", "site.localhost", "--headless"]
    write_user(tmp_path, f"[mcp.web]\ncommand = {json.dumps(command)}")
    before = set(Path(server.TEMP).glob("llmc-web-*"))
    script = [("web_browser_navigate", {"url": sites[0].url + "/"})], [("web_browser_snapshot", {})]
    allow = ["--allow", "web_browser_navigate", "--allow", "web_browser_snapshot"]
    (code, _, _), results = llm(*script, "ok", args=("ask", "go", "--tools", *allow))
    assert code == 0 and len(results) == 2
    assert all("Welcome" in r for r in results)
    assert set(Path(server.TEMP).glob("llmc-web-*")) <= before


@real
@pytest.mark.parametrize(
    ("agent", "rule", "path", "seen"),
    [
        ("servicenow", "Before you save", "/incident_list.do?sysparm_query=number=INC0010001", "VPN is slow"),
        ("flexdeploy", "Before you submit", "/two", "Page two"),
        ("travel", "Before the user pays", "/two", "Page two"),
    ],
)
def test_site_agent_through_llmc(llm, sites, tmp_path, agent, rule, path, seen):  # noqa: F811
    good, _ = sites
    good.saved, good.signed_in = [], True
    command = [sys.executable, str(SERVER), "--allow", "site.localhost", "--headless"]
    write_user(tmp_path, f"[mcp.web]\ncommand = {json.dumps(command)}")
    for kind in ("agents", "skills"):
        shutil.copytree(SERVER.parent.parent / kind, tmp_path / ".llmc" / kind)
    script = [("load_skill", {"name": agent})], [("web_browser_navigate", {"url": good.url + path})]
    args = ("ask", "go", "--agent", agent, "--allow", "web_browser_navigate")
    (code, _, _), results = llm(*script, "ok", args=args)
    assert code == 0 and rule in results[0] and seen in results[1]
