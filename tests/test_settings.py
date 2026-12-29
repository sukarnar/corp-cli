"""The Settings page: connections in the configuration file."""

import json
import sys
import tomllib
from pathlib import Path

import pytest
from test_llmc import isolated, run  # noqa: F401
from test_schedule import page, ready, tasks, write_agent  # noqa: F401
from test_tools import llm, work  # noqa: F401

from llmc import settings
from llmc.settings import rewrite

FAKE = str(Path(__file__).with_name("fake_sqlcl.py"))


def ask(page, action, **body):  # noqa: F811
    return page.post("/api/connections", {"action": action} | body)


def show(page):  # noqa: F811
    status, shown = ask(page, "show")
    assert status == 200
    return shown | {"by": {s["name"]: s for s in shown["servers"]}}


def check(page, values, **body):  # noqa: F811
    return ask(page, "check", stamp=show(page)["stamp"], values=values, **body)


def store(page, values, **body):  # noqa: F811
    status, found = check(page, values, **body)
    assert status == 200, found
    assert ask(page, "save", id=found["id"])[0] == 200
    return found


def tools(page):  # noqa: F811
    return {t["name"] for t in page.get("/api/agents")["tools"]}


@pytest.fixture
def repo(work):  # noqa: F811
    folder = work / "my repo"
    (folder / ".git").mkdir(parents=True)
    return folder


def test_add_change_remove(page, ready, repo):  # noqa: F811
    path = ready / "config.toml"
    before = path.read_text("utf-8")
    assert show(page)["servers"] == [] and "git_status" not in tools(page)
    found = store(page, {"folders": f'"{repo}"\n\n'}, kind="git")
    assert found["problem"] == "" and "It works" in found["works"][0] and all(line.startswith("+") for line in found["diff"])
    assert path.read_text("utf-8").startswith(before.rstrip()) and (ready / "git" / "git_server.py").exists()
    (backup,) = (ready / "config-backups").iterdir()
    assert backup.read_text("utf-8") == before
    git = show(page)["by"]["git"]
    assert git["running"] and git["editable"] and git["values"] == {"folders": [str(repo)]} and "status" in git["trust"]
    assert "git_status" in tools(page)  # without a restart
    hub = page.server.session.hub
    assert page.server.session.planner.hub is hub

    # A change starts only that server again
    other = repo.parent / "other"
    (other / ".git").mkdir(parents=True)
    old = hub.servers["git"]
    assert ask(page, "restart")[0] == 200 and hub.servers["git"] is not old
    old = hub.servers["git"]
    store(page, {"folders": f"{repo}\n{other}"}, name="git")
    assert hub.servers["git"] is not old and old._proc is None
    same = hub.servers["git"]
    found = store(page, {"folders": f"{repo}\n{other}"}, name="git")
    assert found["diff"] == [] and hub.servers["git"] is same
    assert ask(page, "remove", name="git", stamp=show(page)["stamp"])[0] == 200
    assert path.read_text("utf-8").rstrip() == before.rstrip() and "git_status" not in tools(page) and same._proc is None


def test_nothing_is_saved_without_a_check(page, ready, repo):  # noqa: F811
    before = (ready / "config.toml").read_bytes()
    status, found = check(page, {"folders": str(repo)}, kind="git")
    assert status == 200 and (ready / "config.toml").read_bytes() == before
    assert ask(page, "save")[0] == 502 and ask(page, "save", id=found["id"])[0] == 502  # a wrong id also ends it
    _, found = check(page, {"folders": str(repo)}, kind="git")
    (ready / "config.toml").write_bytes(before + b"# mine\n")
    status, reply = ask(page, "save", id=found["id"])
    assert status == 502 and "changed meanwhile" in reply["error"]
    assert (ready / "config.toml").read_bytes() == before + b"# mine\n"
    with page.server.session.idle():
        assert "reply is being written" in ask(page, "restart")[1]["error"]
    assert page.raw("POST", "/api/connections", {"action": "show"}, headers={}).status == 401


@pytest.mark.parametrize(
    ("kind", "values", "says"),
    [
        ("git", {"folders": "C:\\work\n--evil"}, "hyphen"), ("git", {"folders": " \n"}, "at least one"),
        ("outlook", {"folders": "Inbox", "send": True}, "cannot be turned on"), ("outlook", {"folders": "--send"}, "hyphen"),
        ("oracle", {"program": "sql", "connections": "x"}, "no program"), ("oracle", {"program": "", "connections": "x"}, "path"),
        ("oracle", {"program": sys.executable, "connections": ""}, "at least one connection"), ("x", {}, "format"),
    ],
)  # fmt: skip
def test_mistakes(page, ready, kind, values, says):  # noqa: F811
    before = (ready / "config.toml").read_bytes()
    status, reply = check(page, values, kind=kind)
    assert status == 502 and says in reply["error"]
    assert (ready / "config.toml").read_bytes() == before


