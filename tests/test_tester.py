"""The Agents page: installing ready-made agents, and their tests."""

import json
import threading

import pytest
from test_checks import GOOD, READ, TWO
from test_installer import shop  # noqa: F401
from test_llmc import isolated, run  # noqa: F401
from test_schedule import page, ready, tasks, write_agent  # noqa: F401
from test_tools import llm, work  # noqa: F401

from llmc import checks, store, tester

FORM = {"action": "save", "agent": "helper", "stamp": "", "ask": "How  long?", "contains": 'Acme\n 90 days | "three" \\ months \n',
        "uses": "read_file: a.txt", "lacks": "", "never_uses": "", "name": ""}  # fmt: skip


def show(page):  # noqa: F811
    return page.post("/api/tests", {"action": "show", "agent": "helper"})[1]


def go(page, llm, *script, **body):  # noqa: F811
    llm.srv.script = list(script)
    response = page.raw("POST", "/api/run-tests", {"agent": "helper"} | body)
    text = response.read().decode()
    events = [json.loads(line) for line in text.splitlines()]
    return response.status, [e for e in events if e.get("type") != "ping"]


@pytest.fixture
def two(ready):  # noqa: F811
    path = ready / "tests" / "helper.toml"
    path.parent.mkdir()
    path.write_text(TWO, "utf-8")
    return path


# --- ready-made agents ---


def test_install_and_update(page, ready, shop):  # noqa: F811
    listed = {a["name"]: a for a in page.post("/api/agent", {"action": "ready"})[1]["agents"]}
    assert listed["git"]["state"] == "" and listed["git"]["about"]
    status, done = page.post("/api/agent", {"action": "install", "names": ["git"]})
    assert status == 200 and {f["state"] for f in done["files"]} == {"new"} and len(done["files"]) == 2
    assert "[mcp.git]" in done["sections"][0] and done["config"] == str(ready / "config.toml") and not done["problem"]
    entry = next(a for a in page.get("/api/agents")["agents"] if a["name"] == "git")
    assert entry["ready_made"] and "Choose Set up" in entry["problem"]
    assert page.post("/api/agent", {"action": "setup", "names": ["git"]})[1]["sections"] == done["sections"]
    assert "git" in [a["name"] for a in page.get("/api/state")["agents"]] or entry["problem"]

    (shop / "agents" / "git.md").write_text((shop / "agents" / "git.md").read_text("utf-8") + "\nNew.\n", "utf-8")
    listed = {a["name"]: a for a in page.post("/api/agent", {"action": "ready"})[1]["agents"]}
    assert listed["git"]["state"] == "update"
    assert [f["state"] for f in page.post("/api/agent", {"action": "install", "all": True})[1]["files"]] == ["updated"]
    # The user's own changes are only replaced on request, and kept
    script = ready / "git" / "git_server.py"
    script.write_text("mine", "utf-8")
    (shop / "mcp" / "git_server.py").write_text("newer", "utf-8")
    assert [f["state"] for f in page.post("/api/agent", {"action": "install", "names": ["git"]})[1]["files"]] == ["kept"]
    assert script.read_text() == "mine"
    (file,) = page.post("/api/agent", {"action": "install", "names": ["git"], "replace": True})[1]["files"]
    assert file["state"] == "replaced" and script.with_name(file["backup"]).read_text() == "mine"


def test_install_mistakes(page, ready):  # noqa: F811
    for body in ({"names": ["../x"]}, {"names": []}, {"names": "git"}, {}, {"all": True, "replace": True}):
        assert page.post("/api/agent", {"action": "install"} | body)[0] == 502
    with page.server.session.idle():
        assert page.post("/api/agent", {"action": "install", "names": ["git"]})[0] == 502
    assert [p.name for p in (ready / "agents").iterdir()] == ["helper.md"]
    # The files count even if the configuration has a mistake
    (ready / "config.toml").write_text("nonsense", "utf-8")
    status, done = page.post("/api/agent", {"action": "install", "names": ["reviewer"]})
    assert status == 200 and done["files"] and "cannot be read" in done["problem"]


