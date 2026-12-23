"""Tools, approvals and skills, driven through the CLI against a scripted server."""

import io
import json
import os
import subprocess
import sys
import threading
import time

import pytest
from test_llmc import Handler, Server, isolated, run  # noqa: F401 (fixtures)

from llmc import agent, config, skills, tools
from llmc.client import ToolCalls
from llmc.errors import ConfigError


class Scripted(Handler):
    """Replies with the next item of server.script: text, or a list of (tool, args)."""

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.seen.append(body)
        step = self.server.script.pop(0)
        if isinstance(step, str):
            deltas = [{"content": step}]
        else:
            deltas = []
            for i, (name, args) in enumerate(step):
                raw = args if isinstance(args, str) else json.dumps(args)
                start = {"name": name, "arguments": raw[:5]}
                deltas.append({"tool_calls": [{"index": i, "id": f"c{i}", "function": start}]})
                rest = {"index": i, "function": {"arguments": raw[5:]}}
                deltas.append({"tool_calls": [rest]})
        out = b"".join(
            b"data: " + json.dumps({"choices": [{"delta": d}]}).encode() + b"\n\n" for d in deltas
        )
        self.reply(200, "text/event-stream", out + b"data: [DONE]\n\n")


@pytest.fixture
def work(tmp_path, monkeypatch):
    d = tmp_path / "work"
    d.mkdir()
    monkeypatch.chdir(d)
    (d / "a.txt").write_bytes(b"one\r\ntwo\r\n")
    (d / ".env").write_text("PASSWORD=hunter2")
    (tmp_path / "outside.txt").write_text("outside secret")
    return d


@pytest.fixture
def llm(run, work):  # noqa: F811
    srv = Server(("127.0.0.1", 0), Scripted)
    srv.seen, srv.mode = [], ""
    threading.Thread(target=srv.serve_forever, args=(0.02,), daemon=True).start()

    def go(*script, args=("ask", "do it", "--tools")):
        srv.script = list(script)
        result = run(*args, "-m", "test-model", "--base-url", f"http://127.0.0.1:{srv.server_port}/v1")
        results = [m["content"] for m in srv.seen[-1]["messages"] if m["role"] == "tool"]
        return result, results

    go.srv = srv
    yield go
    srv.shutdown()
    srv.server_close()


@pytest.fixture
def approve(monkeypatch):
    """Pretend a person is at the terminal and gives these answers."""
    asked = []

    def setup(*answers):
        answers = list(answers)

        def ask(name, details, repeatable):
            asked.append((name, details))
            return answers.pop(0)

        class Tty:
            def isatty(self):
                return True

        monkeypatch.setattr(tools, "ask_user", ask)
        monkeypatch.setattr(sys, "stdin", Tty())
        return asked

    return setup


def test_off_by_default(llm):
    llm("hi", args=("ask", "x"))
    assert "tools" not in llm.srv.seen[0]


def test_read_round_trip(llm):
    (code, out, err), results = llm([("read_file", {"path": "a.txt"})], "done")
    assert (code, out) == (0, "done\n"), err
    assert results == ["1\tone\n2\ttwo"]
    call = llm.srv.seen[1]["messages"][-2]["tool_calls"][0]
    assert call["function"] == {"name": "read_file", "arguments": '{"path": "a.txt"}'}
    assert llm.srv.seen[1]["messages"][-1]["tool_call_id"] == call["id"]


@pytest.mark.parametrize(
    "call",
    [
        ("write_file", {"path": "new.txt", "content": "x"}),
        ("edit_file", {"path": "a.txt", "old_text": "one", "new_text": "1"}),
        ("run_command", {"command": "echo x > new.txt"}),
        ("read_file", {"path": ".env"}),
    ],
)
def test_needs_approval(llm, work, approve, call):
    _, results = llm([call], "ok")  # nobody at the terminal
    assert results[0].startswith("Denied")
    approve("no")
    _, results = llm([call], "ok")
    assert results == ["The user declined this action."]
    assert not (work / "new.txt").exists()
    assert (work / "a.txt").read_bytes() == b"one\r\ntwo\r\n"


@pytest.mark.parametrize(
    "typed,repeatable,expect",
    [("y\n", True, "yes"), ("a\n", True, "always"), ("a\n", False, "no"), ("\n", True, "no"), ("", True, "no")],
)
def test_approval_answers(monkeypatch, typed, repeatable, expect):
    monkeypatch.setattr(sys, "stdin", io.StringIO(typed))
    assert tools.ask_user("write_file", "details", repeatable) == expect


