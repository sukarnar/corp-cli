"""The Skills page: seeing, writing and changing skills."""

import pytest
from test_llmc import isolated, run  # noqa: F401
from test_schedule import page, ready, tasks, write_agent  # noqa: F401
from test_tools import llm, work  # noqa: F401

from llmc import config, installer, skills
from llmc.skill_editor import rewrite

FORM = {"action": "save", "name": "notes", "description": "Write notes. Use for notes.", "body": "Be brief.\n\n- One line each."}


def post(page, **body):  # noqa: F811
    return page.post("/api/skill", body)


def shown(page):  # noqa: F811
    return post(page, action="show")[1]["skills"]


def one(page, name="notes"):  # noqa: F811
    return next(s for s in shown(page) if s["name"] == name)


def edit(page, s, **change):  # noqa: F811
    return post(page, **{"action": "save", "path": s["path"], "stamp": s["stamp"], "name": s["name"], "description": s["about"], "body": s["body"]} | change)


def write(root, name, text):
    (root / "skills" / name).mkdir(parents=True)
    (root / "skills" / name / "SKILL.md").write_text(text, "utf-8")
    return root / "skills" / name


def test_write_change_remove(page, ready):  # noqa: F811
    assert page.post("/api/skill", FORM)[0] == 200
    path = ready / "skills" / "notes" / "SKILL.md"
    assert path.read_text() == "---\nname: notes\ndescription: Write notes. Use for notes.\n---\nBe brief.\n\n- One line each.\n"
    assert [s["name"] for s in page.get("/api/state")["skills"]] == ["notes"]  # without a restart
    s = one(page)
    assert s["used"] and s["editable"] and not s["problem"] and not s["files"]
    assert edit(page, s, description='"New: text"', name="ignored")[0] == 200
    assert skills.discover()[0]["notes"].description == '"New: text"'
    status, reply = edit(page, s)
    assert status == 502 and "changed meanwhile" in reply["error"]
    s = one(page)
    assert post(page, action="remove", path=s["path"], stamp=s["stamp"])[0] == 200
    assert shown(page) == [] and (path.parent / "SKILL.md.old").exists() and page.get("/api/state")["skills"] == []
    assert page.post("/api/skill", FORM)[0] == 200


@pytest.mark.parametrize(("change", "says"), [
    ({"name": ""}, "name"), ({"name": "../x"}, "usable"), ({"name": "A b"}, "usable"), ({"description": " "}, "Describe"),
    ({"body": "\n"}, "instructions"), ({"path": "C:\\Windows\\win.ini"}, "no longer exists"),
    ({"path": "C:\\Windows\\win.ini", "copy": True}, "no longer exists"), ({"action": "x"}, "unknown"),
])  # fmt: skip
def test_mistakes(page, ready, change, says):  # noqa: F811
    status, reply = page.post("/api/skill", FORM | change)
    assert status == 502 and says in reply["error"] and not (ready / "skills").exists()


def test_a_name_is_used_once(page, ready, work):  # noqa: F811
    write(work / ".llmc", "folder", "---\nname: notes\ndescription: d\n---\nx")
    assert "already" in page.post("/api/skill", FORM)[1]["error"]


def test_text_cannot_add_settings(page):  # noqa: F811
    assert page.post("/api/skill", FORM | {"description": "a\nname: other\n---\nb"})[0] == 200
    assert skills.discover()[0]["notes"].description == "a name: other --- b"


def test_copy_takes_the_other_files(page, ready, tmp_path):  # noqa: F811
    root = config.managed_path().parent
    folder = write(root, "house", "---\nname: house\nlicense: x\ndescription: d\n---\nSee scripts/a.py")
    (folder / "scripts").mkdir()
    (folder / "scripts" / "a.py").write_text("1")
    (folder / "SKILL.md.old").write_text("old")
    s = one(page, "house")
    assert s["files"] == ["scripts/a.py"] and not s["editable"] and s["source"] == "managed"
    assert "cannot be changed" in edit(page, s)[1]["error"]
    assert "cannot be changed" in post(page, action="remove", path=s["path"], stamp=s["stamp"])[1]["error"]
    assert edit(page, s, name="mine", copy=True, body="Changed")[0] == 200
    made = ready / "skills" / "mine"
    assert sorted(p.name for p in made.rglob("*") if p.is_file()) == ["SKILL.md", "a.py"]
    assert skills.discover()[0]["mine"].body == "Changed" and (folder / "SKILL.md").read_text().endswith("a.py")


def test_says_why_one_is_not_used_and_who_needs_it(page, ready, work):  # noqa: F811
    write(work / ".llmc", "notes", "---\ndescription: d\n---\nx")
    page.post("/api/skill", FORM | {"name": "tmp"})
    write(ready, "notes", "---\ndescription: mine\n---\n" + "x" * 30_000)
    write(ready, "broken", "no header")
    write_agent(ready, "load_skill")
    path = ready / "agents" / "helper.md"
    path.write_text(path.read_text() + "Load the skill notes, not my-tmp.\n")
    found = shown(page)
    broken, mine, project, tmp = found
    assert "header" in broken["problem"] and not broken["editable"]
    assert mine["used"] and mine["agents"] == ["helper"] and mine["size"] > 20_000
    assert project["replaced_by"] == "user" and not project["used"] and project["editable"]
    assert tmp["agents"] == []


def test_ready_made_ones_can_still_be_updated(page, ready):  # noqa: F811
    installer.install(["database"])
    s = one(page, "database")
    assert s["ready_made"] == "database" and "database" in s["agents"]
    before = (ready / "skills" / "database" / "SKILL.md").read_bytes()
    assert edit(page, s)[0] == 200  # nothing changed
    assert (ready / "skills" / "database" / "SKILL.md").read_bytes() == before


def test_rewrite_keeps_the_rest():
    old = "---\nname: a\n# note\ndescription: >\n  long\n  text\nallowed-tools: x\n---\n\nBody  \n\n"
    assert rewrite(old, "a", "long text", "Body") == old
    assert rewrite(old, "a", "new", "Body") == old.replace("description: >\n  long\n  text", "description: new")
    assert rewrite(old, "a", "long text", "B") == old[: old.index("\n\nBody")] + "\nB\n"
