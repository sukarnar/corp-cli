"""Saved chats and prompts, through the CLI and the GUI."""

import itertools
import json
import sys
import time

import pytest
from test_gui import start  # noqa: F401
from test_llmc import isolated, run, set_stdin  # noqa: F401
from test_tools import approve, llm, work  # noqa: F401

from llmc import cli, config, store
from llmc.errors import ConfigError, LlmcError


@pytest.fixture
def talk(llm, monkeypatch):  # noqa: F811
    """Run llmc chat with these lines typed."""

    def go(*lines, script=(), args=()):
        typed = iter(lines)

        def fake_input(_):
            try:
                return next(typed)
            except StopIteration:
                raise EOFError from None

        monkeypatch.setattr("builtins.input", fake_input)
        llm.srv.script = list(script)
        url = f"http://127.0.0.1:{llm.srv.server_port}/v1"
        return llm.run("chat", "-m", "m", "--base-url", url, *args)

    return go


@pytest.fixture(autouse=True)
def _give_run(request):
    if "llm" in request.fixturenames:
        request.getfixturevalue("llm").run = request.getfixturevalue("run")


@pytest.fixture(autouse=True)
def _exact_clock(monkeypatch):
    """Python 3.11 on Windows has a coarse clock, and these tests save chats within one tick."""
    ticks = itertools.count(time.time_ns(), 1_000_000)
    monkeypatch.setattr(time, "time_ns", lambda: next(ticks))


def sent(llm):  # noqa: F811
    return [(m["role"], m["content"]) for m in llm.srv.seen[-1]["messages"]]


def only():
    (info,) = store.recent()
    return store.load(info.id)


def test_chat_is_saved_and_resumed(talk, llm):  # noqa: F811
    talk("first question", script=["one"])
    chat = only()
    assert chat.info.title == "first question"
    code, out, err = talk("second", script=["two"], args=("--resume", chat.info.id))
    assert code == 0 and "> first question" in out and "one" in out, err
    assert sent(llm) == [("user", "first question"), ("assistant", "one"), ("user", "second")]
    assert len(only().messages) == 4  # still one chat


def test_resume_takes_the_latest(talk, llm):  # noqa: F811
    talk("a", "/clear", "b", script=["1", "2"])
    assert [i.title for i in store.recent()] == ["b", "a"]
    talk("c", script=["3"], args=("--resume",))
    assert sent(llm)[0] == ("user", "b")
    talk("/resume " + store.recent()[1].id, "d", script=["4"])
    assert sent(llm)[0] == ("user", "a")


def test_model_command_lists_and_switches(talk, llm):  # noqa: F811
    _, out, _ = talk("/model", "/model b", "x", script=["ok"])
    assert "test-model" in out and llm.srv.seen[-1]["model"] == "b"


def test_failed_turn_keeps_the_prompt_but_not_for_the_model(talk):
    talk("long prompt", script=[""])
    chat = only()
    assert chat.messages == [] and chat.last_prompt() == "long prompt"


def test_tool_steps_survive_resume(talk, llm):  # noqa: F811
    talk("read it", script=[[("read_file", {"path": "a.txt"})], "done"], args=("--tools",))
    assert [e["type"] for e in only().log] == ["user", "tool", "tool_done", "text"]
    talk("more", script=["ok"], args=("--tools", "--resume"))
    assert [m[0] for m in sent(llm)] == ["system", "user", "assistant", "tool", "assistant", "user"]


def test_warns_when_the_server_changed(talk):
    talk("secret plan", script=["ok"])
    chat = only()
    chat.save("https://other.test/v1", "m", None)
    _, _, err = talk(args=("--resume",))
    assert "was held with https://other.test/v1" in err


@pytest.mark.parametrize("how", ["flag", "config", "policy"])
def test_saving_can_be_turned_off(talk, tmp_path, how):
    (tmp_path / ".llmc").mkdir()
    if how == "config":
        (tmp_path / ".llmc" / "config.toml").write_text("history = false\n")
    if how == "policy":
        (tmp_path / "managed.toml").write_text("[policy]\nhistory = false\n")
        (tmp_path / ".llmc" / "config.toml").write_text("history = true\n")
    _, _, err = talk("x", script=["y"], args=("--no-history",) if how == "flag" else ())
    assert "not saved" in err and not store.folder("history").exists()