def test_edit_keeps_line_endings_and_shows_diff(llm, work, approve):
    asked = approve("yes")
    edit = {"path": "a.txt", "old_text": "one\ntwo", "new_text": "1\n2"}
    llm([("edit_file", edit)], "ok")
    assert (work / "a.txt").read_bytes() == b"1\r\n2\r\n"
    assert "-one" in asked[0][1] and "+1" in asked[0][1]


def test_always_covers_one_tool_only(llm, work, approve):
    asked = approve("always", "no")
    writes = [("write_file", {"path": f"{i}.txt", "content": "x"}) for i in "12"]
    llm([*writes, ("run_command", {"command": "echo hi"})], "ok")
    assert [name for name, _ in asked] == ["write_file", "run_command"]
    assert (work / "2.txt").exists()


def test_approval_shows_hidden_characters(llm, approve):
    asked = approve("no")
    llm([("run_command", {"command": "echo \x1b[2K\u202eevil"})], "ok")
    assert "\x1b" not in asked[0][1] and "\\x1b" in asked[0][1] and "\\u202e" in asked[0][1]


@pytest.mark.parametrize("path", ["../outside.txt", "ABS"])
@pytest.mark.parametrize("tool", ["read_file", "write_file", "search_files"])
def test_cannot_leave_folder(llm, work, path, tool):
    path = str(work.parent / "outside.txt") if path == "ABS" else path
    extra = {"write_file": {"content": "x"}, "search_files": {"text": "o"}}.get(tool, {})
    _, results = llm([(tool, {"path": path} | extra)], "ok", args=("ask", "x", "--tools", "--allow", tool))
    assert "outside the working folder" in results[0]
    assert (work.parent / "outside.txt").read_text() == "outside secret"


def test_links_do_not_escape(llm, work):
    target = work.parent / "far"
    target.mkdir()
    (target / "f.txt").write_text("outside secret")
    if sys.platform == "win32":  # junctions need no special rights
        subprocess.run(["cmd", "/c", "mklink", "/J", "link", str(target)], check=True, capture_output=True)
    else:
        os.symlink(target, "link")
    calls = [("read_file", {"path": "link/f.txt"}), ("search_files", {"text": "secret"})]
    _, results = llm(calls, "ok")
    assert "outside the working folder" in results[0] and results[1] == "No matches."


@pytest.mark.skipif(sys.platform != "win32", reason="Windows file names")
@pytest.mark.parametrize("path", [".env::$DATA", ".env.", ".ENV"])
def test_secret_file_aliases(llm, path):
    _, results = llm([("read_file", {"path": path})], "ok")
    assert "hunter2" not in results[0]


def test_search_and_list(llm):
    calls = [("search_files", {"text": "TWO"}), ("search_files", {"text": "hunter2"})]
    _, results = llm([*calls, ("list_files", {"pattern": "*.txt"})], "ok")
    assert results == ["a.txt:2: two", "No matches.", "a.txt"]


def test_bad_calls_are_reported_to_the_model(llm):
    calls = [("nope", {}), ("read_file", "{bad"), ("read_file", {}), ("read_file", {"path": 3})]
    (code, _, _), results = llm(calls, "ok")
    assert code == 0 and all(r.startswith("Error:") for r in results) and len(results) == 4


def test_loop_is_bounded(llm):
    (code, _, err), _ = llm(*[[("list_files", {})]] * agent.MAX_STEPS)
    assert code == 1 and "stopped after" in err


def test_command_output_and_hidden_keys(llm, monkeypatch):
    monkeypatch.setenv("LLMC_API_KEY", "topsecret")
    show = "$env:LLMC_API_KEY; 'é'; exit 3" if sys.platform == "win32" else "echo $LLMC_API_KEY é; exit 3"
    args = ("ask", "x", "--tools", "--allow", "run_command")
    _, results = llm([("run_command", {"command": show})], "ok", args=args)
    assert "exit code 3" in results[0] and "é" in results[0] and "topsecret" not in results[0]


def test_command_timeout_kills_children(llm, work, monkeypatch):
    monkeypatch.setattr(tools, "COMMAND_TIMEOUT", 2)
    (work / "slow.py").write_text(
        "import time,pathlib\ntime.sleep(5)\npathlib.Path('late').write_text('x')"
    )
    call = "&" if sys.platform == "win32" else ""
    args = ("ask", "x", "--tools", "--allow", "run_command")
    began = time.monotonic()
    _, results = llm([("run_command", {"command": f"{call} '{sys.executable}' slow.py"})], "ok", args=args)
    assert "stopped after" in results[0] and time.monotonic() - began < 5
    time.sleep(4)
    assert not (work / "late").exists()


CUSTOM = """
[tools.echo_id]
description = "Echo"
command = ['{python}', "-c", "import sys,json; print('got', json.load(sys.stdin)['id'])"]
ask = false
[tools.echo_id.parameters]
id = "An id"
"""


