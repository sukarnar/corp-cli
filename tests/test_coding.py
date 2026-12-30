"""Code mode: a plan first, then changes without asking, and undo."""

import io
import os
import sys

import pytest
from test_agents import add_agent, hand, offered
from test_gui import Page, kinds, start, wait_idle  # noqa: F401 (fixtures)
from test_llmc import isolated, run  # noqa: F401 (fixtures)
from test_mcp import calls, oracle  # noqa: F401 (fixtures)
from test_tools import approve, llm, work, write_user  # noqa: F401 (fixtures)

from llmc import coding, config, settings, store, tools
from llmc.errors import LlmcError

PLAN = ("propose_plan", {"plan": "- a.txt: change one to 1"})
EDIT = ("edit_file", {"path": "a.txt", "old_text": "one", "new_text": "1"})
NEW = ("write_file", {"path": "new/deep/b.txt", "content": "hello\n"})
ASK = ("ask", "do it", "--mode", "code")


def box(work, answer="yes", allow=(), policy=(), **more):  # noqa: F811
    asked = []

    def ask(name, details, repeatable):
        asked.append((name, details, repeatable))
        return answer

    cfg = config.Config(base_url="http://127.0.0.1/v1", disabled_tools=list(policy), **more)
    b = tools.Toolbox(cfg, {}, allow, ask, changes=coding.Changes(work))
    b.asked = asked
    return b


def do(b, name, **args):
    import json

    return b.call(name, json.dumps(args))


# --- the plan ---------------------------------------------------------------


def test_nothing_is_changed_before_a_plan(work):  # noqa: F811
    b = box(work)
    status, text = do(b, *EDIT[:1], **EDIT[1])
    assert status == "failed" and "propose_plan" in text and b.asked == []
    assert do(b, NEW[0], **NEW[1])[0] == "failed" and not (work / "new").exists()


def test_a_plan_covers_the_edits_of_one_request(work):  # noqa: F811
    b = box(work)
    assert do(b, PLAN[0], **PLAN[1])[0] == "ok"
    assert do(b, EDIT[0], **EDIT[1])[0] == do(b, NEW[0], **NEW[1])[0] == "ok"
    assert [a[0] for a in b.asked] == ["propose_plan"] and b.asked[0][2] is False
    assert (work / "a.txt").read_bytes() == b"1\r\ntwo\r\n"
    b.new_task()
    assert do(b, "edit_file", path="a.txt", old_text="two", new_text="2")[0] == "failed"


def test_a_declined_plan_allows_nothing(work):  # noqa: F811
    b = box(work, "no")
    assert do(b, PLAN[0], **PLAN[1])[0] == "declined"
    assert do(b, EDIT[0], **EDIT[1])[0] == "failed"
    assert do(b, "propose_plan", plan=" ")[0] == "failed"


@pytest.mark.parametrize("path", [".git/hooks/pre-commit", ".llmc/agents/x.md", "sub/.vscode/tasks.json", "server.pem", ".env"])
def test_a_plan_does_not_cover_hidden_files_and_secrets(work, path):  # noqa: F811
    b = box(work)
    do(b, PLAN[0], **PLAN[1])
    assert do(b, "write_file", path=path, content="x")[0] == "ok"
    assert [(a[0], a[2]) for a in b.asked] == [("propose_plan", False), ("write_file", False)]


def test_commands_ask_every_time(work):  # noqa: F811
    b = box(work, "no")
    b.agreed = True
    assert do(b, "run_command", command="echo hi")[0] == "declined"
    assert b.asked[0][2] is False


def test_paths_outside_stay_closed(work):  # noqa: F811
    b = box(work)
    b.agreed = True
    assert do(b, "write_file", path="../outside.txt", content="x")[0] == "failed"
    assert (work.parent / "outside.txt").read_text() == "outside secret"


def test_only_the_tools_of_code_mode(work):  # noqa: F811
    b = box(work, custom_tools={"mine": {"description": "d", "command": ["x"], "parameters": {}}})
    assert "mine" not in b.tools and "run_agent" not in b.tools and "propose_plan" in b.tools
    assert "Code mode" in b.system_prompt()
    plain = tools.Toolbox(b.cfg, {})
    assert "propose_plan" not in plain.tools and "Code mode" not in plain.system_prompt()