def test_policy_cannot_force_saving(tmp_path):
    (tmp_path / "managed.toml").write_text("[policy]\nhistory = true\n")
    with pytest.raises(ConfigError, match="only be false"):
        config.load()


def test_ask_is_saved_only_for_a_person(llm, monkeypatch):  # noqa: F811
    llm("hi", args=("ask", "from a script"))
    assert store.recent() == []
    monkeypatch.setattr(cli, "is_person", lambda: True)
    llm("hi", args=("ask", "typed"))
    assert only().messages[-1]["content"] == "hi"


def test_unwritable_history_does_not_stop_the_chat(talk, tmp_path):
    (tmp_path / ".llmc").mkdir()
    (tmp_path / ".llmc" / "history").write_text("a file, not a folder")
    code, out, err = talk("x", "y", script=["one", "two"])
    assert "two" in out and err.count("not being saved") == 1


def test_two_windows_do_not_overwrite_each_other():
    a = store.Chat()
    a.add({"type": "user", "text": "start"})
    a.save("s", "m", None)
    b = store.load(a.info.id)
    for chat, text in ((a, "from a"), (b, "from b")):
        chat.add({"type": "user", "text": text})
        chat.save("s", "m", None)
    assert {store.load(i.id).last_prompt() for i in store.recent()} == {"from a", "from b"}
    assert not list(store.folder("history").glob("*.tmp"))


def test_history_command(run, talk):  # noqa: F811
    talk("about Invoices", "/clear", "other", script=["r1", "needle"])
    assert "about Invoices" in run("history")[1]
    assert "other" in run("history", "list", "NEEDLE")[1]
    assert "Invoices" not in run("history", "list", "needle")[1]
    first = store.recent()[1].id
    assert "r1" in run("history", "show", first)[1]
    assert run("history", "delete", first)[0] == 0
    assert run("history", "show", first)[0] == 1
    assert run("history", "delete")[0] == 2
    assert "Deleted 1" in run("history", "delete", "--all")[1]
    assert store.recent() == []


@pytest.mark.parametrize("bad", ["../config", "..", "x", "C:aaaaaa", "AAAAAAAA"])
def test_ids_and_names_cannot_leave_the_folder(bad):
    with pytest.raises(LlmcError):
        store.load(bad)
    with pytest.raises(LlmcError):
        store.delete(bad)
    if bad not in ("x", "AAAAAAAA"):
        with pytest.raises(LlmcError):
            store.save_prompt(bad, "text")


def test_damaged_chat_is_skipped(run, talk):  # noqa: F811
    talk("good", script=["ok"])
    for n, text in enumerate(["", "{}", "[]\n[]", '{"id": "x", "title": 3}\n{}', "\udcff"]):
        path = store.folder("history") / f"0000000{n}.jsonl"
        path.write_bytes(text.encode("utf-8", "surrogateescape"))
    assert [i.title for i in store.recent()] == ["good"]
    assert [i.title for i in store.recent("good")] == ["good"]
    code, _, err = run("history", "show", "00000001")
    assert code == 1 and "cannot read" in err


def test_prompts(run, talk, llm, monkeypatch):  # noqa: F811
    talk("Summarize this in three points", "/save summary", script=["ok"])
    assert "Summarize" in run("prompts")[1]
    talk("/prompt summary the text", script=["ok"])
    assert sent(llm)[-1][1] == "Summarize this in three points\n\nthe text"
    llm("ok", args=("ask", "--prompt", "summary", "more"))
    assert sent(llm)[-1][1] == "Summarize this in three points\n\nmore"
    code, _, err = run("prompts", "save", "summary", "new")
    assert code == 1 and "already" in err
    assert run("prompts", "save", "summary", "new", "text", "--replace")[0] == 0
    assert run("prompts", "show", "summary")[1] == "new text\n"
    set_stdin(monkeypatch, "piped é".encode())
    assert run("prompts", "save", "piped")[0] == 0
    assert store.prompts() == {"piped": "piped é", "summary": "new text"}
    assert run("prompts", "delete", "summary")[0] == 0
    assert run("prompts", "show", "summary")[0] == 1


