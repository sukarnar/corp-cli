"""llmc add: installing the example agents, and updating them without losing changes."""

import json
import re
import shutil
import tomllib
from pathlib import Path

import pytest
from test_llmc import isolated, run  # noqa: F401 (fixtures)

from llmc import agents, config, installer, skills, store

EXAMPLES = Path(__file__).parent.parent / "examples"


@pytest.fixture
def shop(tmp_path, monkeypatch):
    """A copy of the examples, to publish new versions in, and an empty home folder."""
    folder = tmp_path / "shop"
    shutil.copytree(EXAMPLES, folder)
    monkeypatch.setattr(installer, "source", lambda: folder)
    monkeypatch.chdir(folder)
    return folder


def change(path, old, new):
    text = path.read_text("utf-8")
    assert text.count(old) == 1
    path.write_text(text.replace(old, new), "utf-8")


def test_every_example_can_be_installed(shop, run, tmp_path):  # noqa: F811
    assert set(installer.AGENTS) == {p.stem for p in (EXAMPLES / "agents").glob("*.md")}
    code, out, err = run("add", *installer.AGENTS)
    assert code == 0, err
    home = tmp_path / ".llmc"
    for name in installer.files(list(installer.AGENTS)):
        assert (home / installer.target(name)).read_text("utf-8") == (EXAMPLES / name).read_text("utf-8")
    assert (home / "browser" / "browser_server.py").exists() and (home / "git" / "git_server.py").exists()
    assert set(agents.discover()[0]) == set(installer.AGENTS) and not agents.discover()[1] + skills.discover()[1]
    # Everything is used by some agent, except the prompts and the second way to wrap a script.
    parts = {p.relative_to(EXAMPLES).as_posix() for p in EXAMPLES.rglob("*") if p.is_file() and "__pycache__" not in p.parts}
    parts = {part for part in parts if not part.startswith("prompts/")}
    assert parts - set(installer.files(list(installer.AGENTS))) == {"tools/compare_emails_argparse_tool.py"}
    # The printed sections are a valid configuration that offers every tool the agents list.
    block = "\n".join(line for line in out.split("CAPITALS:\n")[1].split("Then:")[0].splitlines())
    (home / "config.toml").write_text(block, "utf-8")
    cfg = config.load()
    assert set(cfg.mcp_servers) == {"web", "git", "outlook", "oracle"}
    assert set(cfg.custom_tools) == {"apex_validate", "apex_theme", "plsql_test", "sql_script", "compare_emails"}
    assert {"--drafts", "--book"} <= set(cfg.mcp_servers["outlook"]["command"])
    assert "--send" not in cfg.mcp_servers["outlook"]["command"]  # that is for the user to decide
    for command in [s["command"] for s in (*cfg.mcp_servers.values(), *cfg.custom_tools.values())]:
        assert "sql.exe" in command[0] or Path(command[1]).is_file()
    assert "end of" not in run("add", "git")[1]


def test_agents_get_the_skills_and_tools_they_name():
    for name, parts in installer.AGENTS.items():
        text = (EXAMPLES / "agents" / f"{name}.md").read_text("utf-8")
        for skill in re.findall(r"load_skill with ([a-z-]+)", text):
            assert f"skills/{skill}/SKILL.md" in parts or name == "apex"
        for key in installer._sections(name):
            assert key == "mcp.oracle" or installer.SCRIPTS[key] in parts


def test_list(shop, run):  # noqa: F811
    run("add", "reviewer", "database", "git")
    change(shop / "agents" / "reviewer.md", "You review code.", "You review all code.")
    change(installer.home() / "git" / "git_server.py", "import json\n", "import json  # mine\n")
    change(shop / "mcp" / "git_server.py", "import json\n", "import json  # new\n")
    lines = {line.split()[0]: line.split()[1] for line in run("add")[1].splitlines() if line}
    assert (lines["reviewer"], lines["database"], lines["git"]) == ("UPDATE", "installed", "CHANGED")
    assert lines["fixer"] == "Fixes"