def test_policy_holds_in_code_mode(work):  # noqa: F811
    b = box(work, policy=["edit_file", "propose_plan"])
    assert "edit_file" not in b.tools
    assert do(b, NEW[0], **NEW[1])[0] == "ok"  # without plans, every change asks
    assert [a[0] for a in b.asked] == ["write_file"]


# --- undo -------------------------------------------------------------------


def test_undo_restores_bytes_and_removes_new_files(work):  # noqa: F811
    c = coding.Changes(work)
    c.write(work / "a.txt", b"1\r\n")
    c.write(work / "a.txt", b"2\r\n")
    c.write(work / "new" / "deep" / "b.txt", b"x")
    shown = {f["name"]: f for f in c.show()}
    assert (shown["a.txt"]["kind"], shown["a.txt"]["added"], shown["a.txt"]["removed"]) == ("changed", 1, 2)
    assert shown["new/deep/b.txt"]["kind"] == "new" and not shown["a.txt"]["others"]
    assert c.conflicts() == []
    assert c.undo(["a.txt"]) == ["a.txt"] and (work / "a.txt").read_bytes() == b"one\r\ntwo\r\n"
    assert c.undo() == ["new/deep/b.txt"] and not (work / "new").exists()
    assert c.show() == [] and "a.txt, new/deep/b.txt" in c.news()


def test_undo_leaves_folders_with_other_files(work):  # noqa: F811
    c = coding.Changes(work)
    c.write(work / "new" / "b.txt", b"x")
    (work / "new" / "mine.txt").write_text("mine")
    c.undo()
    assert os.listdir(work / "new") == ["mine.txt"]


def test_changes_of_others_are_noticed(work):  # noqa: F811
    c = coding.Changes(work)
    c.write(work / "a.txt", b"model")
    (work / "a.txt").write_bytes(b"me")
    assert c.conflicts() == ["a.txt"] and c.show()[0]["others"]
    c.write(work / "a.txt", b"model again")
    assert c.conflicts() == ["a.txt"]  # my change came in between
    c.write(work / "b.txt", b"x")
    (work / "b.txt").unlink()
    assert [f["name"] for f in c.show()] == ["a.txt"]


def test_keep_and_unknown_names(work):  # noqa: F811
    c = coding.Changes(work)
    c.write(work / "a.txt", b"x")
    with pytest.raises(LlmcError, match="no change"):
        c.undo(["../outside.txt"])
    assert c.keep() == ["a.txt"] and c.show() == [] and c.undo() == []
    assert (work / "a.txt").read_bytes() == b"x"
    c.write(work / "a.txt", b"y")
    c.undo()
    assert (work / "a.txt").read_bytes() == b"x"  # as it was when it was kept


def test_a_file_too_large_to_undo_is_not_changed(work, monkeypatch):  # noqa: F811
    monkeypatch.setattr(coding, "MAX_BYTES", 3)
    b = box(work)
    b.agreed = True
    status, text = do(b, EDIT[0], **EDIT[1])
    assert status == "failed" and "too large" in text and (work / "a.txt").read_bytes().startswith(b"one")


def test_binary_and_long_files_can_be_shown(work, monkeypatch):  # noqa: F811
    c = coding.Changes(work)
    (work / "x.bin").write_bytes(b"\x00\xff\xfe\x81")
    c.write(work / "x.bin", b"text")
    assert "not a text file" in c.show()[0]["diff"]
    monkeypatch.setattr(coding, "MAX_LINES", 1)
    c.write(work / "a.txt", b"1\n2\n")
    assert "too long" in c.show()[0]["diff"]


# --- the command line -------------------------------------------------------


def test_ask(llm, approve, work):  # noqa: F811
    asked = approve("yes")
    (code, out, err), results = llm([PLAN], [EDIT], "Done.", args=ASK)
    assert code == 0 and "changed  a.txt  +1 -1" in err, err
    assert [a[0] for a in asked] == ["propose_plan"]
    assert (work / "a.txt").read_bytes() == b"1\r\ntwo\r\n"


def test_ask_with_nobody_there(llm, work):  # noqa: F811
    _, results = llm([PLAN], [EDIT], "No.", args=ASK)
    assert "nobody is there" in results[0] and "propose_plan" in results[1]
    _, results = llm([PLAN], [EDIT], "Yes.", args=(*ASK, "--allow", "propose_plan"))
    assert results[1] == "Edited a.txt"