def test_says_why_it_does_not_work(page, ready):  # noqa: F811
    _, found = check(page, {"sites": "https://x.example.com/a"}, kind="web")
    assert "x.example.com" in found["problem"] and "give only the name" in found["problem"]
    assert ask(page, "save", id=found["id"])[0] == 200  # it may be needed later
    web = show(page)["by"]["web"]
    assert not web["running"] and "give only the name" in web["failed"]
    assert any("give only the name" in w for w in page.get("/api/state")["warnings"])
    ask(page, "remove", name="web", stamp=show(page)["stamp"])
    assert page.get("/api/state")["warnings"] == []


def test_outlook_keeps_sending_off(page, ready):  # noqa: F811
    start = next(k for k in show(page)["kinds"] if k["kind"] == "outlook")["start"]
    assert start["folders"] == ["Inbox", "Sent Items"] and start["calendars"] == ["Calendar"] and not start["send"]
    found = store(page, {"folders": "Inbox\nann@corp.example/Inbox/Old", "drafts": True}, kind="outlook")
    assert found["problem"] == ""
    spec = tomllib.loads((ready / "config.toml").read_text("utf-8"))["mcp"]["outlook"]
    assert spec["command"][2:] == ["--folder", "Inbox", "ann@corp.example/Inbox/Old", "--drafts"]
    assert spec["trust"] == ["folders", "search", "calendar"]
    text = (ready / "config.toml").read_text("utf-8").replace('trust = ["folders"', 'trust = ["gone", "folders"')
    (ready / "config.toml").write_text(text, "utf-8")
    ask(page, "restart")
    assert "no tool 'gone'" in show(page)["by"]["outlook"]["failed"]
    store(page, {"folders": "Inbox\nann@corp.example/Inbox/Old", "drafts": True}, name="outlook")
    assert show(page)["by"]["outlook"]["running"]
    text = (ready / "config.toml").read_text("utf-8").replace('"--drafts"', '"--drafts", "--send"')
    (ready / "config.toml").write_text(text, "utf-8")
    assert show(page)["by"]["outlook"]["stale"]
    assert ask(page, "restart")[0] == 200 and "outlook_send_draft" in tools(page) | {f"outlook_{t}" for t in show(page)["by"]["outlook"]["tools"]}
    store(page, {"folders": "Inbox", "drafts": True, "send": True}, name="outlook")  # it was on
    assert show(page)["by"]["outlook"]["values"]["send"]
    store(page, {"folders": "Inbox", "drafts": True}, name="outlook")
    assert not show(page)["by"]["outlook"]["values"]["send"]


def oracle(ready, tmp_path, more=""):  # noqa: F811
    command = json.dumps([sys.executable, FAKE, str(tmp_path / "log"), "", "-mcp"])
    path = ready / "config.toml"
    path.write_text(path.read_text("utf-8") + f"\n# the database\n[mcp.oracle]\ncommand = {command}\n{more}\n[mcp.oracle.env]\nTNS_ADMIN = 'x'\n", "utf-8")


def test_oracle_stays_read_only(page, ready, tmp_path):  # noqa: F811
    oracle(ready, tmp_path, 'read_only = true  # keep\nconnections = [\n  "one", # first\n]')
    assert ask(page, "restart")[0] == 200
    shown = show(page)["by"]["oracle"]
    assert shown["read_only"] and shown["running"] and shown["values"]["connections"] == ["one"]
    values = {"program": sys.executable, "connections": "one\ntwo", "plans": False, "read_only": False}
    found = store(page, values, name="oracle")
    assert found["problem"] == "" and "does not list one, two" in found["notes"][0]
    text = (ready / "config.toml").read_text("utf-8")
    assert 'read_only = true  # keep\nconnections = ["one", "two"]\n' in text and "# the database" in text and "TNS_ADMIN = 'x'" in text
    assert "at least one connection" in check(page, values | {"connections": ""}, name="oracle")[1]["error"]
    # Another one of the user's servers goes on, with its session
    server = page.server.session.hub.servers["oracle"]
    store(page, {"folders": "Inbox"}, kind="outlook")
    assert page.server.session.hub.servers["oracle"] is server


