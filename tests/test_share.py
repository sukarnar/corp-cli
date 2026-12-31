"""Sharing agents and skills in one file."""

import base64
import io
import json
import zipfile

import pytest
from test_agents import add_agent
from test_gui import start  # noqa: F401 (fixtures)
from test_llmc import isolated, run  # noqa: F401 (fixtures)
from test_tools import work  # noqa: F401 (fixtures)

from llmc import agents, cli, config, share, skills
from llmc.errors import LlmcError

SKILL = "---\nname: notes\ndescription: Writes notes\n---\nWrite notes.\n"
AGENT = "---\ndescription: Helps\ntools: read_file, write_file\n---\nHelp.\n"


@pytest.fixture
def home(tmp_path, isolated, work):  # noqa: F811
    folder = tmp_path / ".llmc"
    folder.mkdir(exist_ok=True)
    return folder


def add_skill(home, name="notes", text=SKILL, **files):
    folder = home / "skills" / name
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(text)
    return folder


def packed(files, mark='{"llmc_share": 1}'):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        if mark:
            z.writestr("llmc.json", mark)
        for name, text in files.items():
            z.writestr(name, text)
    return out.getvalue()


def look(item):
    return share.look(item, config.load())


def test_there_and_back(home, work):  # noqa: F811
    add_agent(home, "helper", f"tools: read_file\nfolder: {work}\nmodel: big")
    (home / "tests").mkdir()
    (home / "tests" / "helper.toml").write_text('[[test]]\nname = "a"\nask = "x"\ncontains = ["y"]\n')
    folder = add_skill(home)
    (folder / "scripts").mkdir()
    (folder / "scripts" / "a.py").write_bytes(b"print(1)\r\n")
    (folder / "logo.png").write_bytes(b"\x89PNG\0\xff")
    for name in ("SKILL.md.old", ".env", "server.key"):
        (folder / name).write_text("x")
    items = share.collect(["helper"], ["notes"])
    data = share.pack(items)
    assert str(work).encode() not in data and b"folder:" not in items[0].files["agents/helper.md"]
    agent, skill = share.read(data)
    assert set(agent.files) == {"agents/helper.md", "tests/helper.toml"} and agent.model == "big"
    assert set(skill.files) == {f"skills/notes/{n}" for n in ("SKILL.md", "scripts/a.py", "logo.png")}
    assert skill.files["skills/notes/logo.png"] == b"\x89PNG\0\xff" and set(items[1].left_out) == {".env", "server.key"}
    # The folder is a setting of each user, so its owner still has the same agent.
    assert look(agent).state == look(skill).state == "same"

    for name in ("agents/helper.md", "tests/helper.toml", "skills/notes/SKILL.md", "skills/notes/scripts/a.py", "skills/notes/logo.png"):
        (home / name).unlink()
    for item in (agent, skill):
        place = look(item)
        assert place.state == "new"
        share.install(item, place.token, config.load())
    assert agents.discover()[0]["helper"].folder is None and "notes" in skills.discover()[0]
    assert (folder / "logo.png").read_bytes() == b"\x89PNG\0\xff" and (folder / "scripts" / "a.py").read_bytes() == b"print(1)\r\n"
    assert any("programs: scripts/a.py" in n for n in look(skill).notes)


def test_replacing_keeps_the_old_files_and_settings(home, work):  # noqa: F811
    add_agent(home, "helper", f"folder: {work}\nmodel: mine", "Old text.")
    old = (home / "agents" / "helper.md").read_bytes()
    (item,) = share.read(packed({"agents/helper.md": AGENT}))
    place = look(item)
    assert place.state == "different"
    ((path, backup),) = share.install(item, place.token, config.load())
    agent = agents.discover()[0]["helper"]
    assert (agent.body, agent.folder, agent.model) == ("Help.", work, "mine")
    assert backup.name == "helper.md.old" and backup.read_bytes() == old and set(agents.discover()[0]) == {"helper"}
    assert look(item).state == "same"


def test_a_change_after_the_look_stops_it(home):
    add_agent(home, "helper")
    (item,) = share.read(packed({"agents/helper.md": AGENT}))
    token = look(item).token
    add_agent(home, "helper", body="Changed.")
    with pytest.raises(LlmcError, match="changed meanwhile"):
        share.install(item, token, config.load())
    assert "Changed." in (home / "agents" / "helper.md").read_text()