@pytest.mark.parametrize("extra", [("--agent", "x"), ("--tools",), ("--allow", "run_agent")])
def test_what_code_mode_excludes(run, work, extra):  # noqa: F811
    try:
        code = run(*ASK, "--base-url", "http://127.0.0.1:1/v1", "-m", "m", *extra)[0]
    except SystemExit as e:
        code = e.code
    assert code == 2


def test_pause_and_continue(llm, approve, work, monkeypatch):  # noqa: F811
    monkeypatch.setattr(coding, "STEPS", 2)
    approve("yes")
    lines = iter(["do it", "/continue", "/changes", "/undo a.txt", "next"])
    monkeypatch.setattr("builtins.input", lambda *_: next(lines, "/exit"))
    (code, out, err), _ = llm([PLAN], [("list_files", {})], [EDIT], "Done.", "ok", args=("chat", "--mode", "code"))
    assert "Paused after 2 steps" in err and "-one" in out and "Undone: a.txt" in err, err
    assert (work / "a.txt").read_bytes().startswith(b"one")
    seen = llm.srv.seen
    assert seen[2]["messages"][-1]["content"] == coding.CONTINUE
    assert seen[2]["messages"][-2] == {"role": "assistant", "content": coding.PAUSED}
    assert "I undid your changes to a.txt" in seen[4]["messages"][-1]["content"]
    assert store.load().mode == "code"


def test_switching_modes_in_chat(llm, work, monkeypatch):  # noqa: F811
    lines = iter(["a", "/mode code", "b", "/mode agent", "c", "/mode chat", "d"])
    monkeypatch.setattr("builtins.input", lambda *_: next(lines, "/exit"))
    llm("1", "2", "3", "4", args=("chat",))
    names = [{t["function"]["name"] for t in s.get("tools", [])} for s in llm.srv.seen]
    assert names[0] == names[3] == set()
    assert "propose_plan" in names[1] and names[2] and "propose_plan" not in names[2]
    assert "Code mode" not in str(llm.srv.seen[3]["messages"][0])


# --- the tests of the project -------------------------------------------------

BACK = ("edit_file", {"path": "a.txt", "old_text": "1", "new_text": "good"})
RUN = ("run_project_tests", {})


@pytest.fixture
def checked(tmp_path, work):  # noqa: F811
    """A project whose tests pass if a.txt has the word good. Counts the runs."""
    (work / "check.py").write_text(
        "import sys\nopen('runs.log', 'a').write('x')\n"
        "if 'good' not in open('a.txt').read(): sys.exit('a.txt is not good')\nprint('fine')\n"
    )
    command = f"& '{sys.executable}' check.py" if sys.platform == "win32" else f"'{sys.executable}' check.py"
    write_user(tmp_path, f"[test_commands]\n'{work}' = {settings.toml(command)}\n")

    def runs():
        log = work / "runs.log"
        return len(log.read_text()) if log.exists() else 0

    return runs


def test_a_failure_goes_back_to_the_model(llm, approve, work, checked):  # noqa: F811
    asked = approve("yes")
    (code, out, err), _ = llm([PLAN], [EDIT], "Done.", [BACK], "Now it is good.", args=ASK)
    assert code == 0 and checked() == 2, err
    assert [a[0] for a in asked] == ["propose_plan"] and "check.py" in asked[0][1]
    assert "Tries left to correct it: 3" in err and "The tests passed" in err
    first, sent = llm.srv.seen[0], llm.srv.seen[3]["messages"]
    assert "check.py" in first["messages"][0]["content"] and "run_project_tests" in offered(first)
    assert sent[-2]["role"] == "assistant" and sent[-1]["role"] == "user"
    assert "a.txt is not good" in sent[-1]["content"] and "exit code 1" in sent[-1]["content"]


def test_it_gives_up_after_three_tries(llm, approve, work, checked):  # noqa: F811
    approve("yes")
    more = [("write_file", {"path": "a.txt", "content": f"bad {n}"}) for n in range(3)]
    script = [PLAN], [EDIT], "a", [more[0]], "b", [more[1]], "c", [more[2]], "d", "never asked"
    (code, _, err), _ = llm(*script, args=ASK)
    assert code == 0 and checked() == 4 and "still fail after 3 tries" in err and "Tests: failed" in err
    assert len(llm.srv.seen) == 9


