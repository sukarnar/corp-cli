"""Evaluating a skill on the Skills page."""

import base64
import json
import threading

import pytest
from test_evals import CASE, graded, skill  # noqa: F401
from test_llmc import isolated, run  # noqa: F401
from test_schedule import page, ready, tasks, write_agent  # noqa: F401
from test_tools import llm, work  # noqa: F401

from llmc import evals, tools

FORM = {"action": "save", "skill": "notes", "stamp": "", "id": "april", "prompt": "Write", "assertions": "Has  Added\n\nIs short\n", "expected": "", "files": []}
GOOD = graded(True, True)


@pytest.fixture
def page_(skill, page):  # noqa: F811
    page.server.session.refresh()
    return page


def show(page, **more):  # noqa: F811
    status, found = page.post("/api/evals", {"action": "show", "skill": "notes"} | more)
    assert status == 200, found
    return found


def file(skill):  # noqa: F811
    return json.loads((skill / "evals" / "evals.json").read_text("utf-8"))


def go(page, llm, *script, **body):  # noqa: F811
    llm.srv.script, llm.srv.seen = list(script), []
    response = page.raw("POST", "/api/run-evals", {"skill": "notes"} | body)
    events = [json.loads(line) for line in response.read().decode().splitlines()]
    return response.status, [e for e in events if e.get("type") != "ping"]


def test_write_change_remove(page_, skill):  # noqa: F811
    assert show(page_)["evals"] == [] and show(page_)["files"] == ["evals/files/commits.txt"]
    upload = {"name": "more.csv", "data": base64.b64encode(b"a,b").decode()}
    status, found = page_.post("/api/evals", FORM | {"files": ["evals/files/commits.txt"], "uploads": [upload]})
    assert status == 200, found
    assert file(skill) == {
        "skill_name": "notes",
        "evals": [{"id": "april", "prompt": "Write", "expected_output": "", "assertions": ["Has Added", "Is short"],
                   "files": ["evals/files/commits.txt", "evals/files/more.csv"]}],
    }  # fmt: skip
    assert (skill / "evals" / "files" / "more.csv").read_bytes() == b"a,b"
    now = show(page_)
    assert now["evals"][0]["id"] == "april" and now["stamp"]
    assert page_.post("/api/evals", FORM)[0] == 502  # the page is out of date
    assert "already a task" in page_.post("/api/evals", FORM | {"stamp": now["stamp"], "id": "April!"})[1]["error"]
    status, _ = page_.post("/api/evals", FORM | {"stamp": now["stamp"], "old": "april", "id": "may", "prompt": "New"})
    assert status == 200 and [e["id"] for e in file(skill)["evals"]] == ["may"]
    assert page_.post("/api/evals", {"action": "remove", "skill": "notes", "stamp": show(page_)["stamp"], "old": "may"})[0] == 200
    assert not (skill / "evals" / "evals.json").exists() and (skill / "evals" / "evals.json.old").exists()
    assert show(page_)["evals"] == []


def test_what_llmc_does_not_know_is_kept(page_, skill):  # noqa: F811
    data = {"skill_name": "notes", "extra": 1, "evals": [
        {"id": 7, "prompt": "a", "expectations": ["x"], "note": "mine"}, {"prompt": "b", "expected_output": "y"}]}  # fmt: skip
    (skill / "evals" / "evals.json").write_text(json.dumps(data))
    found = show(page_)
    assert [(e["id"], e["assertions"], e["expected"]) for e in found["evals"]] == [("7", ["x"], ""), ("2", [], "y")]
    assert page_.post("/api/evals", FORM | {"stamp": found["stamp"], "old": "7", "id": "7", "assertions": "z"})[0] == 200
    now = file(skill)
    assert now["extra"] == 1 and now["evals"][1] == data["evals"][1]
    assert now["evals"][0] == {"id": 7, "prompt": "Write", "expectations": ["z"], "note": "mine", "expected_output": "", "files": []}


@pytest.mark.parametrize(
    ("change", "says"),
    [
        ({"id": ""}, "name"),
        ({"prompt": ""}, "prompt is missing"),
        ({"assertions": ""}, "nothing to check"),
        ({"files": ["../../config.toml"]}, "outside the folder"),
        ({"files": "x"}, "wrong format"),
        ({"uploads": [{"name": "../x.txt", "data": ""}]}, "usable file name"),
        ({"uploads": [{"name": "x.txt", "data": "%"}]}, "wrong format"),
        ({"uploads": [{"name": "commits.txt", "data": "eA=="}]}, "already another file"),
        ({"prompt": "", "uploads": [{"name": "new.txt", "data": "eA=="}]}, "prompt is missing"),
        ({"skill": "none"}, "unknown skill"),
    ],
)
def test_mistakes(page_, skill, change, says):  # noqa: F811
    status, found = page_.post("/api/evals", FORM | change)
    assert status == 502 and says in found["error"]
    assert [p.name for p in (skill / "evals").rglob("*")] == ["files", "commits.txt"]  # nothing is left behind


