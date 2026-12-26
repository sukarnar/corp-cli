"""The record of tool calls."""

import csv
import json
import time

import pytest
from test_gui import start  # noqa: F401
from test_llmc import isolated, pki, run, serve, write_user  # noqa: F401 (fixtures)
from test_tools import approve, llm, work  # noqa: F401

from llmc import activity, agent, config, tools
from llmc.errors import ConfigError


def lines():
    return [json.loads(line) for line in activity.path().read_text().splitlines()]


def ends():
    return [(e["tool"], e["approval"], e["status"]) for e in lines()]


def test_every_kind_of_approval(llm, approve, run):  # noqa: F811
    write = [("write_file", {"path": "new.txt", "content": "x" * 5000})]
    llm([("read_file", {"path": "a.txt"})], write, [("nope", {})], "ok")
    approve("no")
    llm(write, "ok")
    approve("always")
    llm(write, write, "ok")
    llm(write, "ok", args=("ask", "go", "--tools", "--allow", "write_file"))
    assert ends() == [
        ("read_file", "none", "ok"),
        ("write_file", "nobody", "denied"),
        ("nope", "", "failed"),
        ("write_file", "no", "declined"),
        ("write_file", "always", "ok"),
        ("write_file", "before", "ok"),
        ("write_file", "--allow", "ok"),
    ]
    first, second = lines()[:2]
    assert first["model"] == "test-model" and first["agent"] is None and time.time() - first["time"] < 60
    assert "two" not in json.dumps(first)  # what the file says
    assert len(second["arguments"]["content"]) < 400 and "5,000" in second["arguments"]["content"]
    out = run("activity")[1]
    assert "write_file  (declined, you declined, 0 s)" in out and "path: a.txt" in out
    assert "read_file  (" not in run("activity", "--problems")[1]
    assert run("activity", "a.TXT")[1].count("read_file  (") == 1
    assert "latest 1 of 7" in run("activity", "-n", "1")[2]


def test_failed_commands_and_secrets(llm):  # noqa: F811
    call = [("run_command", {"command": "exit 3"})]
    llm(call, [("x", {"api_key": "hunter2", "a": {"Password": "hunter2"}})], [("x", '{"password": "hunter2')], "ok",
        args=("ask", "go", "--tools", "--allow", "run_command"))  # fmt: skip
    assert lines()[0]["detail"] == "exit code 3" and lines()[0]["status"] == "ok"
    assert "hunter2" not in activity.path().read_text()


def test_helpers_are_named(llm, work):  # noqa: F811
    folder = work / ".llmc" / "agents"
    folder.mkdir(parents=True)
    (folder / "boss.md").write_text("---\ndescription: d\ntools: run_agent\n---\nLead.")
    (folder / "aide.md").write_text("---\ndescription: d\ntools: read_file\n---\nHelp.")
    script = [("run_agent", {"agent": "aide", "task": "t"})], [("read_file", {"path": "a.txt"})], "done", "ok"
    llm(*script, args=("ask", "go", "--agent", "boss"))
    assert [(e["agent"], e["tool"]) for e in activity.entries(1)] == [("boss", "run_agent"), ("aide", "read_file")]
    assert [e["tool"] for e in activity.entries(1, agent="aide")] == ["read_file"]


def test_stopped_calls_are_recorded(work, monkeypatch):  # noqa: F811
    box = tools.Toolbox(config.load(), {}, ("run_command",))

    def interrupt(*_):
        raise KeyboardInterrupt

    monkeypatch.setattr(box, "_process", interrupt)
    with pytest.raises(KeyboardInterrupt):
        box.call("run_command", '{"command": "x"}')
    monkeypatch.setattr(agent, "_help", lambda *_: iter(["waiting"]))
    steps = agent._delegate(None, "m", box, "{}", {})
    next(steps)
    steps.close()
    assert [(t, s) for t, _, s in ends()] == [("run_command", "stopped"), ("run_agent", "stopped")]


@pytest.mark.parametrize(
    ("user", "managed", "on"),
    [
        ("", "", True),
        ("history = false", "", False),
        ("history = false\nactivity = true", "", True),
        ("activity = false", "", False),
        ("activity = true", "[policy]\nhistory = false", False),
        ("activity = false", "[policy]\nhistory = false\nactivity = true", True),
        ("activity = true", "[policy]\nactivity = false", False),
    ],
)
def test_settings(tmp_path, work, user, managed, on):  # noqa: F811
    write_user(tmp_path, user)
    (tmp_path / "managed.toml").write_text(managed)
    tools.Toolbox(config.load(), {}).call("list_files", "{}")
    assert activity.path().exists() is on


def test_policy_must_be_a_switch(tmp_path):
    (tmp_path / "managed.toml").write_text('[policy]\nactivity = "yes"')
    with pytest.raises(ConfigError, match="activity must be"):
        config.load()


def test_no_history_flag(llm):  # noqa: F811
    llm([("list_files", {})], "ok", args=("ask", "go", "--tools", "--no-history"))
    assert not activity.path().exists()


def test_export_damage_and_delete(work, run):  # noqa: F811
    box = tools.Toolbox(config.load(), {})
    box.call("=cmd()", "{}")
    box.call("list_files", '{"pattern": "gr\u00f6\u00dfe\\ud800"}')
    with activity.path().open("a") as f:
        f.write('damaged\n[]\n{"time": 1}\n{"time": "x"}\n')
    assert run("activity", "--csv", "out.csv")[0] == 0
    with (work / "out.csv").open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.reader(f))
    assert rows[0] == list(activity.COLUMNS) and len(rows) == 3
    assert rows[1][2] == "'=cmd()" and "gr\u00f6\u00dfe" in rows[2][3]
    assert run("activity", "--csv", "out.csv")[0] == 1  # never replaces a file
    assert run("activity")[0] == 0
    assert run("activity", "--days", "0")[0] == run("activity", "x", "--delete")[0] == 2
    assert run("activity", "--delete")[0] == 0 and "No matching" in run("activity")[2]


def test_old_calls_are_left_out(work):  # noqa: F811
    box = tools.Toolbox(config.load(), {})
    box.record("old", "{}", time.time() - 3 * 86400, "ok", 1)
    assert activity.entries(2) == [] and len(activity.entries(4)) == 1


def test_a_gap_is_reported_once(work, tmp_path, capsys, monkeypatch):  # noqa: F811
    monkeypatch.setattr(activity, "_warned", False)
    activity.path().mkdir(parents=True)  # cannot be written
    box = tools.Toolbox(config.load(), {})
    assert box.call("list_files", "{}")[0] == box.call("list_files", "{}")[0] == "ok"
    assert capsys.readouterr().err.count("not being recorded") == 1


def test_in_the_page(start):  # noqa: F811
    page = start([("write_file", {"path": "n.txt", "content": "x"})], "ok")
    page.post("/api/settings", {"use_tools": True})
    page.chat(page.answering("yes"), text="go")
    reply = page.get("/api/activity")
    assert reply["on"] and [(e["tool"], e["approval"]) for e in reply["entries"]] == [("write_file", "you approved")]
    assert page.raw("GET", "/api/activity", headers={}).status == 401
