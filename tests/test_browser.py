"""The example MCP server that uses a web browser. Most tests need Edge and pyagentbrowser."""

import importlib.util
import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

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


def test_agent_names_every_tool():
    text = (SERVER.parent.parent / "agents" / "browser.md").read_text(encoding="utf-8")
    listed = text.split("tools: ")[1].split("\n")[0].split(", ")
    assert set(listed) == {f"web_{name}" for name in server.TOOLS}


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
        <select aria-label=Size><option>small<option>large</select>
        <form action=/two><input aria-label=Search name=q></form>
        <div style=cursor:pointer onclick="document.title='card'">Card</div>
        <button onclick="setTimeout(() => document.body.append('Finished'), 700)">Slow</button>""",
    "/two": "<title>Second</title><p>Page two</p>",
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
        body = PAGES.get(self.path.split("?")[0], "")
        if self.path == "/bad":
            t = self.server.trap
            body = f"""<img src={t}/img><iframe src={t}/frame></iframe><a href={t}/link>Out</a>
                <form method=post action={t}/form><button>Post</button></form>
                <button onclick="window.open('{t}/open')">Open</button>
                <script>fetch('{t}/fetch'); navigator.sendBeacon('{t}/beacon', 'x');
                new WebSocket('{t}/ws'.replace('http', 'ws'))</script>"""
        self.wfile.write(body.encode())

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
def test_types_but_not_passwords(web, sites):
    go(web, sites[0].url + "/")
    assert "Ann" in use(web, "browser_type", "Name", text="Ann")[0]
    text, failed = use(web, "browser_type", "Secret", text="hunter2")
    assert failed and "passwords" in text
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