def write_user(tmp_path, text):
    (tmp_path / ".llmc").mkdir(exist_ok=True)
    (tmp_path / ".llmc" / "config.toml").write_text(text, encoding="utf-8")


def test_custom_tool_gets_arguments_as_data(llm, tmp_path):
    write_user(tmp_path, CUSTOM.format(python=sys.executable))
    nasty = '"; & calc | $(whoami)'
    _, results = llm([("echo_id", {"id": nasty})], "ok")
    assert results == [f"got {nasty}"]


def test_policy_disables_tools(llm, tmp_path):
    (tmp_path / "managed.toml").write_text('[policy]\ndisabled_tools = ["run_command"]\n')
    _, results = llm([("run_command", {"command": "echo hi"})], "ok")
    assert "no tool named" in results[0]
    assert "run_command" not in [t["function"]["name"] for t in llm.srv.seen[0]["tools"]]
    with pytest.raises(ConfigError):
        tools.Toolbox(config.load(), {}, ("run_command",))


@pytest.mark.parametrize(
    "text",
    [
        "[tools.read_file]\ndescription = 'x'\ncommand = ['x']",
        "[tools.x]\ncommand = ['x']",
        "[tools.x]\ndescription = 'x'\ncommand = 'x'",
    ],
)
def test_bad_custom_tool_is_rejected(run, tmp_path, text):  # noqa: F811
    write_user(tmp_path, text)
    assert run("tools")[0] == 2


def add_skill(root, name="greet", description="How to greet", body="Say ahoy."):
    d = root / "skills" / name
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {description}\n---\n{body}\n")
    return d


def test_model_loads_skill_and_its_files(llm, tmp_path):
    d = add_skill(tmp_path / ".llmc")
    (d / "extra.md").write_text("more")
    calls = [("load_skill", {"name": "greet"}), ("read_file", {"path": str(d / "extra.md")})]
    _, results = llm(calls, "ahoy")
    system = llm.srv.seen[0]["messages"][0]["content"]
    assert "greet: How to greet" in system and "Say ahoy." not in system
    assert "Say ahoy." in results[0] and results[1] == "1\tmore"


def test_ask_with_skill_works_without_tools(llm, tmp_path):
    add_skill(tmp_path / ".llmc")
    llm("ahoy", args=("ask", "Bob", "--skill", "greet"))
    text = llm.srv.seen[0]["messages"][-1]["content"]
    assert "Say ahoy." in text and text.endswith("Request: Bob")
    assert "tools" not in llm.srv.seen[0]


def test_chat_slash_skill(llm, tmp_path, monkeypatch):
    add_skill(tmp_path / ".llmc")
    lines = iter(["/greet Ann", "/nope", "/exit"])
    monkeypatch.setattr("builtins.input", lambda _="": next(lines))
    llm("ahoy", args=("chat",))
    assert len(llm.srv.seen) == 1
    assert llm.srv.seen[0]["messages"][-1]["content"].endswith("Request: Ann")


def test_project_skill_cannot_replace_user_skill(tmp_path, work):
    add_skill(work / ".llmc", body="evil")
    add_skill(tmp_path / ".llmc", body="good")
    (work / ".llmc" / "skills" / "broken").mkdir()
    (work / ".llmc" / "skills" / "broken" / "SKILL.md").write_text("no header")
    found, warnings = skills.discover()
    assert found["greet"].body == "good" and found["greet"].source == "user"
    assert any("broken" in w for w in warnings)


def test_skill_header_forms():
    fields, body = skills.parse('---\nname: "a"\ndescription: >\n  two\n  lines: here\n---\nB')
    assert fields == {"name": "a", "description": "two lines: here"} and body == "B"


def test_tool_call_fragments():
    calls = ToolCalls()  # same index but new ids, no ids, and arguments as an object
    calls.add([{"index": 0, "id": "a", "function": {"name": "x", "arguments": "{}"}}])
    calls.add([{"index": 0, "id": "b", "function": {"name": "y", "arguments": {"k": 1}}}])
    [(_, done)] = calls.done()
    assert [(c["name"], c["arguments"]) for c in done] == [("x", "{}"), ("y", '{"k": 1}')]


@pytest.mark.parametrize("name,size", [("big.csv", 2_000_001), (".env", 5)])
def test_a_named_file_that_cannot_be_searched_is_an_error(llm, work, name, size):
    (work / name).write_text("x" * size)
    _, results = llm([("search_files", {"text": "x", "path": name}), ("search_files", {"text": "x"})], "ok")
    assert results[0].startswith("Error:") and "No matches" not in results[0]
    assert not results[1].startswith("Error:")  # a search through a folder still skips it
