"""The Agents page: seeing, making and changing agent files."""

import pytest
from test_llmc import isolated, run  # noqa: F401
from test_schedule import page, ready, tasks, write_agent  # noqa: F401
from test_tools import llm, work  # noqa: F401

from llmc import agents, editor, installer, skills

FORM = {
    "action": "save", "name": "contracts", "description": "Answers questions", "tools": ["read_file", "look"],
    "model": "", "folder": "", "body": "Be brief.\n\n- Name the file.",
}  # fmt: skip


def shown(page, name="helper"):  # noqa: F811
    return next(a for a in page.get("/api/agents")["agents"] if a["name"] == name)


def edit(page, a, **change):  # noqa: F811
    form = {"action": "save", "path": a["path"], "stamp": a["stamp"], "name": a["name"], "description": a["about"]}
    return page.post("/api/agent", form | {key: a[key] for key in ("tools", "model", "folder", "body")} | change)


def test_make_change_remove(page, ready, work):  # noqa: F811
    assert page.post("/api/agent", FORM)[0] == 200
    path = ready / "agents" / "contracts.md"
    assert path.read_text() == "---\ndescription: Answers questions\ntools: read_file, look\n---\nBe brief.\n\n- Name the file.\n"
    # It can be used at once
    assert page.post("/api/settings", {"agent": "contracts"})[0] == 200
    a = shown(page, "contracts")
    assert a["used"] and a["editable"] and not a["problem"] and a["works_in"] == str(work)
    page.post("/api/settings", {"model": "chosen"})
    assert edit(page, a, description='"Quoted"', tools=["look"], folder=str(ready))[0] == 200
    state = page.get("/api/state")
    assert [t["name"] for t in state["tools"]] == ["look", "update_checklist"] and state["folder"] == str(ready) and state["model"] == "chosen"
    assert agents.discover()[0]["contracts"].description == '"Quoted"'
    # With an old form, nothing is overwritten
    status, reply = edit(page, a)
    assert status == 502 and "changed meanwhile" in reply["error"]
    for _ in range(2):
        a = shown(page, "contracts")
        assert page.post("/api/agent", {"action": "remove", "path": a["path"], "stamp": a["stamp"]})[0] == 200
        assert page.get("/api/state")["agent"] is None and "contracts" not in agents.discover()[0]
        page.post("/api/agent", FORM)
    assert (ready / "agents" / "contracts.md.old").exists() and (ready / "agents" / "contracts.md.old2").exists()


@pytest.mark.parametrize(
    ("change", "says"),
    [
        ({"name": ""}, "name"), ({"name": "../x"}, "usable"), ({"name": "A b"}, "usable"), ({"name": "helper"}, "already"),
        ({"description": " "}, "Describe"), ({"body": "\n"}, "instructions"), ({"tools": "read_file"}, "format"),
        ({"tools": ["a, b"]}, "format"), ({"folder": "no-such-folder"}, "does not exist"), ({"folder": "a\nmodel: x"}, "one line"),
        ({"path": "C:\\Windows\\win.ini"}, "no longer exists"), ({"action": "x"}, "unknown"),
    ],
)  # fmt: skip
def test_mistakes(page, ready, change, says):  # noqa: F811
    status, reply = page.post("/api/agent", FORM | change)
    assert status == 502 and says in reply["error"]
    assert [p.name for p in (ready / "agents").iterdir()] == ["helper.md"]


def test_text_cannot_add_settings(page, ready):  # noqa: F811
    assert page.post("/api/agent", FORM | {"description": "a\ntools: run_command\n---", "model": "m\nfolder: C:\\"})[0] == 200
    made = agents.discover()[0]["contracts"]
    assert made.tools == ("read_file", "look") and made.folder is None and made.description == "a tools: run_command ---"


def test_shows_why_one_is_not_used(page, ready, work):  # noqa: F811
    write_agent(work / ".llmc")
    write_agent(ready, "read_file, no_such_tool")
    (ready / "agents" / "broken.md").write_text("no header")
    mine, project = [a for a in page.get("/api/agents")["agents"] if a["name"] == "helper"]
    assert mine["source"] == "user" and "no_such_tool" in mine["problem"]
    assert "needs no_such_tool. Set this up in config.toml" in mine["problem"]
    installer.install(["apex-theme"])
    assert "Choose Set up" in shown(page, "apex-theme")["problem"]
    assert project["replaced_by"] == "user" and not project["used"] and project["editable"]
    broken = shown(page, "broken")
    assert "must start with" in broken["problem"] and not broken["editable"]
    # Files copied while llmc runs are found when the page opens
    assert page.post("/api/agent", {"action": "reload"})[1] == {"changed": True}
    assert any("broken" in w for w in page.get("/api/state")["warnings"])
    (ready / "agents" / "broken.md").unlink()
    assert page.post("/api/agent", {"action": "reload"})[1] == {"changed": True}
    assert not any("broken" in w for w in page.get("/api/state")["warnings"])
    assert page.post("/api/agent", {"action": "reload"})[1] == {"changed": False}
    # A project's agent stays inside the project
    status, reply = edit(page, project, folder=str(ready))
    assert status == 502 and "inside the project" in reply["error"]