@pytest.mark.parametrize("name", [
    "../evil.md", "agents/../../evil.md", "skills/notes/../../x", "/agents/a.md", "C:/x.md", "agents/a:b.md", "skills/notes/a:stream",
    "agents/sub/a.md", "agents/a.txt", "agents/A.md", "skills/SKILL.md", "skills/notes/con.txt", "skills/notes/.env", "skills/notes/x.",
    "config.toml", "tests/a.md", "skills/notes/a\nb", "skills/notes//x", "agents\\..\\..\\x.md",
])  # fmt: skip
def test_names_that_do_not_belong(home, tmp_path, name):
    before = sorted(tmp_path.rglob("*"))
    with pytest.raises(LlmcError):
        share.read(packed({"skills/notes/SKILL.md": SKILL, name: "x"}))
    assert sorted(tmp_path.rglob("*")) == before


@pytest.mark.parametrize("files", [
    {}, {"agents/a.md": "no header"}, {"agents/a.md": AGENT.replace("tools", "shell")}, {"agents/a.md": AGENT.replace("---\nd", "---\nname: b\nd", 1)},
    {"skills/notes/x.txt": "x"}, {"skills/other/SKILL.md": SKILL}, {"tests/a.toml": "x"}, {"agents/a.md": AGENT, "tests/a.toml": "x = 1"},
    {"skills/notes/SKILL.md": SKILL, "skills/notes/a": "x", "skills/notes/A": "y"},
    {"skills/notes/SKILL.md": SKILL, "skills/notes/a": "x", "skills/notes/a/b": "y"},
])  # fmt: skip
def test_broken_content(home, files):
    with pytest.raises(LlmcError):
        share.read(packed(files))


def test_wrong_files(home, monkeypatch):
    good = {"agents/a.md": AGENT}
    for data in (b"", b"PK", b"x" * 100, packed(good, mark=""), packed(good, mark="[]"), packed(good, mark='{"llmc_share": 2}'), packed(good)[:-30]):
        with pytest.raises(LlmcError):
            share.read(data)
    monkeypatch.setattr(share, "MAX_BYTES", 5000)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:  # small, but not once it is unpacked
        z.writestr("skills/notes/a", "0" * 1_000_000)
    assert len(out.getvalue()) < 5000
    with pytest.raises(LlmcError, match="too large"):
        share.read(out.getvalue())


def test_a_shared_agent_cannot_choose_its_folder(home):
    (item,) = share.read(packed({"agents/a.md": AGENT.replace("tools", "folder: C:\\\nfolder: D:\\\ntools")}))
    assert b"folder" not in item.files["agents/a.md"] and "folder" in look(item).notes[0]


def test_what_looks_private(home):
    folder = add_skill(home, text=SKILL + "password = hunter22\nAsk ann@example.com\nThe password is never shown.\nconnect scott/tiger1@db\n")
    (folder / "x.txt").write_text("C:\\Users\\ann\\x")
    private, _ = share.concerns(share.collect([], ["notes"]), config.load())
    assert [p.split(":")[0] for p in private] == [
        "skills/notes/SKILL.md, line 6", "skills/notes/SKILL.md, line 7", "skills/notes/SKILL.md, line 9", "skills/notes/x.txt, line 1",
    ]  # fmt: skip
    assert not any("hunter22" in p for p in private)


def test_own_entries_in_a_ready_made_skill(home, run):  # noqa: F811
    assert run("add", "database")[0] == 0
    items = share.collect([], ["database"])
    assert share.concerns(items, config.load())[0] == []
    path = home / "skills" / "database" / "SKILL.md"
    text = path.read_text("utf-8")
    at = share.installer._bullets(text, "Our database")
    path.write_text(text[: at[0]] + "- Our tables start with XX_\n" + text[at[1] :], "utf-8")
    assert 'your entries under "Our database"' in share.concerns(share.collect([], ["database"]), config.load())[0][0]


