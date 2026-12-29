"""Choosing another working folder in the GUI."""

import json
import os
import sys
from pathlib import Path

import pytest
from test_llmc import isolated, run  # noqa: F401
from test_schedule import page, ready, tasks, write_agent  # noqa: F401
from test_tools import llm, work  # noqa: F401

from llmc import store


def act(page, action, path=""):  # noqa: F811
    return page.post("/api/folder", {"action": action, "path": str(path)})


@pytest.fixture
def other(tmp_path, work):  # noqa: F811
    """A project with an agent and a skill of its own. work: resets the current folder afterwards."""
    folder = tmp_path / "other place"
    write_agent(folder / ".llmc", "read_file")
    (folder / ".llmc" / "agents" / "helper.md").rename(folder / ".llmc" / "agents" / "local.md")
    skill = folder / ".llmc" / "skills" / "here"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: here\ndescription: Only here\n---\nx\n")
    (folder / "sub").mkdir()
    (folder / "a.txt").write_text("x")
    return folder


def test_look_around(page, other, work):  # noqa: F811
    status, shown = act(page, "show")
    assert status == 200 and shown["path"] == shown["current"] == str(Path.cwd())
    shown = act(page, "show", f'"{other}"')[1]
    assert [f["name"] for f in shown["folders"]] == ["sub"]  # no files, nothing hidden
    assert shown["parent"] == str(other.parent) and shown["folders"][0]["path"] == str(other / "sub")
    assert not shown["broad"] and act(page, "show", Path(other.anchor))[1]["broad"]
    assert act(page, "show", Path.home())[1]["broad"]
    for bad in ("sub", str(other / "none"), str(other / "a.txt")):
        assert act(page, "show", bad)[0] != 200 and act(page, "use", bad)[0] != 200
    assert act(page, "use")[0] != 200
    if sys.platform == "win32":
        assert os.environ["SystemDrive"] + "\\" in shown["places"]


def test_work_there(page, other, work):  # noqa: F811
    session, old = page.server.session, Path.cwd()
    session.change({"agent": "helper"})
    session.box.allowed.add("write_file")
    session.saved.messages.append({"role": "user", "content": "x"})
    assert act(page, "use", other) == (200, {"note": ""})
    state = page.get("/api/state")
    assert state["folder"] == str(other) and Path.cwd() == other and state["agent"] == "helper"
    assert "local" in {a["name"] for a in state["agents"]} and "here" in {s["name"] for s in state["skills"]}
    assert "write_file" not in session.box.allowed and session.messages  # asks again; the chat goes on
    assert page.get("/api/agents")["folder"] == page.get("/api/schedules")["folder"] == str(other)
    assert act(page, "show")[1]["recent"] == [str(old)]
    # An agent that only exists there
    session.change({"agent": "local"})
    assert "local is not available" in act(page, "use", old)[1]["note"]
    assert page.get("/api/state")["agent"] is None


def test_not_while_a_reply_is_written(page, other):  # noqa: F811
    old = Path.cwd()
    with page.server.session.idle():
        assert act(page, "use", other)[0] != 200
    assert Path.cwd() == old


def test_a_folder_that_cannot_be_used_changes_nothing(page, other, monkeypatch):  # noqa: F811
    from llmc.errors import LlmcError

    session, old = page.server.session, Path.cwd()

    def fail(always=False):
        raise LlmcError("no")

    monkeypatch.setattr(session, "_reread", fail)
    assert act(page, "use", other)[1]["error"] == "no"
    assert Path.cwd() == old == session.planner.folder and store.recent_folders() == []


def test_paths_relative_to_the_old_folder(page, other, ready, monkeypatch):  # noqa: F811
    session, old = page.server.session, Path.cwd()
    monkeypatch.setenv("LLMC_CONFIG", os.path.relpath(ready / "config.toml"))
    monkeypatch.setenv("LLMC_CA_BUNDLE", "ca.pem")
    session.cfg.given["client_cert"] = "me.pem"
    assert act(page, "use", other)[0] == 200
    assert Path(os.environ["LLMC_CONFIG"]).samefile(ready / "config.toml")
    assert os.environ["LLMC_CA_BUNDLE"] == str(old / "ca.pem") and session.cfg.given["client_cert"] == str(old / "me.pem")


def test_a_chat_knows_its_folder(page, other):  # noqa: F811
    session, old = page.server.session, Path.cwd()
    page.chat(text="hi")
    chat = session.saved.info.id
    assert page.post("/api/open", {"id": chat})[1]["folder"] == ""
    act(page, "use", other)
    assert page.post("/api/open", {"id": chat})[1]["folder"] == str(old)
    # Chats from before this was saved
    path = store.folder("history") / f"{chat}.jsonl"
    first, second = path.read_text("utf-8").splitlines()
    body = json.loads(second)
    del body["folder"]
    path.write_text(f"{first}\n{json.dumps(body)}\n", "utf-8")
    assert page.post("/api/open", {"id": chat})[1]["folder"] == ""


def test_recent_folders_and_folded_regions_share_a_file(ready):  # noqa: F811
    store.save_closed_regions(["chats"])
    for i in range(10):
        store.remember_folder(f"f{i}")
    store.remember_folder("f5")
    assert store.recent_folders() == ["f5", "f9", "f8", "f7", "f6", "f4", "f3", "f2"]
    assert store.closed_regions() == ["chats"]
    store.save_closed_regions([])
    assert store.recent_folders()[0] == "f5"
    store.folder("gui.json").write_text('{"closed": 3, "folders": [1, "a"]}')
    assert store.recent_folders() == ["a"] and store.closed_regions() == []