def test_managed_ones_are_not_changed(page, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr("llmc.config.managed_path", lambda: tmp_path / "it" / "config.toml")
    write_agent(tmp_path / "it", "read_file")
    a = next(a for a in page.get("/api/agents")["agents"] if a["source"] == "managed")
    assert a["used"] and not a["editable"] and edit(page, a, body="x")[0] == 502
    assert page.post("/api/agent", {"action": "remove", "path": a["path"], "stamp": a["stamp"]})[0] == 502


def test_not_while_a_reply_is_written(page):  # noqa: F811
    session = page.server.session
    with session.idle():
        status, reply = page.post("/api/agent", FORM)
        assert status == 502 and "reply is being written" in reply["error"]
        assert page.post("/api/agent", {"action": "reload"})[1] == {"changed": False}
        assert page.get("/api/agents")["agents"]
    assert page.post("/api/agent", FORM)[0] == 200


def test_changed_agents_ask_again(page):  # noqa: F811
    page.post("/api/settings", {"agent": "helper"})
    page.server.session.box.allowed.add("write_file")
    page.post("/api/agent", {"action": "reload"})
    first = page.server.session.box
    page.post("/api/agent", {"action": "reload"})
    assert page.server.session.box is first  # nothing changed
    edit(page, shown(page), body="Something else.")
    assert page.server.session.agent.body == "Something else." and page.server.session.box.allowed == set()


def test_tools_and_token(page):  # noqa: F811
    tools = {t["name"]: t for t in page.get("/api/agents")["tools"]}
    assert tools["read_file"]["asks"] == "no" and tools["write_file"]["asks"] == "yes"
    assert tools["look"]["group"] == "Your own" and tools["look"]["asks"] == "no"
    assert page.raw("GET", "/api/agents", headers={}).status == 401
    assert page.raw("POST", "/api/agent", FORM, headers={}).status == 401


# --- only the lines that differ change ---

OLD = """---
# my note
name: x
description: >
  Two
  lines
tools: [read_file, look]
---

Do it.
  Indented
"""


def wanted(**change):
    return {"description": "Two lines", "tools": ["look", "read_file"], "model": None, "folder": None, "body": "Do it.\n  Indented"} | change


def test_rewrite_keeps_the_rest():
    assert editor.rewrite(OLD, "x", wanted()) == OLD
    assert editor.rewrite(OLD, "x", wanted(description="New")) == OLD.replace(">\n  Two\n  lines", "New")
    assert editor.rewrite(OLD, "x", wanted(folder="C:\\a b", model="m")) == OLD.replace("look]\n", "look]\nmodel: m\nfolder: C:\\a b\n")
    assert "tools: read_file, more\n" in editor.rewrite(OLD, "x", wanted(tools=["more", "read_file"]))
    assert "tools:\n---" in editor.rewrite(OLD, "x", wanted(tools=[]))
    text = editor.rewrite(OLD, "x", wanted(folder="C:\\a", body="New"))
    assert text.endswith("folder: C:\\a\n---\nNew\n") and "# my note" in text
    assert editor.rewrite(text, "x", wanted(body="New")) == text.replace("folder: C:\\a\n", "")
    for value in ('"a" and "b"', "'x'", ">", "|-", "a: b # c"):
        assert skills.parse(editor.rewrite(OLD, "x", wanted(description=value)))[0]["description"] == value


def test_ready_made_ones_can_still_be_updated(page, ready):  # noqa: F811
    installer.install(["reviewer"])
    a = shown(page, "reviewer")
    assert edit(page, a, folder=str(ready))[0] == 200
    assert installer.install(["reviewer"])[0].state == "same"
    assert agents.discover()[0]["reviewer"].folder == ready


def test_windows_line_ends_stay(page, ready):  # noqa: F811
    path = ready / "agents" / "helper.md"
    path.write_bytes(path.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    assert edit(page, shown(page), body="One\nTwo")[0] == 200
    data = path.read_bytes()
    assert data.endswith(b"\r\nOne\r\nTwo\r\n") and data.count(b"\n") == data.count(b"\r\n")