@pytest.mark.skipif(sys.platform == "win32", reason="Windows uses the folder's rights")
def test_files_are_private():
    chat = store.Chat()
    chat.save("s", "m", None)
    path = store.folder("history") / f"{chat.info.id}.jsonl"
    assert path.stat().st_mode & 0o077 == 0


# --- GUI ---


def test_gui_saves_opens_and_deletes(start):  # noqa: F811
    page = start("one", "two", "three")
    page.chat(text="first")
    page.post("/api/clear", {})
    page.chat(text="second")
    library = page.get("/api/library")
    assert [c["title"] for c in library["chats"]] == ["second", "first"]
    second, first = (c["id"] for c in library["chats"])
    assert library["current"] == second
    assert page.post("/api/open", {"id": first}) == (200, {"notes": [], "folder": ""})
    assert [e["text"] for e in page.get("/api/state")["log"]] == ["first", "one"]
    page.chat(text="more")
    assert [m["content"] for m in page.llm.seen[-1]["messages"]] == ["first", "one", "more"]
    assert page.post("/api/forget", {"id": first})[0] == 200  # the open one
    assert page.get("/api/state")["log"] == []
    assert [c["id"] for c in page.get("/api/library")["chats"]] == [second]
    assert page.post("/api/open", {"id": "../../x"})[0] == 502


def test_gui_and_cli_share_chats(start, talk, llm):  # noqa: F811
    page = start("from the gui")
    page.chat(text="hello")
    talk("next", script=["from the cli"], args=("--resume",))
    assert [m[1] for m in sent(llm)] == ["hello", "from the gui", "next"]
    page.post("/api/open", {"id": store.recent()[0].id})
    assert page.get("/api/state")["log"][-1]["text"] == "from the cli"


def test_gui_open_restores_agent_and_warns(start, tmp_path):  # noqa: F811
    folder = tmp_path / ".llmc" / "agents"
    folder.mkdir(parents=True)
    (folder / "helper.md").write_text("---\ndescription: d\n---\nHelp.\n")
    page = start("ok")
    page.post("/api/settings", {"agent": "helper"})
    page.chat(text="x")
    page.post("/api/clear", {})
    page.post("/api/settings", {"agent": None})
    chat = only()
    page.post("/api/open", {"id": chat.info.id})
    assert page.get("/api/state")["agent"] == "helper"
    chat.save("https://other.test/v1", "m", "gone")
    _, reply = page.post("/api/open", {"id": chat.info.id})
    assert "other.test" in reply["notes"][0] and "gone" in reply["notes"][1]
    assert page.get("/api/state")["agent"] is None


def test_gui_prompts(start):  # noqa: F811
    page = start()
    assert page.post("/api/save-prompt", {"name": "a", "text": "Do it"})[0] == 200
    assert page.post("/api/save-prompt", {"name": "a", "text": "Again"})[0] == 502
    assert page.post("/api/save-prompt", {"name": "../a", "text": "x"})[0] == 502
    assert page.get("/api/library")["prompts"] == [{"name": "a", "text": "Do it"}]
    assert page.post("/api/delete-prompt", {"name": "a"})[0] == 200
    assert page.get("/api/library")["prompts"] == []


@pytest.mark.parametrize("path", ["open", "forget", "save-prompt", "delete-prompt"])
def test_gui_needs_token(start, path):  # noqa: F811
    page = start()
    assert page.raw("POST", f"/api/{path}", {}, headers={}).status == 401
    assert page.raw("GET", "/api/library", headers={}).status == 401


def test_gui_can_be_off(start):  # noqa: F811
    page = start("ok", flags={"history": False})
    page.chat(text="x")
    library = page.get("/api/library")
    assert library["history"] is False and library["chats"] == []
    assert json.dumps(page.get("/api/state")["log"]).count("ok") == 1
