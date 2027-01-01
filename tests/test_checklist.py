"""The checklist that the model keeps in Agent mode."""

import json

import pytest
from test_agents import add_agent, offered
from test_gui import kinds, start  # noqa: F401 (fixtures)
from test_llmc import isolated, run  # noqa: F401 (fixtures)
from test_tools import llm, work  # noqa: F401 (fixtures)

from llmc import agent, checklist

READ = ("read_file", {"path": "a.txt"})


def tick(text):
    return ("update_checklist", {"steps": text})


@pytest.mark.parametrize("text,steps", [
    ("[x] one\n[>] two\n[ ] three\n[-] four", [["done", "one"], ["now", "two"], ["open", "three"], ["left out", "four"]]),
    ("# Steps\n\n- [X] **one**\n2. [] two", [["done", "one"], ["open", "two"]]),
    ("1. one\n2) two\n- three", [["open", "one"], ["open", "two"], ["open", "three"]]),
    ("[x] one (done)\n[>] two (In progress)", [["done", "one"], ["now", "two"]]),
    (r"[x] one\n[ ] two", [["done", "one"], ["open", "two"]]),
    ("[API] check $\\rightarrow$ call", [["open", "[API] check → call"]]),
    ("[x] a\x1b[31mb", [["done", r"a\x1b[31mb"]]),
])  # fmt: skip
def test_parse(text, steps):
    assert checklist.parse(text) == steps


@pytest.mark.parametrize("text,says", [("", "empty"), ("- [ ]\n\n", "empty"), ("[ ] a\n" * 31, "31 steps")])
def test_wrong_lists(text, says):
    with pytest.raises(ValueError, match=says):
        checklist.parse(text)


def test_command_line(llm):  # noqa: F811
    (code, out, err), results = llm(
        [tick("[>] read\n[ ] report")], [tick("[x] read\n[>] report"), READ], [tick("")], "All done."
    )
    assert code == 0 and out.strip() == "All done."
    assert "[checklist: 0 of 2 done]\n  [>] read\n  [ ] report\n" in err and "[checklist: 1 of 2 done; now: report]\n" in err
    assert results[0] == "The user sees the list: 0 of 2 done. Next: read" and "one" in results[2]
    assert "the checklist is empty" in results[3] and "[failed]" in err
    assert "Not ticked off on the checklist: report. Check whether" in err


def test_who_has_it(llm, tmp_path):  # noqa: F811
    add_agent(tmp_path / ".llmc", "boss", "tools: run_agent")
    add_agent(tmp_path / ".llmc", "worker", "tools: read_file")
    llm([("run_agent", {"agent": "worker", "task": "x"})], "helped", "ok", args=("ask", "go", "--agent", "boss"))
    boss, worker = llm.srv.seen[0], llm.srv.seen[1]
    assert "update_checklist" in offered(boss) and "update_checklist" in boss["messages"][0]["content"]
    assert offered(worker) == ["read_file"] and "update_checklist" not in json.dumps(worker)
    llm.srv.seen.clear()
    llm("ok", args=("ask", "go", "--mode", "code"))
    assert "update_checklist" not in json.dumps(llm.srv.seen)


@pytest.mark.parametrize("file,text", [
    ("managed.toml", '[policy]\ndisabled_tools = ["update_checklist"]\n'), (".llmc/config.toml", "checklist = false\n"),
])  # fmt: skip
def test_turned_off(llm, tmp_path, monkeypatch, file, text):  # noqa: F811
    path = tmp_path / file
    path.parent.mkdir(exist_ok=True)
    path.write_text(text)
    if "managed" not in file:
        monkeypatch.setenv("LLMC_CONFIG", str(path))
    llm("ok")
    assert "update_checklist" not in json.dumps(llm.srv.seen)


def test_reminder(llm):  # noqa: F811
    _, results = llm([tick("[>] read\n[ ] report")], *[[READ]] * 7, "ok")
    assert ["Automatic message" in r for r in results] == [False] * 6 + [True, False]
    assert "0 of 2 done, next: read" in results[6]
    _, results = llm([tick("[x] read")], *[[READ]] * 7, "ok")  # nothing is open
    assert "Automatic" not in "".join(results)


def test_updates_do_not_use_up_the_rounds(llm, monkeypatch):  # noqa: F811
    monkeypatch.setattr(agent, "MAX_STEPS", 3)
    a, b = [tick("[>] a")], [tick("[x] a")]
    (code, _, _), _ = llm(a, [READ], b, [READ], "ok")
    assert code == 0
    (code, _, err), _ = llm(*[a] * 4)  # the same list again does count
    assert code != 0 and "stopped after 3 rounds" in err
    (code, _, err), _ = llm(*[a, b] * 3)  # and there is a limit
    assert code != 0 and "stopped after 3 rounds" in err


def test_gui(start, work):  # noqa: F811
    page = start([tick("[>] a\n[ ] b")], [tick("[x] a\n[ ] b")], "Done.", "Second.", flags={"use_tools": True})
    events = [e for e in page.chat(text="go") if e["type"] not in ("waiting", "ping")]
    assert kinds(events) == ["user", "checklist", "checklist", "text", "note"]
    assert events[2]["steps"] == [["done", "a"], ["open", "b"]] and "Not ticked off on the checklist: b" in events[4]["text"]
    assert "note" not in kinds(page.chat(text="next"))  # a new request begins without the old list


def test_saved_chat_is_printed(llm, run):  # noqa: F811
    script = [tick("[>] a\n[ ] b")], [tick("[x] a\n[>] b")], "Done."
    llm(*script, args=("ask", "go", "--tools", "--save-as", "x"))
    _, out, _ = run("history")
    _, out, _ = run("history", "show", out.split()[0])
    assert "[checklist: 0 of 2 done]\n  [>] a\n  [ ] b\n[checklist: 1 of 2 done; now: b]\n" in out


def test_not_in_the_record_of_activity(llm, run):  # noqa: F811
    llm([tick("[x] a"), READ], "Done.")
    _, out, _ = run("activity")
    assert "read_file" in out and "update_checklist" not in out