def test_what_the_form_does_not_know(page, ready, tmp_path):  # noqa: F811
    path = ready / "config.toml"
    path.write_text(path.read_text("utf-8") + "\n[mcp.web]\ncommand = ['py', 'browser_server.py', '--allow=a.com']\n[mcp.x]\ncommand = ['nothing-like-this']\n", "utf-8")
    shown = show(page)["by"]
    assert shown["web"]["values"] is None and shown["web"]["kind"] == "web" and shown["x"]["kind"] is None
    assert "by hand" in check(page, {"sites": "b.com"}, name="web")[1]["hint"]
    assert "already a connection" in check(page, {"sites": "b.com"}, kind="web")[1]["error"]
    path.write_text("nonsense", "utf-8")
    shown = show(page)
    assert "by hand" in shown["problem"]
    assert ask(page, "restart")[0] == 502 and page.get("/api/agents")["agents"]


def test_it_decides(page, ready, tmp_path, monkeypatch, repo):  # noqa: F811
    managed = tmp_path / "it" / "config.toml"
    managed.parent.mkdir()
    monkeypatch.setattr("llmc.config.managed_path", lambda: managed)
    managed.write_text(f"[mcp.corp]\ncommand = {json.dumps([sys.executable, FAKE, str(tmp_path / 'l'), '', '-mcp'])}\n", "utf-8")
    assert ask(page, "restart")[0] == 200
    corp = show(page)["by"]["corp"]
    assert corp["from_it"] and corp["running"] and not corp["editable"]
    assert ask(page, "remove", name="corp", stamp=show(page)["stamp"])[0] == 502
    page.server.session.cfg.mcp = "managed"
    assert show(page)["locked"] and "does not allow" in check(page, {"folders": str(repo)}, kind="git")[1]["error"]


def test_a_failure_brings_the_old_file_back(page, ready, repo, monkeypatch):  # noqa: F811
    before = (ready / "config.toml").read_bytes()
    _, found = check(page, {"folders": str(repo)}, kind="git")
    real, calls = page.server.session.connect, []

    def connect(again):
        calls.append(again)
        if len(calls) == 1:
            raise settings.LlmcError("no")
        real(again)

    monkeypatch.setattr(page.server.session, "connect", connect)
    assert ask(page, "save", id=found["id"])[1]["error"] == "no"
    assert (ready / "config.toml").read_bytes() == before and "git_status" not in tools(page)


def test_allowed_tools_of_a_removed_server(page, ready, repo):  # noqa: F811
    store(page, {"folders": str(repo)}, kind="git")
    page.server.session.allow = ("git_commit", "write_file")
    ask(page, "remove", name="git", stamp=show(page)["stamp"])
    assert page.server.session.allow == ("write_file",)
    assert page.post("/api/agent", {"action": "reload"})[0] == 200


# --- the text of the file ---

OLD = """# top
base_url = "http://x/v1"

[ mcp . "web" ] # sites
# why
command = [
  "py", # python
  "browser_server.py", "--allow", "a.com",
]
trust = ["x"]

# about git
[mcp.git]
command = ["g"]
[mcp.web.env]
A = "[mcp.web]"
"""


def test_only_the_changed_lines_differ():
    old = tomllib.loads(OLD)["mcp"]["web"]
    text = rewrite(OLD, "web", old, old | {"command": ["py", "C:\\a b\\ü.py", "it's"], "read_only": True})
    block = OLD[OLD.index("command = [\n") : OLD.index("trust")]
    line = "command = [\"py\", 'C:\\a b\\ü.py', \"it's\"]\n"
    assert text == OLD.replace(block, line).replace('trust = ["x"]\n', 'trust = ["x"]\nread_only = true\n')
    assert rewrite(OLD, "web", old, {k: v for k, v in old.items() if k != "trust"}) == OLD.replace('trust = ["x"]\n', "")
    gone = rewrite(OLD, "web", old, None)
    assert "[mcp.web" not in gone and "# about git\n[mcp.git]" in gone and "# top" in gone
    assert rewrite("", "a", None, {"command": ["b"]}) == '[mcp.a]\ncommand = ["b"]\n'
    assert rewrite("[mcp.a]\ncommand=['b']", "a", {"command": ["b"]}, {"command": ["b"], "trust": ["c"]}).endswith("command=['b']\ntrust = [\"c\"]\n")


@pytest.mark.parametrize("text", ['mcp.a.command = ["b"]\n', '[mcp]\na = { command = ["b"] }\n'])
def test_unusual_text_is_refused_and_not_broken(text):
    with pytest.raises(ValueError):
        rewrite(text, "a", {"command": ["b"]}, {"command": ["c"]})
