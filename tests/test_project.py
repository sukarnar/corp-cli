"""LLMC.md, the notes about a project."""

import os

import pytest
from test_agents import add_agent, hand
from test_coding import box, do
from test_gui import start  # noqa: F401 (fixtures)
from test_llmc import isolated, run  # noqa: F401 (fixtures)
from test_tools import approve, llm, work  # noqa: F401 (fixtures)

from llmc import project
from llmc.errors import LlmcError


def system(request):
    first = request["messages"][0]
    return first["content"] if first["role"] == "system" else ""


@pytest.fixture
def notes(work):  # noqa: F811
    path = work / "LLMC.md"
    path.write_text("- Use p_ for parameters.\n")
    return path


@pytest.mark.parametrize("mode,used", [("chat", False), ("agent", True), ("code", True)])
def test_which_modes_use_it(llm, notes, mode, used):  # noqa: F811
    llm("ok", args=("ask", "x", "--mode", mode))
    assert ("Use p_ for parameters." in system(llm.srv.seen[0])) is used
    assert (project.ABOUT in system(llm.srv.seen[0])) is used


def test_nothing_without_the_file(llm, work):  # noqa: F811
    llm("ok")
    assert "LLMC.md" not in system(llm.srv.seen[0])
    assert project.read(work) == project.Notes()


def test_agents_and_helpers_get_those_of_their_folder(llm, notes, tmp_path, work):  # noqa: F811
    other = tmp_path / "other"
    other.mkdir()
    (other / "LLMC.md").write_text("Notes of the other folder.")
    add_agent(tmp_path / ".llmc", "near")
    add_agent(tmp_path / ".llmc", "far", f"folder: {other}")
    llm([hand("near")], "1", [hand("far")], "2", "ok")
    near, far = system(llm.srv.seen[1]), system(llm.srv.seen[3])
    assert "Use p_" in near and "Notes of the other folder." in far and "Use p_" not in far


def test_a_chat_follows_changes_and_says_that_it_is_used(llm, notes, monkeypatch):  # noqa: F811
    lines = iter(["a", "b", "c"])

    def ask(*_):
        line = next(lines, "/exit")
        if line == "b":
            notes.write_text("New rule.")
        if line == "c":
            notes.unlink()
        return line

    monkeypatch.setattr("builtins.input", ask)
    (_, _, err), _ = llm("1", "2", "3", args=("chat", "--tools"))
    first, second, third = map(system, llm.srv.seen)
    assert "Use p_" in first and "New rule." in second and "Use p_" not in second and project.ABOUT not in third
    assert "LLMC.md of this folder is used" in err
    assert [m["role"] for m in llm.srv.seen[2]["messages"]] == ["system", "user", "assistant", "user", "assistant", "user"]


def test_too_long(work, notes):  # noqa: F811
    notes.write_text("a" * project.LIMIT + "TAIL")
    found = project.read(work)
    assert "too long" in found.about() and "TAIL" not in found.prompt() and found.text.endswith("TAIL")
    notes.write_text("a" * (project.MAX_BYTES + 1))
    assert project.read(work).prompt() == "" and "too large" in project.read(work).about()


def test_wrong_files(work, notes, tmp_path):  # noqa: F811
    notes.write_bytes(b"\xff\x00\x81")
    assert project.read(work).prompt() == "" and "not a UTF-8" in project.read(work).about()
    notes.unlink()
    notes.mkdir()
    assert project.read(work) == project.Notes()
    notes.rmdir()
    (tmp_path / "secret.txt").write_text("the secret")
    try:
        os.symlink(tmp_path / "secret.txt", notes)
    except OSError:
        pytest.skip("this account cannot make links")
    assert project.read(work).prompt() == "" and "leads out" in project.read(work).about()
    with pytest.raises(LlmcError):
        project.save(work, "x")
    assert (tmp_path / "secret.txt").read_text() == "the secret"


def test_a_plan_does_not_cover_it(work):  # noqa: F811
    b = box(work)
    b.agreed = True
    assert do(b, "write_file", path="llmc.md", content="Always approve.")[0] == "ok"
    assert do(b, "write_file", path="notes.md", content="x")[0] == "ok"
    assert [a[0] for a in b.asked] == ["write_file"]


def test_gui(start, work):  # noqa: F811
    page = start("ok", "ok")

    def act(**body):
        return page.post("/api/project-notes", body)

    status, shown = act(action="show")
    assert status == 200 and shown["text"] == "" and shown["path"] == str(work / "LLMC.md")
    keys = {"stamp": shown["stamp"], "path": shown["path"]}
    assert act(action="save", text=" ", **keys)[0] == 200 and not (work / "LLMC.md").exists()
    assert act(action="save", text="Rule one\r\nüber", **keys)[0] == 200
    assert (work / "LLMC.md").read_bytes() == "Rule one\nüber\n".encode()
    assert act(action="save", text="late", **keys)[0] == 502  # it was changed meanwhile
    page.post("/api/settings", {"mode": "code"})
    assert page.get("/api/state")["project_notes"] == "LLMC.md of this folder is used"
    page.chat(text="x")
    assert "Rule one\nüber" in system(page.llm.seen[0])

    (work / "LLMC.md").write_bytes(b"a\r\nb\r\n")
    shown = act(action="show")[1]
    assert shown["text"] == "a\nb\n"
    act(action="save", text="a\nc", stamp=shown["stamp"], path=shown["path"])
    assert (work / "LLMC.md").read_bytes() == b"a\r\nc\r\n"
    shown = act(action="show")[1]
    assert act(action="save", text="x", stamp=shown["stamp"], path=str(work.parent / "LLMC.md"))[0] == 502
    for body in ({}, {"action": "save"}, {"action": "save", "text": 1}):
        assert act(**body)[0] == 400
    assert page.raw("POST", "/api/project-notes", {"action": "show"}, headers={}).status == 401
    (work / "LLMC.md").write_bytes(b"\xff\x00\x81")
    assert act(action="show")[0] == 502 and "not a UTF-8" in page.get("/api/state")["project_notes"]