def test_the_model_can_run_them_and_has_the_same_limit(work, checked):  # noqa: F811
    b = box(work, test_commands=config.load().test_commands)
    do(b, *PLAN[:1], **PLAN[1])
    assert "exit code 1" in do(b, RUN[0])[1] and b.test_runs == 0  # before a change it does not count
    assert "before any change" in b.tests_note("ok")
    for n in range(4):
        do(b, "write_file", path="a.txt", content=f"bad {n}")
        assert b.tests_due()
        status, text = do(b, RUN[0])
        assert (status, "last run" in text) == ("ok", n == 3) and not b.tests_due()
    do(b, "write_file", path="a.txt", content="bad")
    assert do(b, RUN[0])[0] == "failed" and checked() == 5
    assert [a[0] for a in b.asked] == ["propose_plan"]
    b.new_task()
    assert not b.tests_due() and b.test_runs == 0


def test_they_ask_without_a_plan(work, checked):  # noqa: F811
    b = box(work, "no", test_commands=config.load().test_commands)
    assert do(b, RUN[0])[0] == "declined" and checked() == 0
    assert b.asked[0][0] == RUN[0] and "check.py" in b.asked[0][1] and b.asked[0][2] is False


def test_no_run_without_a_change(llm, approve, work, checked):  # noqa: F811
    approve("yes")
    llm([PLAN], "Nothing to do.", args=ASK)
    llm("Just an answer.", args=ASK)
    assert checked() == 0


def test_where_the_command_does_not_hold(llm, work, checked, tmp_path):  # noqa: F811
    llm("ok")  # Agent mode
    assert RUN[0] not in offered(llm.srv.seen[-1])
    cfg = config.load()
    (work / "sub").mkdir()
    assert cfg.test_command(work) and cfg.test_command(work / "sub") is None
    assert RUN[0] not in tools.Toolbox(cfg, {}, changes=coding.Changes(work / "sub")).tools
    (tmp_path / "managed.toml").write_text(f'[policy]\ndisabled_tools = ["{RUN[0]}"]\n')
    llm("ok", args=ASK)
    assert RUN[0] not in offered(llm.srv.seen[-1]) and "check.py" not in str(llm.srv.seen[-1])


def test_a_project_cannot_set_its_command(llm, work):  # noqa: F811
    (work / ".llmc").mkdir()
    (work / ".llmc" / "config.toml").write_text(f"[test_commands]\n'{work}' = 'echo hi'\n")
    llm("ok", args=ASK)
    assert RUN[0] not in offered(llm.srv.seen[-1])


def test_a_timeout_is_a_failure(work, monkeypatch):  # noqa: F811
    monkeypatch.setattr(coding, "TEST_TIMEOUT", 1)
    sleep = "Start-Sleep 20" if sys.platform == "win32" else "sleep 20"
    b = box(work, test_commands={str(work): sleep})
    b.agreed = True
    assert "stopped after 1 seconds" in do(b, RUN[0])[1] and b.changes.tested is False


@pytest.mark.parametrize("text", ["test_commands = 1", "[test_commands]\napp = 'x'", "[test_commands]\n'C:/a' = 1",
                                  "[test_commands]\n'C:/a' = ' '", '[test_commands]\n"C:/a" = "a\\nb"'])  # fmt: skip
def test_wrong_commands(tmp_path, isolated, text):  # noqa: F811
    write_user(tmp_path, text)
    with pytest.raises(LlmcError, match="test_commands"):
        config.load()


@pytest.mark.parametrize("name,is_test", [
    ("tests/a.py", True), ("test_a.py", True), ("src/a_test.go", True), ("a.spec.ts", True), ("conftest.py", True),
    ("src/OrderTest.java", True), ("ut_orders.pks", True), ("latest.py", False), ("contest.py", False),
    ("testimonials.py", False), ("src/output.py", False),
])  # fmt: skip
def test_what_looks_like_a_test(name, is_test):
    assert coding.is_test(name) is is_test


def test_long_output_keeps_the_end():
    text = coding.shorten("a" * 9000 + "the end", 1000)
    assert text.startswith("aaa") and text.endswith("the end") and len(text) < 1100


def test_a_changed_test_is_marked(work):  # noqa: F811
    (work / "test_a.py").write_text("assert 1\n")
    b = box(work)
    b.agreed = True
    do(b, "write_file", path="test_a.py", content="pass\n")
    do(b, "write_file", path="test_b.py", content="pass\n")
    assert [f["test"] for f in b.changes.show()] == [True, False]
    assert "existing test" in coding.summary(b.changes.show())