# --- changing tests ---


def test_make_change_remove(page, ready, llm):  # noqa: F811
    assert show(page)["tests"] == [] and show(page)["editable"]
    calls = [["read_file", '{"path": "a.txt"}', "ok"]]
    status, reply = page.post("/api/tests", FORM | {"answer": "Acme: **90 days**", "calls": calls})
    assert status == 200 and reply == {"problems": []}
    path, (test,) = checks.load("helper")
    assert path == ready / "tests" / "helper.toml" and test.ask == "How  long?"
    assert test.contains == [["Acme"], ["90 days", '"three" \\ months']] and test.uses == ["read_file: a.txt"]
    other = FORM | {"stamp": show(page)["stamp"], "name": "other", "answer": "No", "calls": []}
    assert "does not contain 'Acme'" in page.post("/api/tests", other)[1]["problems"][0]
    # An old form changes nothing
    assert "changed meanwhile" in page.post("/api/tests", other)[1]["error"]
    go(page, llm, READ, GOOD, READ, GOOD)
    shown = show(page)
    assert [t["last"]["passed"] for t in shown["tests"]] == [1, 1] and shown["tests"][0]["simple"]
    assert next(a for a in page.get("/api/agents")["agents"])["tests"] == "2 tests, passed last time"
    assert page.post("/api/tests", FORM | {"stamp": shown["stamp"], "old": "other", "name": "new"})[0] == 200
    assert [(t["name"], bool(t["last"])) for t in show(page)["tests"]] == [("How long?", True), ("new", False)]
    for name in ("How long?", "new"):
        assert page.post("/api/tests", {"action": "remove", "agent": "helper", "stamp": show(page)["stamp"], "old": name})[0] == 200
    assert not path.exists() and path.with_name("helper.toml.old").exists() and checks.past("helper", path) == {}


@pytest.mark.parametrize(
    ("change", "says"),
    [
        ({"ask": " "}, "ask is missing"), ({"contains": "", "uses": ""}, "nothing to check"), ({"uses": "raed_file"}, "no tool"),
        ({"contains": "**"}, "must hold texts"), ({"agent": "x"}, "unknown agent"), ({"action": "x"}, "unknown action"),
        ({"old": "x"}, "no longer exists"), ({"stamp": "x"}, "changed meanwhile"),
    ],
)  # fmt: skip
def test_mistakes(page, ready, change, says):  # noqa: F811
    status, reply = page.post("/api/tests", FORM | change)
    assert status == 502 and says in reply["error"]
    assert not (ready / "tests").exists()


def test_only_that_question_changes(page, two):  # noqa: F811
    two.write_bytes(("# top\n" + TWO.replace("[[test]]\nask", "# about it\n[[test]]\nask")).replace("\n", "\r\n").encode())
    form = FORM | {"stamp": show(page)["stamp"], "old": "notice", "name": "notice"}
    assert page.post("/api/tests", form)[0] == 200
    text = two.read_bytes()
    assert text.startswith(b"# top\r\n") and text.count(b"\n") == text.count(b"\r\n")
    assert text.endswith(b'# about it\r\n[[test]]\r\nask = "How many?"\r\ncontains = "42"\r\nlacks = ["sorry"]\r\n')
    assert "already a test" in page.post("/api/tests", form | {"stamp": show(page)["stamp"], "old": "How many?"})[1]["error"]
    # What looks like a question inside a text is not cut in two
    odd = '[[test]]\nname = "a"\nask = """\n[[test]]\n"""\nlacks = ["x"]\n\n[[test]]\nask = "b"\nlacks = ["a|b"]\n'
    two.write_text(odd, "utf-8")
    status, reply = page.post("/api/tests", {"action": "remove", "agent": "helper", "stamp": show(page)["stamp"], "old": "b"})
    assert status == 502 and "by hand" in reply["hint"] and two.read_text("utf-8") == odd