def test_run(page_, skill, llm, ready):  # noqa: F811
    (skill / "evals" / "evals.json").write_text(json.dumps({"evals": [CASE]}))
    write = [("write_file", {"path": "new.md", "content": "Added"})]
    status, events = go(page_, llm, write, "Added", GOOD, "Added", graded(False, True))
    assert status == 200 and [e["type"] for e in events] == ["evaluating", "evaluated"] * 2 + ["benchmark"]
    first, second, last = events[1], events[3], events[4]
    assert first["side"] == "with_skill" and first["made"] == ["new.md"] and first["rate"] == 1 and first["grades"][0]["passed"]
    assert second["side"] == "without_skill" and second["rate"] == 0.5 and second["answer"] == "Added"
    assert last["summary"]["delta"]["pass_rate"] == 0.5 and last["always"] == [["april", "Is short"]] and last["never"] == []
    assert page_.server.session.log == []  # the chat is not touched
    entry = next(s for s in page_.post("/api/skill", {"action": "show"})[1]["skills"] if s["name"] == "notes")
    assert entry["evals"].startswith("1 eval, last 100% with it, 50% without")

    assert show(page_)["previous"] is None and "no earlier" in json.dumps(go(page_, llm, previous=True)[1])
    (skill / "SKILL.md").write_text((skill / "SKILL.md").read_text() + "More.\n")
    page_.server.session.refresh()
    assert show(page_)["previous"] == 1
    status, events = go(page_, llm, "Added", GOOD, "Added", GOOD, previous=True, grader="judge", find=True, only="april")
    assert status == 200 and events[-1]["other"] == "old_skill" and events[-1]["grader"] == "judge" and events[1]["loaded"] is False


def test_agent_and_approvals(page_, skill, llm, ready, work):  # noqa: F811
    (skill / "evals" / "evals.json").write_text(json.dumps({"evals": [CASE]}))
    names = [t["name"] for t in show(page_)["ask"]]
    assert "run_command" in names and "write_file" not in names  # writing is harmless there
    write_agent(ready, "read_file")
    page_.server.session.refresh()
    found = show(page_, agent="helper")
    assert found["ask"] == [] and found["agent"] == "helper" and "helper" in found["agents"]
    assert go(page_, llm, "Added", GOOD, "Added", GOOD, agent="helper")[0] == 200
    assert [t["function"]["name"] for t in llm.srv.seen[0]["tools"]] == ["read_file", "update_checklist"]
    for body in ({"times": 0}, {"times": True}, {"allow": "x"}, {"allow": ["nothing"]}, {"only": "zzz"}, {"agent": "nobody"}):
        assert go(page_, llm, **body)[0] == 400


def test_stop(page_, skill, llm, monkeypatch):  # noqa: F811
    (skill / "evals" / "evals.json").write_text(json.dumps({"evals": [CASE]}))
    began, cancelled = threading.Event(), threading.Event()

    def slow(self, name, arguments):
        began.set()
        assert cancelled.wait(5)
        return "failed", "stopped"

    monkeypatch.setattr(tools.Toolbox, "call", slow)
    monkeypatch.setattr(tools.Toolbox, "cancel", lambda self: cancelled.set())
    found = []
    thread = threading.Thread(target=lambda: found.append(go(page_, llm, [("read_file", {"path": "x"})], "Added", GOOD)))
    thread.start()
    assert began.wait(5)
    assert page_.post("/api/evals", FORM)[0] == 502  # not while it runs
    page_.post("/api/stop", {})
    thread.join(5)
    assert [e["type"] for e in found[0][1]] == ["evaluating"]
    assert evals.last("notes") is None and not page_.server.session.busy.locked()


def test_from_it(page_, skill, monkeypatch, tmp_path):  # noqa: F811
    from dataclasses import replace

    s = page_.server.session
    s.skills = {"notes": replace(s.skills["notes"], source="managed")}
    assert show(page_)["editable"] is False
    status, found = page_.post("/api/evals", FORM)
    assert status == 502 and "from IT" in found["error"]


def test_broken_file(page_, skill):  # noqa: F811
    (skill / "evals" / "evals.json").write_text("{")
    found = show(page_)
    assert "Correct the file by hand" in found["problem"] and not found["editable"]
    assert "cannot be used" in page_.post("/api/skill", {"action": "show"})[1]["skills"][0]["evals"]