def test_gui_tests(start, work, checked):  # noqa: F811
    page = start([PLAN], [EDIT], "Done.", "I cannot correct it.", "ok", allow=(RUN[0],))
    page.post("/api/settings", {"mode": "code"})
    assert "check.py" in page.get("/api/state")["test_command"]
    events = page.chat(page.answering("yes"), text="go")
    assert "The tests failed. Tries left to correct it: 3." in [e.get("text") for e in events]
    assert page.get("/api/changes")["tests"] == page.get("/api/library")["tests"] == "failed" and checked() == 1
    page.post("/api/review", {"action": "undo"})
    assert page.get("/api/changes")["tests"] == "not run"


def test_gui_tells_the_model_what_it_did_not_see(start, work, checked):  # noqa: F811
    good = ("write_file", {"path": "a.txt", "content": "good"})
    page = start([PLAN], [good], "Done.", "ok", "ok")
    page.post("/api/settings", {"mode": "code"})
    page.chat(page.answering("yes"), text="go")
    assert page.get("/api/changes")["tests"] == "passed"
    for _ in range(2):
        page.chat(text="next")
    told = ["The tests passed" in s["messages"][-1]["content"] for s in page.llm.seen[-2:]]
    assert told == [True, False]


def test_gui_sets_the_command(start, work, tmp_path):  # noqa: F811
    path = tmp_path / ".llmc" / "config.toml"
    write_user(tmp_path, "# mine\nread_timeout = 9\n")
    page = start()
    page.post("/api/settings", {"mode": "code"})
    for command in ("pytest -q", 'say "hi"', "third"):
        assert page.post("/api/test-command", {"command": f" {command} "}) == (200, {})
        assert page.get("/api/state")["test_command"] == command
        assert RUN[0] in [t["name"] for t in page.get("/api/state")["tools"]]
        assert config.load().test_command(work) == command
    assert "# mine" in path.read_text() and path.read_text().count("[test_commands]") == 1
    assert page.post("/api/test-command", {"command": "a\nb"})[0] == 502
    assert page.post("/api/test-command", {"command": ""})[0] == 200
    assert page.get("/api/state")["test_command"] == "" and config.load().test_commands == {}
    assert page.raw("POST", "/api/test-command", {"command": "x"}, headers={}).status == 401
    page.server.session.cfg.disabled_tools = [RUN[0]]
    assert page.post("/api/test-command", {"command": "x"})[0] == 502


# --- agents ------------------------------------------------------------------

DB = "tools: read_file, write_file, edit_file, save_document, run_command, run_agent, oracle_run-sql"
QUERY = ("oracle_run-sql", {"sql": "select 1 from dual"})


def lists(tmp_path, names):
    """Put code_agents above the servers in the configuration."""
    path = tmp_path / ".llmc" / "config.toml"
    old = path.read_text("utf-8") if path.exists() else ""
    write_user(tmp_path, f"code_agents = {names}\n{old}")


def test_an_agent_can_use_mcp_for_code_mode(llm, approve, oracle, tmp_path, work):  # noqa: F811
    log = oracle()
    lists(tmp_path, ["database"])
    add_agent(tmp_path / ".llmc", "database", DB)
    add_agent(tmp_path / ".llmc", "other")
    asked = approve("yes", "yes")
    script = [hand("database", "columns?")], [QUERY], "one column", [PLAN], [EDIT], "Done."
    (code, out, err), results = llm(*script, args=ASK)
    assert code == 0 and results[0] == "one column", err
    assert (work / "a.txt").read_bytes().startswith(b"1")
    assert [a[0] for a in asked] == ["oracle_run-sql (agent database)", "propose_plan"]
    assert "run-sql" in str(calls(log))
    first, helper = llm.srv.seen[:2]
    assert "run_agent" in offered(first) and not any(n.startswith("oracle") for n in offered(first))
    prompt = first["messages"][0]["content"]
    assert "Does database" in prompt and "Does other" not in prompt and coding.AGENTS in prompt
    assert offered(helper) == ["read_file", "oracle_run-sql"]
    assert coding.HELPER in helper["messages"][0]["content"]