def test_updates_keep_changes(shop, run):  # noqa: F811
    assert "none of the" in run("add", "--update")[1]
    run("add", "database", "documents")
    home = installer.home()
    skill, agent = home / "skills" / "database" / "SKILL.md", home / "agents" / "documents.md"
    change(skill, "- Connection: (none; ask, or show the list)", "- Connection: reporting_ro")
    change(agent, "\ntools:", "\nfolder: C:\\work\ntools:")
    assert "up to date" in run("add", "--update")[1]
    change(shop / "skills" / "database" / "SKILL.md", "## Find tables", "## Find the tables")
    change(shop / "agents" / "documents.md", "Can only read.", "Only reads.")
    code, out, _ = run("add", "--update")
    assert code == 0 and out.count("updated, with your changes") == 2
    assert "Connection: reporting_ro" in skill.read_text("utf-8") and "## Find the tables" in skill.read_text("utf-8")
    assert "folder: C:\\work" in agent.read_text("utf-8") and "Only reads." in agent.read_text("utf-8")
    assert "up to date" in run("add", "--update")[1] and not list(home.rglob("*.old*"))


def test_conflicts_are_left_alone_until_replaced(shop, run):  # noqa: F811
    run("add", "database")
    skill = installer.home() / "skills" / "database" / "SKILL.md"
    change(skill, "- Connection: (none; ask, or show the list)", "- Connection: ro\n- Second: test_ro")
    change(skill, "## Find tables", "## My tables")
    before = skill.read_bytes()
    change(shop / "skills" / "database" / "SKILL.md", "## Find tables", "## Find the tables")
    change(shop / "skills" / "database" / "SKILL.md", "- Good to know:", "- Time zone: (none)\n- Good to know:")
    for _ in range(2):  # asking again does not forget it
        code, out, _ = run("add", "--update")
        assert code == 1 and str(skill) in out and skill.read_bytes() == before
    code, out, _ = run("add", "--update", "--replace")
    text = skill.read_text("utf-8")
    assert code == 0 and "SKILL.md.old" in out and skill.with_name("SKILL.md.old").read_bytes() == before
    assert "- Connection: ro\n- Second: test_ro\n" in text and "- Time zone: (none)\n" in text
    assert "## Find the tables" in text and "My tables" not in text and text.count("- Connection") == 1
    assert "up to date" in run("add", "--update")[1]


def test_files_copied_by_hand(shop, run):  # noqa: F811
    home = installer.home()
    (home / "agents").mkdir(parents=True)
    (home / "browser").mkdir()
    shutil.copytree(EXAMPLES / "skills", home / "skills")
    text = (EXAMPLES / "agents" / "travel.md").read_text("utf-8").replace("\ntools:", "\nmodel: big\ntools:")
    (home / "agents" / "travel.md").write_bytes(text.replace("\n", "\r\n").encode())
    server = home / "browser" / "browser_server.py"
    server.write_text("old = 1\n")
    skill = home / "skills" / "travel" / "SKILL.md"
    change(skill, "- Usual airport: (none)", "- Usual airport: RDU")
    code, out, _ = run("add", "--update")
    assert code == 1 and "browser_server.py" in out and "SKILL.md" not in out and "travel.md" not in out
    assert server.read_text() == "old = 1\n"
    assert run("add", "travel", "--replace")[0] == 0
    assert "import argparse" in server.read_text("utf-8") and (home / "browser" / "browser_server.py.old").exists()
    assert "RDU" in skill.read_text("utf-8")
    change(shop / "agents" / "travel.md", "You search for trips", "You look for trips")
    run("add", "--update")  # now it knows the original
    data = (home / "agents" / "travel.md").read_bytes()
    assert b"You look for trips" in data and b"model: big\r\n" in data and b"\n" not in data.replace(b"\r\n", b"")


def test_backups_are_never_overwritten(shop, run):  # noqa: F811
    run("add", "git")
    server = installer.home() / "git" / "git_server.py"
    for text in ("one", "two"):
        server.write_text(text)
        run("add", "git", "--replace")
    assert [server.with_name(f"git_server.py.old{n}").read_text() for n in ("", "2")] == ["one", "two"]


def test_what_is_left_to_do(shop, run):  # noqa: F811
    out = run("add", "travel", "outlook-sender")[1]
    assert "[mcp.web]" in out and "The traveler" in out and '"--drafts"]' in out and "cannot send yet" in out
    path = config.user_path()
    old = '[mcp.web]\ncommand = ["python", "C:/repo/browser_server.py", "--allow", "x.com"]\n'
    path.write_text(old + '[mcp.outlook]\ncommand = ["python", "x.py"]\n', "utf-8")
    change(installer.home() / "skills" / "travel" / "SKILL.md", "- Usual airport: (none)", "- Usual airport: RDU")
    out = run("add", "travel", "outlook-sender")[1]
    assert "Add this" not in out and 'add "--drafts" at the end' in out and "not the file installed here" in out
    assert "The traveler" not in out
    assert path.read_text("utf-8").startswith(old)  # never changed