def test_what_else_is_needed(home):
    (home / "config.toml").write_text(
        '[mcp.crm]\ncommand = ["x"]\n[tools.mine]\ndescription = "d"\ncommand = ["x"]\n', "utf-8")
    add_agent(home, "helper", "tools: load_skill, run_agent, mine, crm_find, web_browser_click", "Load the skill notes. Then ask other.")
    add_agent(home, "other")
    add_skill(home)
    items = share.collect(["helper"], [])
    needs = "\n".join(share.concerns(items, config.load())[1])
    assert "names the skill notes" in needs and "names the agent other" in needs and "uses mine" in needs and "uses crm" in needs
    assert "web" not in needs
    (home / "config.toml").unlink()
    notes = "\n".join(share.look(items[0], config.load()).notes)
    assert "llmc add browser" in notes and "needs mine" in notes and "needs crm_find" in notes and "load_skill" not in notes


def test_it(home, tmp_path):
    """What IT provides is neither shared nor replaced."""
    add_agent(tmp_path, "helper")
    assert share.offered()[0] == {}
    with pytest.raises(LlmcError):
        share.collect(["helper"], [])
    (item,) = share.read(packed({"agents/helper.md": AGENT}))
    place = look(item)
    assert place.state == "managed"
    with pytest.raises(LlmcError, match="from IT"):
        share.install(item, place.token, config.load())


def test_invisible_characters(home):
    (item,) = share.read(packed({"agents/a.md": AGENT + "x\u202ey"}))
    assert any("invisible" in n for n in look(item).notes)


def test_commands(home, run, monkeypatch, work):  # noqa: F811
    add_agent(home, "notes")
    add_skill(home)
    assert "skill  notes" in run("share")[1]
    code, out, _ = run("share", "notes", "-o", "n.zip")
    assert code == 0 and "agent notes: 1 file" in out and "skill notes: 1 file" in out
    assert run("share", "notes", "-o", "n.zip")[0] != 0  # exists already
    assert run("share", "nothing")[0] != 0
    add_agent(home, "notes", body="Another one.")
    code, out, err = run("import", "n.zip")  # nobody at the keyboard
    assert "another version" in out and "Nothing was installed" in err and "Another one." in (home / "agents" / "notes.md").read_text()
    answers = iter(["n", "y"])
    monkeypatch.setattr("builtins.input", lambda *_: next(answers))
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True, raising=False)
    code, out, _ = run("import", "n.zip")
    assert code == 0 and "notes.md.old" in out and "Another one." not in (home / "agents" / "notes.md").read_text()
    assert run("import", "missing.zip")[0] != 0


def test_a_possible_secret_needs_a_yes(home, run, work):  # noqa: F811
    add_agent(home, "helper", body="password: hunter22")
    code, out, _ = run("share", "helper", "-o", "n.zip")
    assert code == 1 and "line 5" in out and "hunter22" not in out and not (work / "n.zip").exists()


def test_gui(start, home):  # noqa: F811
    add_agent(home, "helper")
    add_skill(home)
    page = start()

    def act(**body):
        return page.post("/api/share", body)

    found = act(action="list")[1]
    assert [a["name"] for a in found["agents"]] == ["helper"] and [s["name"] for s in found["skills"]] == ["notes"]
    made = act(action="pack", agents=["helper"], skills=["notes"])[1]
    assert made["name"] == "llmc-helper.zip" and [i.name for i in share.read(base64.b64decode(made["data"]))] == ["helper", "notes"]
    assert act(action="check")[0] == 502

    data = base64.b64encode(packed({"agents/a.md": AGENT, "skills/notes/SKILL.md": SKILL.replace("Write notes", "Do")})).decode()
    agent, skill = act(action="read", data=data)[1]["items"]
    assert agent["state"] == "new" and agent["tools"] == [{"name": "read_file", "asks": "no"}, {"name": "write_file", "asks": "yes"}]
    assert skill["state"] == "different" and "Do." in skill["files"][0]["text"]
    assert act(action="install", data=data, chosen={"agent/a": agent["token"]})[0] == 200
    assert "a" in page.server.session.crew and "Write notes." in (home / "skills" / "notes" / "SKILL.md").read_text()
    for chosen in ({}, {"agent/x": "y"}, ["agent/a"], {"agent/a": 1}):
        assert act(action="install", data=data, chosen=chosen)[0] == 502
    for body in ({}, {"action": "read"}, {"action": "read", "data": "?"}, {"action": "x", "data": data}, {"action": "pack", "agents": "helper"}):
        assert act(**body)[0] == 502
    assert json.loads(page.raw("POST", "/api/share", {"action": "list"}, headers={}).read())["error"]
    assert page.raw("POST", "/api/share", {"action": "list"}, headers={}).status == 401