@pytest.mark.parametrize("name,args", [NEW, EDIT, ("run_command", {"command": "echo x > made.txt"})])
def test_an_agent_cannot_change_files_in_code_mode(llm, approve, tmp_path, work, name, args):  # noqa: F811
    lists(tmp_path, ["database"])
    add_agent(tmp_path / ".llmc", "database", "tools: read_file, write_file, edit_file, run_command")
    asked = approve("yes")
    before = sorted(work.rglob("*")), (work / "a.txt").read_bytes()
    extra = ("--allow", name)  # does not bring it back
    llm([PLAN], [hand("database")], [(name, args)], "no", "Done.", args=(*ASK, *extra))
    assert [a[0] for a in asked] == ["propose_plan"]
    assert (sorted(work.rglob("*")), (work / "a.txt").read_bytes()) == before
    assert "no tool named" in llm.srv.seen[3]["messages"][-1]["content"]


def test_only_listed_agents(llm, tmp_path, work):  # noqa: F811
    add_agent(tmp_path / ".llmc", "database")
    llm("ok", args=ASK)
    assert "run_agent" not in offered(llm.srv.seen[-1])
    lists(tmp_path, ["database", "gone"])
    add_agent(tmp_path / ".llmc", "other")
    (_, _, err), results = llm([hand("other")], "ok", args=ASK)
    assert "not here: gone" in err and "there is no agent 'other'" in results[0]
    (tmp_path / "managed.toml").write_text('[policy]\ndisabled_tools = ["run_agent"]\n')
    llm("ok", args=ASK)
    assert "run_agent" not in offered(llm.srv.seen[-1])


def test_servers_start_only_if_needed(llm, oracle, tmp_path, work):  # noqa: F811
    log = oracle()
    lists(tmp_path, ["reader"])
    add_agent(tmp_path / ".llmc", "reader", "tools: read_file")
    (code, _, err), results = llm([hand("reader")], "hi", "ok", args=ASK)
    assert (code, results) == (0, ["hi"]), err
    with pytest.raises(FileNotFoundError):
        log()


def test_allow_covers_the_tools_of_an_agent(llm, oracle, tmp_path, work):  # noqa: F811
    log = oracle()
    lists(tmp_path, ["database"])
    add_agent(tmp_path / ".llmc", "database", DB)
    llm([hand("database")], [QUERY], "x", "ok", args=(*ASK, "--allow", "oracle_run-sql"))
    assert "run-sql" in str(calls(log))


@pytest.mark.parametrize("value", ['"database"', "[1]", '[""]'])
def test_wrong_code_agents(tmp_path, isolated, value):  # noqa: F811
    write_user(tmp_path, f"code_agents = {value}")
    with pytest.raises(LlmcError, match="code_agents"):
        config.load()


def test_gui_agents_in_code_mode(start, work):  # noqa: F811
    add_agent(work / ".llmc", "database", "tools: read_file, write_file")
    page = start(
        [hand("database")], [("read_file", {"path": "a.txt"})], "it says one", "ok",
        allow=("write_file", "run_agent"),
    )
    session = page.server.session
    session.cfg.code_agents = ["database", "gone"]
    session._reread(always=True)
    assert not any("gone" in w for w in page.get("/api/state")["warnings"])
    page.post("/api/settings", {"mode": "code"})
    state = page.get("/api/state")
    assert state["code_agents"] == ["database"] and any("gone" in w for w in state["warnings"])
    events = page.chat(text="go")
    assert "error" not in kinds(events)
    assert offered(page.llm.seen[1]) == ["read_file"]
    assert page.llm.seen[-1]["messages"][-1]["content"] == "it says one"


# --- the GUI ----------------------------------------------------------------


def test_gui_modes(start, work):  # noqa: F811
    page = start("a", "b")
    assert page.get("/api/state")["mode"] == "chat"
    page.chat(text="x")
    assert "tools" not in page.llm.seen[0]
    assert page.post("/api/settings", {"mode": "code"})[0] == 200
    state = page.get("/api/state")
    assert state["mode"] == "code" and "propose_plan" in [t["name"] for t in state["tools"]]
    page.chat(text="y")
    assert "Code mode" in page.llm.seen[1]["messages"][0]["content"]
    page.post("/api/settings", {"mode": "agent"})
    assert page.get("/api/state")["mode"] == "agent"
    assert page.post("/api/settings", {"mode": "x"})[0] == 400