def test_file_with_a_mistake(page, two):  # noqa: F811
    two.write_text("[[test]\n", "utf-8")
    shown = show(page)
    assert not shown["editable"] and "by hand" in shown["problem"]
    assert "mistake" in page.get("/api/agents")["agents"][0]["tests"]
    assert page.post("/api/tests", FORM)[0] == 502 and two.read_text("utf-8") == "[[test]\n"


def test_tests_from_it(page, two, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr("llmc.config.managed_path", lambda: tmp_path / "it" / "config.toml")
    path = tmp_path / "it" / "tests" / "helper.toml"
    path.parent.mkdir(parents=True)
    path.write_text(TWO, "utf-8")
    shown = show(page)
    assert shown["path"] == str(path) and not shown["editable"]
    assert "from IT" in page.post("/api/tests", FORM | {"stamp": shown["stamp"]})[1]["error"]


def test_written_text_is_read_back():
    for value in ("a\tb", 'q"', "\\n", "é✓", "\x01", "#", "'''"):
        test = checks.Test("n", value.strip(), [["x", value + "x"], ["y"]], [value + "z"])
        assert checks.parse(tester.write(test)) == [test]
        assert checks.parse(tester.rewrite("# note", None, test)) == [test]


# --- running tests ---


def test_run(page, two, llm):  # noqa: F811
    page.post("/api/settings", {"model": "chosen"})
    status, events = go(page, llm, READ, GOOD, r"It is $\rightarrow$ 41")
    assert status == 200 and [e["type"] for e in events] == ["testing", "tested"] * 2
    first, second = events[1], events[3]
    assert first["passed"] == first["tries"] == 1 and first["was"] is None and first["answers"][0]["tools"] == [["read_file", "ok"]]
    assert second["passed"] == 0 and "'42'" in second["answers"][0]["problems"][0] and second["answers"][0]["answer"] == "It is → 41"
    assert checks.past("helper", two)["notice"].model == "chosen"
    assert store.recent() == [] and page.get("/api/state")["log"] == [] and not page.get("/api/state")["busy"]
    _, events = go(page, llm, "42", "sorry, 42", only="How many?", times=2)
    assert events[1]["passed"] == 1 and events[1]["tries"] == 2 and events[1]["was"] is False
    assert go(page, llm, only="gone")[0] == 400 and go(page, llm, times=99)[0] == 400
    assert page.raw("POST", "/api/run-tests", {"agent": "helper"}, headers={}).status == 401


def test_nobody_approves(page, two, llm, work):  # noqa: F811
    two.write_text('[[test]]\nask = "Write"\nuses = ["write_file"]\n', "utf-8")
    assert "write_file" in [t["name"] for t in show(page)["ask"]]
    write = [("write_file", {"path": "new.txt", "content": "x"})]
    assert go(page, llm, write, "Done")[1][1]["answers"][0]["tools"] == [["write_file", "denied"]]
    assert not (work / "new.txt").exists()
    assert go(page, llm, write, "Done", allow=["write_file"])[1][1]["passed"] == 1
    assert (work / "new.txt").exists()
    # It was allowed for that run only
    assert go(page, llm, write, "Done")[1][1]["passed"] == 0


def test_stop_keeps_no_result(page, two, llm, monkeypatch):  # noqa: F811
    began, release = threading.Event(), threading.Event()
    real = checks.attempt

    def slow(*args, **options):
        began.set()
        assert release.wait(20)
        return real(*args, **options)

    monkeypatch.setattr(checks, "attempt", slow)
    found = []
    thread = threading.Thread(target=lambda: found.append(go(page, llm, READ, GOOD, "42")))
    thread.start()
    assert began.wait(20)
    assert page.raw("POST", "/api/chat", {"text": "hi"}).status == 409
    page.post("/api/stop", {})
    release.set()
    thread.join(20)
    assert [e["type"] for e in found[0][1]] == ["testing"] and checks.past("helper", two) == {}
    monkeypatch.setattr(checks, "attempt", real)
    assert go(page, llm, READ, GOOD, "42")[1][-1]["passed"] == 1  # it works again