def test_mistakes(shop, run):  # noqa: F811
    for args in (("nothing",), ("../x",), ("--replace",)):
        assert run("add", *args)[0] in (1, 2) and not (installer.home() / "agents").exists()
    config.user_path().parent.mkdir(exist_ok=True)
    config.user_path().write_text("nonsense = ")
    code, _, err = run("add", "reviewer")
    assert code in (1, 2) and "files are installed" in err


@pytest.mark.parametrize(
    "mine,new,merged",
    [
        ("a\nX\nc\nd\n", "a\nb\nc\nY\n", "a\nX\nc\nY\n"),
        ("a\nb\nm\nc\nd\n", "a\nB\nc\nd\n", "a\nB\nm\nc\nd\n"),
        ("a\nX\nc\nd\n", "a\nX\nc\nd\ne\n", "a\nX\nc\nd\ne\n"),
        ("a\nX\nc\nd\n", "a\nY\nc\nd\n", None),
        ("a\nb\n1\nc\nd\n", "a\nb\n2\nc\nd\n", None),
        ("a\nd\n", "a\nb\nn\nc\nd\n", None),
        ("", "a\nb\nc\nD\n", None),
    ],
)
def test_merge(mine, new, merged):
    assert installer._merge("a\nb\nc\nd\n", mine, new) == merged


def test_templates_fill_in_awkward_paths():
    for text in installer.SECTIONS.values():
        odd = json.dumps('C:\\Users\\Jos\u00e9 "x"\\new', ensure_ascii=False)
        tomllib.loads(text.format(python=odd, file=odd, more=""))


def test_the_prompt_templates_are_listed_and_usable():
    folder = EXAMPLES / "prompts"
    rows = re.findall(r"^\| \[(.+?)\]\((.+?)\.md\) \| (.+?) \|", (folder / "README.md").read_text("utf-8"), re.M)
    assert all(name == link and store.PROMPT_NAME.fullmatch(name) for name, link, _ in rows)
    assert {name for name, _, _ in rows} == {p.stem for p in folder.glob("*.md")} - {"README"}
    named = {agent for _, _, where in rows for agent in re.findall(r"`([a-z-]+)`", where)}
    assert named <= {p.stem for p in (EXAMPLES / "agents").glob("*.md")}


def test_update_prompts(shop, run):  # noqa: F811
    mine = installer.home() / "prompts"
    count = len(list((shop / "prompts").glob("*.md"))) - 1
    store.save_prompt("db-question", "My own text")
    code, out, _ = run("prompts", "update", "db-*", "git-commit")
    assert code == 1 and "your own text under these names: db-question" in out and "added: git-commit" in out
    assert store.prompt("db-question") == "My own text" and "chat-explain" not in store.prompts()
    code, out, _ = run("prompts", "update", "db-question", "--replace")
    assert code == 0 and "the old one is db-question.md.old" in out
    assert (mine / "db-question.md.old").read_text("utf-8") == "My own text\n"
    assert run("prompts", "update")[0] == 0 and len(store.prompts()) == count
    assert run("prompts", "update")[1] == "Everything is up to date\n"
    # New versions: one unchanged, one with the user's changes, one deleted.
    for name in ("git-commit", "chat-explain", "chat-compare"):
        with (shop / "prompts" / f"{name}.md").open("a", encoding="utf-8") as f:
            f.write("New line.\n")
    (mine / "chat-explain.md").write_text("Hello. " + (mine / "chat-explain.md").read_text("utf-8"), "utf-8")
    run("prompts", "delete", "chat-compare")
    code, out, _ = run("prompts", "update")
    assert code == 0 and "updated: git-commit" in out and "updated, with your changes: chat-explain" in out
    text = store.prompt("chat-explain")
    assert text.startswith("Hello. ") and text.endswith("New line.")
    assert "you deleted them: chat-compare" in out and "chat-compare" not in store.prompts()
    assert "added: chat-compare" in run("prompts", "update", "chat-compare")[1]
    assert run("prompts", "update", "../x")[0] == 1 and run("prompts", "update", "README")[0] == 1