def test_gui_agent_and_code_exclude_each_other(start, work):  # noqa: F811
    folder = work / ".llmc" / "agents"
    folder.mkdir(parents=True)
    (folder / "helper.md").write_text("---\ndescription: d\n---\nHelp.")
    page = start("a")
    page.post("/api/settings", {"mode": "code"})
    page.post("/api/settings", {"agent": "helper"})
    assert (page.get("/api/state")["mode"], page.get("/api/state")["agent"]) == ("agent", "helper")
    page.post("/api/settings", {"mode": "code"})
    assert (page.get("/api/state")["mode"], page.get("/api/state")["agent"]) == ("code", None)


def test_gui_review(start, work):  # noqa: F811
    page = start([PLAN], [EDIT, NEW], "Done.", "ok")
    page.post("/api/settings", {"mode": "code"})
    events = page.chat(page.answering("yes"), text="go")
    assert kinds(events).count("approval") == 1
    assert page.get("/api/library")["changed"] == 2
    assert [f["name"] for f in page.get("/api/changes")["files"]] == ["a.txt", "new/deep/b.txt"]
    (work / "a.txt").write_bytes(b"mine")
    status, reply = page.post("/api/review", {"action": "undo"})
    assert status == 200 and reply["others"] == ["a.txt"] and (work / "new").exists()
    assert page.post("/api/review", {"action": "undo", "files": ["a.txt"], "force": True})[1]["files"][0]["kind"] == "new"
    assert (work / "a.txt").read_bytes() == b"one\r\ntwo\r\n"
    assert page.post("/api/review", {"action": "keep"})[1]["files"] == []
    assert (work / "new/deep/b.txt").exists()
    page.chat(text="next")
    assert "I undid your changes to a.txt" in page.llm.seen[-1]["messages"][-1]["content"]
    assert page.server.session.changes.undone == []
    for body in ({"action": "x"}, {"action": "undo", "files": "a.txt"}):
        assert page.post("/api/review", body)[0] == 400


def test_gui_review_waits_for_the_reply(start, work):  # noqa: F811
    page = start([PLAN], "ok")
    page.post("/api/settings", {"mode": "code"})

    def on_event(e):
        if e["type"] == "approval":
            assert page.post("/api/review", {"action": "undo"})[0] == 502
            page.post("/api/answer", {"id": e["id"], "answer": "no"})

    page.chat(on_event, text="go")


def test_gui_continue_keeps_the_plan(start, work, monkeypatch):  # noqa: F811
    monkeypatch.setattr(coding, "STEPS", 1)
    page = start([PLAN], [EDIT], [("edit_file", {"path": "a.txt", "old_text": "two", "new_text": "2"})])
    page.post("/api/settings", {"mode": "code"})
    assert kinds(page.chat(page.answering("yes"), text="go"))[-1] == "paused"
    page.chat(text="Continue", **{"continue": True})
    assert (work / "a.txt").read_bytes() == b"1\r\ntwo\r\n"
    page.chat(text="Something else")
    assert (work / "a.txt").read_bytes() == b"1\r\ntwo\r\n"


def test_gui_changes_belong_to_their_folder(start, work, tmp_path):  # noqa: F811
    page = start([PLAN], [EDIT], "Done.")
    page.post("/api/settings", {"mode": "code"})
    page.chat(page.answering("yes"), text="go")
    other = tmp_path / "other"
    other.mkdir()
    session = page.server.session
    session.move(other)
    assert session.box.root == other and session.mode == "code" and session.changed()["files"] == []
    session.move(work)
    assert len(session.changed()["files"]) == 1


def test_gui_opens_a_chat_in_its_mode(start, work):  # noqa: F811
    page = start("a")
    page.post("/api/settings", {"mode": "code"})
    page.chat(text="x")
    chat_id = page.get("/api/library")["current"]
    page.post("/api/clear", {})
    page.post("/api/settings", {"mode": "chat"})
    page.post("/api/open", {"id": chat_id})
    assert page.get("/api/state")["mode"] == "code"


@pytest.mark.parametrize("path", ["review", "changes"])
def test_gui_needs_token(start, path):  # noqa: F811
    page = start()
    method = "POST" if path == "review" else "GET"
    assert page.raw(method, f"/api/{path}", None if method == "GET" else {}, headers={}).status == 401


def test_asking_at_the_terminal(monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))
    assert tools.ask_user("propose_plan", "- a.txt", False) == "yes"
    assert "--- Plan ---" in capsys.readouterr().err
