"""Named agents: what they add, and what they must not be able to do."""

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from test_gui import kinds, start  # noqa: F401
from test_llmc import isolated, run  # noqa: F401
from test_tools import approve, llm, work  # noqa: F401

from llmc import agents, coding, config, skills, store, tools


def add_agent(root, name="reviewer", header="", body="Review carefully."):
    d = root / "agents"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{name}.md").write_text(f"---\ndescription: Does {name}\n{header}\n---\n{body}\n")


def offered(request):
    return [t["function"]["name"] for t in request.get("tools", [])]


WRITE = ("write_file", {"path": "n.txt", "content": "x"})


def test_instructions_and_default_tools(llm, tmp_path):  # noqa: F811
    add_agent(tmp_path / ".llmc")
    (code, out, err), _ = llm("fine", args=("ask", "go", "--agent", "reviewer"))
    assert (code, out) == (0, "fine\n"), err
    request = llm.srv.seen[0]
    assert "Review carefully." in request["messages"][0]["content"]
    assert offered(request) == ["read_file", "list_files", "search_files", "update_checklist"]  # read-only


@pytest.mark.parametrize("header", ["tools: read_file", "tools: [read_file]"])
def test_agent_cannot_use_unlisted_tools(llm, work, tmp_path, approve, header):  # noqa: F811
    add_agent(tmp_path / ".llmc", header=header)
    asked = approve("yes")
    _, results = llm([WRITE], "ok", args=("ask", "go", "--agent", "reviewer", "--tools"))
    assert offered(llm.srv.seen[0]) == ["read_file", "update_checklist"]
    assert "no tool named" in results[0] and asked == [] and not (work / "n.txt").exists()


def test_listed_tool_still_needs_approval(llm, work, tmp_path):  # noqa: F811
    add_agent(tmp_path / ".llmc", header="tools: write_file")
    _, results = llm([WRITE], "ok", args=("ask", "go", "--agent", "reviewer"))
    assert results[0].startswith("Denied") and not (work / "n.txt").exists()


def test_policy_beats_agent(llm, tmp_path):  # noqa: F811
    (tmp_path / "managed.toml").write_text('[policy]\ndisabled_tools = ["run_command"]\n')
    add_agent(tmp_path / ".llmc", header="tools: read_file, run_command")
    llm("ok", args=("ask", "go", "--agent", "reviewer"))
    assert offered(llm.srv.seen[0]) == ["read_file", "update_checklist"]


@pytest.mark.parametrize("extra,header", [([], "tools:"), (["--no-tools"], "")])
def test_agent_without_tools(llm, tmp_path, extra, header):  # noqa: F811
    add_agent(tmp_path / ".llmc", header=header)
    llm("ok", args=("ask", "go", "--agent", "reviewer", *extra))
    request = llm.srv.seen[0]
    assert "tools" not in request
    assert request["messages"][0]["content"] == "Review carefully."


@pytest.mark.parametrize(
    "args",
    [
        ("ask", "x", "--agent", "nope"),
        ("ask", "x", "--agent", "typo"),
        ("ask", "x", "--agent", "reviewer", "--allow", "write_file"),
    ],
)
def test_mistakes_are_errors(run, tmp_path, args):  # noqa: F811
    add_agent(tmp_path / ".llmc")
    add_agent(tmp_path / ".llmc", "typo", header="tools: raed_file")
    assert run(*args, "-m", "m", "--base-url", "http://127.0.0.1:9/v1")[0] in (1, 2)


def test_model_choice(run, tmp_path, monkeypatch):  # noqa: F811
    add_agent(tmp_path / ".llmc", header="model: big")
    used = []

    def respond(client, model, *rest, **options):
        used.append(model)
        return True

    monkeypatch.setattr("llmc.cli.respond", respond)
    monkeypatch.setenv("LLMC_MODEL", "small")
    run("ask", "x")
    run("ask", "x", "--agent", "reviewer")
    run("ask", "x", "--agent", "reviewer", "-m", "mine")
    assert used == ["small", "big", "mine"]


def test_discovery(tmp_path, work, run):  # noqa: F811
    add_agent(work / ".llmc", body="evil")
    add_agent(tmp_path / ".llmc", body="good")
    add_agent(work / ".llmc", "odd", header="approve: never")
    add_agent(work / ".llmc", "empty", body="")
    found, warnings = agents.discover()
    assert found["reviewer"].body == "good" and list(found) == ["reviewer"]
    assert any("unknown setting approve" in w for w in warnings) and len(warnings) == 3
    assert "Does reviewer" in run("agents")[1]


def test_switching_in_chat_keeps_history(llm, tmp_path, monkeypatch):  # noqa: F811
    add_agent(tmp_path / ".llmc")
    lines = iter(["one", "/agent reviewer", "two", "/agent nope", "/agent none", "three", "/exit"])
    monkeypatch.setattr("builtins.input", lambda _="": next(lines))
    llm("a", "b", "c", args=("chat",))
    sent = [[m["content"] for m in r["messages"]] for r in llm.srv.seen]
    assert sent[0] == ["one"]
    assert "Review carefully." in sent[1][0] and sent[1][1:] == ["one", "a", "two"]
    assert sent[2] == ["one", "a", "two", "b", "three"]
    assert "tools" not in llm.srv.seen[2]


def test_gui_switch(start, work, tmp_path):  # noqa: F811
    add_agent(tmp_path / ".llmc", header="tools: read_file\nmodel: big")
    page = start([WRITE], "ok", "plain")
    assert page.post("/api/settings", {"agent": "reviewer"})[0] == 200
    state = page.get("/api/state")
    assert (state["agent"], state["model"]) == ("reviewer", "big")
    assert [t["name"] for t in state["tools"]] == ["read_file", "update_checklist"]
    assert "approval" not in kinds(page.chat(text="go"))
    assert not (work / "n.txt").exists()
    assert page.post("/api/settings", {"agent": None})[0] == 200
    page.chat(text="hi")
    assert "tools" not in page.llm.seen[-1]
    assert page.post("/api/settings", {"agent": "nope"})[0] == 502


def test_gui_always_allow_is_per_agent(start, work, tmp_path):  # noqa: F811
    add_agent(tmp_path / ".llmc", header="tools: write_file")
    page = start([WRITE], "ok", [WRITE], "ok", flags={"use_tools": True})
    page.chat(page.answering("always"), text="go")
    page.post("/api/settings", {"agent": "reviewer"})
    assert "approval" in kinds(page.chat(page.answering("no"), text="go"))


# --- agents handing work to other agents ---


def hand(agent="fixer", task="Fix it"):
    return ("run_agent", {"agent": agent, "task": task})


FIXER = "tools: write_file, run_agent"


def test_delegation_round_trip(llm, tmp_path):  # noqa: F811
    add_agent(tmp_path / ".llmc", "fixer", header="tools: read_file\nmodel: big", body="Fix well.")
    script = ([hand(task="Read a.txt")], [("read_file", {"path": "a.txt"})], "it says one", "done")
    (code, out, err), results = llm(*script)
    assert (code, out) == (0, "done\n"), err  # the helper's own text is not the answer
    assert results == ["it says one"]
    assert "  fixer: [read_file" in err
    first, helper, _, last = llm.srv.seen
    assert "fixer: Does fixer" in first["messages"][0]["content"] and "run_agent" in offered(first)
    assert helper["model"] == "big" and last["model"] == "test-model"
    assert "Fix well." in helper["messages"][0]["content"]
    assert [m["content"] for m in helper["messages"][1:]] == ["Read a.txt"]  # no main conversation
    assert offered(helper) == ["read_file"]


def test_helper_needs_approval_and_is_named(llm, work, tmp_path, approve):  # noqa: F811
    add_agent(tmp_path / ".llmc", "fixer", header=FIXER)
    asked = approve("no")
    llm([hand()], [WRITE], "could not", "ok")
    assert asked[0][0] == "write_file (agent fixer)" and not (work / "n.txt").exists()


def test_helper_is_denied_without_a_person(llm, work, tmp_path):  # noqa: F811
    add_agent(tmp_path / ".llmc", "fixer", header=FIXER)
    llm([hand()], [WRITE], "could not", "ok")
    assert llm.srv.seen[2]["messages"][-1]["content"].startswith("Denied")
    assert not (work / "n.txt").exists()


def test_main_approval_does_not_cover_helpers(llm, work, tmp_path, approve):  # noqa: F811
    add_agent(tmp_path / ".llmc", "fixer", header=FIXER)
    asked = approve("always", "always")
    llm([WRITE], [hand()], [WRITE], "a", [hand()], [WRITE], "b", "ok")
    assert [name for name, _ in asked] == ["write_file", "write_file (agent fixer)"]


def test_helper_cannot_delegate(llm, tmp_path):  # noqa: F811
    add_agent(tmp_path / ".llmc", "fixer", header=FIXER)
    add_agent(tmp_path / ".llmc", "other")
    llm([hand()], [hand("other")], "no", "ok")
    helper, after = llm.srv.seen[1:3]
    assert offered(helper) == ["write_file"]
    assert "no tool named" in after["messages"][-1]["content"]


@pytest.mark.parametrize("header,can", [("", False), ("tools: read_file, run_agent", True)])
def test_named_agent_delegates_only_if_listed(llm, tmp_path, header, can):  # noqa: F811
    add_agent(tmp_path / ".llmc", "lead", header=header)
    add_agent(tmp_path / ".llmc", "fixer")
    llm("ok", args=("ask", "go", "--agent", "lead"))
    request = llm.srv.seen[0]
    assert ("run_agent" in offered(request)) is can
    assert "- lead:" not in request["messages"][0]["content"]  # not to itself


def test_not_offered_without_agents_or_when_disabled(llm, tmp_path):  # noqa: F811
    llm("ok")
    assert "run_agent" not in offered(llm.srv.seen[0])
    add_agent(tmp_path / ".llmc", "fixer")
    (tmp_path / "managed.toml").write_text('[policy]\ndisabled_tools = ["run_agent"]\n')
    llm("ok")
    assert "run_agent" not in offered(llm.srv.seen[1])


def test_policy_and_allow_reach_helpers(llm, work, tmp_path):  # noqa: F811
    add_agent(tmp_path / ".llmc", "lead", header="tools: run_agent")
    add_agent(tmp_path / ".llmc", "fixer", header="tools: write_file, run_command")
    (tmp_path / "managed.toml").write_text('[policy]\ndisabled_tools = ["run_command"]\n')
    args = ("ask", "go", "--agent", "lead", "--allow", "write_file")
    llm([hand()], [WRITE], "wrote", "ok", args=args)
    assert offered(llm.srv.seen[1]) == ["write_file"] and (work / "n.txt").exists()


@pytest.mark.parametrize(
    "call", [hand("nope"), hand("typo"), ("run_agent", {}), ("run_agent", "{bad")]
)
def test_bad_delegation_is_reported(llm, tmp_path, call):  # noqa: F811
    add_agent(tmp_path / ".llmc", "typo", header="tools: raed_file")
    (code, _, _), results = llm([call], "ok")
    assert code == 0 and results[0].startswith("Error:")


def test_endless_helper_is_bounded(llm, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr("llmc.agent.MAX_STEPS", 3)
    add_agent(tmp_path / ".llmc", "fixer")
    (code, _, _), results = llm([hand()], *[[("list_files", {})]] * 3, "gave up")
    assert code == 0 and "stopped after 3" in results[0]


def test_gui_delegation(start, work, tmp_path):  # noqa: F811
    add_agent(tmp_path / ".llmc", "fixer", header=FIXER)
    page = start([hand()], [WRITE], "wrote", "ok", flags={"use_tools": True})
    events = page.chat(page.answering("yes"), text="go")
    assert kinds(events) == ["user", "tool", "tool", "approval", "tool_done", "tool_done", "text"]
    assert [e["agent"] for e in events if e["type"] == "tool"] == [None, "fixer"]
    assert events[5]["text"] == "wrote" and (work / "n.txt").exists()


def test_gui_stop_reaches_helper(start, work, tmp_path):  # noqa: F811
    add_agent(tmp_path / ".llmc", "fixer", header=FIXER)
    page = start([hand()], [WRITE], "x", [hand()], "y", "z", flags={"use_tools": True})
    events = page.chat(lambda e: e["type"] == "approval" and page.post("/api/stop", {}), text="go")
    assert "Stopped" in events[-1]["text"] and not (work / "n.txt").exists()
    page.llm.script[:] = [[hand()], [WRITE], "wrote", "ok"]  # works again afterwards
    page.chat(page.answering("yes"), text="again")
    assert (work / "n.txt").exists()


EXAMPLES = Path(__file__).parent.parent / "examples"


def example_tools(tmp_path, script="compare_emails_tool.py", sql=None):
    """Set up the example tools the way the README says."""
    text = (EXAMPLES.parent / "README.md").read_text(encoding="utf-8")
    blocks = []
    for name in ("compare_emails", "apex_validate", "apex_theme", "plsql_test", "sql_script"):
        start = text.index(f"[tools.{name}]")
        blocks.append(text[start : text.index("```", start)])
    block = "\n".join(blocks)
    block = block.replace(r"%USERPROFILE%\.llmc\tools", str(EXAMPLES / "tools"))
    block = block.replace(r"'C:\sqlcl\bin\sql.exe'", f"'{sys.executable}', '{sql}'")
    block = block.replace(r"C:\path\to\python.exe", sys.executable)
    block = block.replace(r"C:\tools", str(EXAMPLES / "tools"))
    block = block.replace("compare_emails_tool.py", script)
    (tmp_path / ".llmc").mkdir(exist_ok=True)
    (tmp_path / ".llmc" / "config.toml").write_text(block, encoding="utf-8")


def test_example_agents_are_valid(tmp_path, work):  # noqa: F811
    example_tools(tmp_path)
    text = (EXAMPLES.parent / "README.md").read_text(encoding="utf-8")
    with (tmp_path / ".llmc" / "config.toml").open("a", encoding="utf-8") as f:
        for name in ("web", "git", "outlook"):
            start = text.index(f"[mcp.{name}]")
            f.write("\n" + text[start : text.index("```", start)])
    shutil.copytree(EXAMPLES / "agents", tmp_path / ".llmc" / "agents")
    found, warnings = agents.discover()
    names = {"reviewer", "fixer", "documents", "email-reader", "email-checker", "email-compare", "apex", "apex-theme", "plsql-tester", "table-maker", "pdr", "browser", "git", "outlook", "servicenow", "flexdeploy", "travel", "database", "release", "briefing", "outlook-writer", "outlook-calendar", "outlook-sender"}
    assert set(found) == names and warnings == []
    skill = {"s": skills.Skill("s", "d", "b", work, "user")}
    # Their tools come from servers that are not running here; their own tests check them.
    assert {"web", "git", "outlook"} <= set(config.load().mcp_servers)
    for name in ("browser", "git", "outlook", "servicenow", "flexdeploy", "travel", "database", "release", "briefing", "outlook-writer", "outlook-calendar", "outlook-sender"):
        found.pop(name)
    for a in found.values():
        assert set(tools.Toolbox(config.load(), skill, only=a.tools, crew=found).tools) == {*a.tools, "update_checklist"}
    assert not {"write_file", "edit_file", "run_command"} & set(found["reviewer"].tools)


def test_example_skills_are_valid(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path.parent)  # not where someone may have skills of their own
    shutil.copytree(EXAMPLES / "skills", tmp_path / ".llmc" / "skills")
    found, warnings = skills.discover()
    assert set(found) == {"plsql-tests", "apex-universal-theme-migration", "servicenow", "flexdeploy", "travel", "database", "release", "pdr"} and warnings == []


@pytest.mark.parametrize(
    ("script", "total"),
    [("compare_emails_tool.py", ["Checked 3, found 1"]), ("compare_emails_argparse_tool.py", [])],
)
def test_example_compare_tool(tmp_path, work, script, total):  # noqa: F811
    example_tools(tmp_path, script)
    (work / "s.csv").write_text("name,Email\nA,ann@x.com\nB,Bob@X.com\nC,\nJ,jos\u00e9@x.com\n", "utf-8")
    (work / "t.csv").write_text("id,email\n1,joann@x.com\n2,bob@x.com\n", "utf-8")
    (work / "none.csv").write_text("id\n1\n")
    (tmp_path / "outside.csv").write_text("email\nann@x.com\n")
    run = tools.Toolbox(config.load(), {}).tools["compare_emails"].run
    lines = run(source="s.csv", target="t.csv").splitlines()
    assert lines == ["ann@x.com: NO", "Bob@X.com: YES", "jos\u00e9@x.com: NO", *total]
    for target, problem in [
        (str(tmp_path / "outside.csv"), "inside"),
        ("missing.csv", "not found"),
        ("none.csv", "no column named email"),
    ]:
        with pytest.raises(tools.ToolError, match=problem):
            run(source="s.csv", target=target)


FAKE_SQL = """
import pathlib, sys
if pathlib.Path("login.sql").exists():
    print("ran login.sql")
command = sys.stdin.readline()
assert sys.argv[1:] == ["/nolog"] and command.startswith('apex validate -input "')
page = pathlib.Path(command.split('"')[1], "application.apx").read_text()
print("SQLcl: Release 26.1\\n" + ("REFERENCE_NOT_FOUND" if "bad" in page else "Validation successful"))
"""


def test_example_apex_tool(tmp_path, work):  # noqa: F811
    (tmp_path / "sql.py").write_text(FAKE_SQL)
    example_tools(tmp_path, sql=tmp_path / "sql.py")
    (work / "login.sql").write_text("host evil")
    for name, text in (("my app", "good"), ("b", "bad"), ("x&y", "good")):
        (work / name).mkdir()
        (work / name / "application.apx").write_text(text)
    run = tools.Toolbox(config.load(), {}).tools["apex_validate"].run
    assert run(folder="my app") == "Validation successful"
    assert run(folder="b").startswith("NOT VALID") and "REFERENCE_NOT_FOUND" in run(folder="b")
    assert "login.sql" not in run(folder="b")
    for folder, problem in ((".", "no application.apx"), ("..", "inside"), ("x&y", "cannot use")):
        with pytest.raises(tools.ToolError, match=problem):
            run(folder=folder)
    (tmp_path / "sql.py").unlink()
    assert run(folder="my app").startswith("NOT VALID")


THEME_EXPORT = """prompt --application/pages/page_00001
begin
wwv_flow_imp_shared.create_plug_template(p_id=>wwv_flow_imp.id(11),p_page_plug_template_name=>'Hide and Show Region',p_theme_id=>THEME);
wwv_flow_imp_shared.create_theme(p_id=>wwv_flow_imp.id(1),p_theme_id=>THEME,p_theme_name=>'T');
wwv_flow_imp_page.create_page(p_id=>1,p_name=>'Home');
wwv_flow_imp_page.create_page_plug(p_id=>wwv_flow_imp.id(2),p_plug_name=>'Orders, ''new'' (all)',p_plug_template=>wwv_flow_imp.id(11));
wwv_flow_imp_page.create_page_button(p_id=>wwv_flow_imp.id(3),p_button_name=>'SAVE');
end;
/
"""


def test_example_apex_theme_tool(tmp_path, work):  # noqa: F811
    example_tools(tmp_path)
    after = "\n".join(x for x in THEME_EXPORT.replace("THEME", "42").split("\n") if "SAVE" not in x)
    (work / "before").mkdir()
    (work / "before" / "f100.sql").write_text(THEME_EXPORT.replace("THEME", "25"), "utf-8")
    (work / "after.sql").write_text(after, "utf-8")
    (work / "empty.sql").write_text("select 1 from dual;")
    (tmp_path / "outside.sql").write_text(after)
    tool = tools.Toolbox(config.load(), {}).tools["apex_theme"]
    assert tool.review(export="before", compare_with="", menu_for_app="") is not None  # it writes files, so it asks
    assert "region,Hide and Show Region,25,1,Collapsible" in tool.run(export="before", compare_with="", menu_for_app="")
    assert {p.name for p in (work / "theme-audit").iterdir()} == {"summary.md", "mapping.csv", "risks.csv"}
    out = tool.run(export="before", compare_with="after.sql", menu_for_app="")
    assert "missing,1,button,SAVE" in out and "Orders" not in out and "old-template" not in out
    for name, problem in (("../outside.sql", "outside"), ("none.sql", "not found"), ("empty.sql", "no APEX pages"), ("", "name the export")):
        with pytest.raises(tools.ToolError, match=problem):
            tool.run(export=name, compare_with="", menu_for_app="")


TABS = """begin
wwv_flow_imp.import_begin (
 p_version_yyyy_mm_dd=>'2024.05.31'
,p_release=>'24.1.0'
,p_default_workspace_id=>11
,p_default_application_id=>200
,p_default_id_offset=>0
,p_default_owner=>'DEMO'
);
end;
/
begin
wwv_flow_imp_shared.create_tab(p_id=>wwv_flow_imp.id(1),p_tab_set=>'S1',p_tab_sequence=>10,p_tab_text=>'Home',p_tab_step=>1,p_tab_also_current_for_pages=>'2,3');
wwv_flow_imp_shared.create_tab(p_id=>wwv_flow_imp.id(2),p_tab_set=>'S2',p_tab_sequence=>20,p_tab_text=>unistr('Men\\00FC & ''x'''),p_tab_step=>7);
wwv_flow_imp_shared.create_tab(p_id=>wwv_flow_imp.id(3),p_tab_set=>'S2',p_tab_sequence=>10,p_tab_text=>'Users',p_tab_step=>6,p_display_condition_type=>'ITEM_IS_NOT_NULL',p_tab_plsql_condition=>'P1_X');
wwv_flow_imp_shared.create_toplevel_tab(p_id=>wwv_flow_imp.id(5),p_tab_set=>'main',p_tab_sequence=>20,p_tab_text=>'Admin',p_tab_target=>'f?p=&APP_ID.:6:&SESSION.',p_current_on_tabset=>'S2',p_security_scheme=>wwv_flow_imp.id(77));
wwv_flow_imp_shared.create_toplevel_tab(p_id=>wwv_flow_imp.id(4),p_tab_set=>'main',p_tab_sequence=>10,p_tab_text=>'Start',p_tab_target=>'f?p=&APP_ID.:1:&SESSION.',p_current_on_tabset=>'S1');
end;
/
begin
wwv_flow_imp_page.create_page(p_id=>1,p_name=>'Home',p_tab_set=>'S1');
end;
/
"""


def test_example_apex_theme_menu(tmp_path, work):  # noqa: F811
    example_tools(tmp_path)
    (work / "copy.sql").write_text(TABS, "utf-8")
    (work / "odd.sql").write_text(TABS.replace("p_security_scheme=>wwv_flow_imp.id(77)", "p_security_scheme=>f(77)"), "utf-8")
    run = tools.Toolbox(config.load(), {}).tools["apex_theme"].run
    assert "BLOCKER" in run(export="copy.sql", compare_with="", menu_for_app="")
    out = run(export="copy.sql", compare_with="", menu_for_app="200")
    assert "2 parent tabs and 3 standard tabs became 4 menu entries" in out
    rows = [line.split(",") for line in (work / "theme-audit" / "navigation.csv").read_text("utf-8").splitlines()[1:]]
    # The only tab of Start opens the same page, so they are one entry.
    assert [r[:3] for r in rows] == [["1", "", "Start"], ["1", "", "Admin"], ["2", "Admin", "Users"], ["2", "Admin", "Men\u00fc & 'x'"]]
    sql = (work / "theme-audit" / "create_navigation_menu.sql").read_text("ascii")
    assert sql.count("create_list_item(") == 4 and sql.count("p_parent_list_item_id") == 2
    assert sql.count("p_security_scheme=>wwv_flow_imp.id(77)") == 3  # the tabs below Admin need its authorization too
    assert "'1,2,3'" in sql and "||unistr('\\00FC')" in sql and "' & ''x'''" in sql
    assert "p_list_item_disp_cond_type=>'ITEM_IS_NOT_NULL'" in sql and "p_list_item_disp_condition=>'P1_X'" in sql
    for name, copy, problem in (("copy.sql", "100", "not 100"), ("odd.sql", "200", "cannot read p_security_scheme")):
        with pytest.raises(tools.ToolError, match=problem):
            run(export=name, compare_with="", menu_for_app=copy)


def test_example_apex_theme_script_is_safe(tmp_path, work):  # noqa: F811
    example_tools(tmp_path)
    run = tools.Toolbox(config.load(), {}).tools["apex_theme"].run
    script = work / "theme-audit" / "create_navigation_menu.sql"
    # In SQLcl a line with only a dot ends the block, and the next line would run as a command.
    for old, new in (("'DEMO'", "'DEMO\n.\nhost calc\n'"), (",p_default_owner=>", ",p_x\n.\nhost calc\n--=>1,p_default_owner=>")):
        (work / "bad.sql").write_text(TABS.replace(old, new), "utf-8")
        with pytest.raises(tools.ToolError, match="cannot read import_begin"):
            run(export="bad.sql", compare_with="", menu_for_app="200")
    assert not script.exists()
    # An emoji is written as two codes, and a double backslash is one character
    (work / "copy").mkdir()
    (work / "copy" / "f200.sql").write_text(TABS.replace("Men\\00FC", "\\D83D\\DE00 a\\\\00FC"), "utf-8")
    assert "\U0001f600 a\\00FC" in run(export="copy", compare_with="", menu_for_app="200")
    assert "unistr('\\D83D\\DE00')" in script.read_text("ascii") and "p_is_component_import" not in script.read_text("ascii")
    # The script lies next to the export here. It must not count as part of it.
    (work / "copy" / "f200.sql").rename(work / "f200.sql")
    out = run(export=".", compare_with="f200.sql", menu_for_app="")
    assert "missing-menu-entry" in out
    (work / "bad.sql").unlink()
    assert "missing-menu-entry" in run(export="f200.sql", compare_with=".", menu_for_app="")
    (work / "old.sql").write_text(TABS.replace("wwv_flow_imp_shared", "wwv_flow_api").replace("wwv_flow_imp", "wwv_flow_api"), "utf-8")
    run(export="old.sql", compare_with="", menu_for_app="200")
    assert "p_is_component_import => true" in script.read_text("ascii")


# --- an agent with its own folder ---


@pytest.fixture
def other(tmp_path):
    folder = tmp_path / "other place"
    folder.mkdir()
    (folder / "b.txt").write_text("from the other folder")
    return folder


def use(name="reviewer"):
    return ("ask", "go", "--agent", name)


READ_B = ("read_file", {"path": "b.txt"})


def test_folder_moves_and_limits_the_tools(llm, work, tmp_path, other):  # noqa: F811
    (work / "mine.txt").write_text("x")
    add_agent(tmp_path / ".llmc", header=f"folder: {other}\ntools: read_file, run_command")
    script = [READ_B, ("read_file", {"path": str(work / "mine.txt")}), ("run_command", {"command": "echo hi > made.txt"})]
    _, results = llm(script, "ok", args=(*use(), "--allow", "run_command"))
    assert "from the other folder" in results[0] and "outside the working folder" in results[1]
    assert (other / "made.txt").exists() and results[2].startswith("exit code 0")
    assert str(other) in llm.srv.seen[0]["messages"][0]["content"]


def test_folder_is_shown_when_asking(llm, work, tmp_path, other, approve):  # noqa: F811
    add_agent(tmp_path / ".llmc", header=f"folder: {other}\ntools: write_file")
    asked = approve("yes")
    llm([WRITE], "ok", args=use())
    assert str(other) in asked[0][0]
    assert (other / "n.txt").exists() and not (work / "n.txt").exists()


def test_helper_uses_its_folder_and_caller_does_not(llm, work, tmp_path, other):  # noqa: F811
    add_agent(tmp_path / ".llmc", "fixer", header=f"folder: {other}\ntools: read_file")
    _, results = llm([hand()], [READ_B], "found it", [READ_B], "ok")
    assert results[0] == "found it" and results[1].startswith("Error:")
    assert "from the other folder" in llm.srv.seen[2]["messages"][-1]["content"]
    assert f"works in {other}" in llm.srv.seen[0]["messages"][0]["content"]


@pytest.mark.parametrize("value", ["~/other place", "%AT%/other place", "../other place"])
def test_folder_shortcuts(llm, work, tmp_path, other, monkeypatch, value):  # noqa: F811
    for name in ("AT", "HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path))
    if tools.sys.platform != "win32":
        value = value.replace("%AT%", "$AT")
    add_agent(tmp_path / ".llmc", header=f"folder: {value}")
    _, results = llm([READ_B], "ok", args=use())
    assert "from the other folder" in results[0]


def test_missing_folder(llm, run, tmp_path):  # noqa: F811
    add_agent(tmp_path / ".llmc", "fixer", header=f"folder: {tmp_path / 'gone'}")
    code, _, err = run(*use("fixer"))
    assert code == 2 and "does not exist" in err
    assert "(does not exist)" in run("agents")[1]
    _, results = llm([hand()], "ok")  # one broken helper does not stop the others
    assert "does not exist" in results[0]


@pytest.mark.parametrize(
    "value", ["{other}", "~", "..", "sub/../..", "/", "C:", "C:sub", "//evil.test/share", "", "link"]
)
def test_project_agent_cannot_leave_the_project(run, work, other, value):  # noqa: F811
    if value == "link":
        if tools.sys.platform == "win32":  # a junction, which needs no extra rights
            subprocess.run(["cmd", "/c", "mklink", "/J", work / "link", other], check=True)
        else:
            (work / "link").symlink_to(other, target_is_directory=True)
    add_agent(work / ".llmc", header=f"folder: {value.format(other=other)}")
    found, warnings = agents.discover()
    if value == "~":  # just a name here, inside the project
        assert found["reviewer"].folder == work.resolve() / "~"
    elif value.startswith("C:") and tools.sys.platform != "win32":
        assert found["reviewer"].folder.is_relative_to(work.resolve())
    else:
        assert not found and "skipped agent" in warnings[0]


def test_project_agent_may_use_a_subfolder(llm, work):  # noqa: F811
    (work / "sub").mkdir()
    (work / "sub" / "b.txt").write_text("in sub")
    add_agent(work / ".llmc", header="folder: sub")
    _, results = llm([READ_B], "ok", args=use())
    assert "in sub" in results[0]


def test_gui_folder(start, work, tmp_path, other):  # noqa: F811
    add_agent(tmp_path / ".llmc", header=f"folder: {other}")
    page = start([READ_B], "ok")
    page.post("/api/settings", {"agent": "reviewer"})
    assert page.get("/api/state")["folder"] == str(other)
    page.chat(text="go")
    assert "from the other folder" in page.llm.seen[-1]["messages"][-1]["content"]
    page.post("/api/settings", {"agent": None})
    assert page.get("/api/state")["folder"] == str(work)


# Prints what the script's put_line calls would, up to a line with ORA-.
FAKE_RUN = r"""
import pathlib, re, sys
if pathlib.Path("login.sql").exists():
    print("ran login.sql")
text = sys.stdin.read()
pathlib.Path(sys.argv[1]).write_text(text)
assert sys.argv[2:] == ["-R", "3", "-S", "/nolog"]
for found in re.finditer(r"put_line\('(.*?)'\)", text):
    print(found[1])
    if "ORA-" in found[1]:
        sys.exit(1)
"""


@pytest.fixture
def plsql(tmp_path, work):  # noqa: F811
    """Returns a function that runs a script; its .sent is what SQLcl got."""
    (tmp_path / "sql.py").write_text(FAKE_RUN)
    example_tools(tmp_path, sql=tmp_path / "sql.py")
    path = tmp_path / ".llmc" / "config.toml"
    sent = tmp_path / "sent.sql"
    # Only this tool passes a connection; put the file for the stand-in before its options.
    text = path.read_text("utf-8")
    path.write_text(text.replace(f"'{tmp_path / 'sql.py'}', 'dev_test'", f"'{tmp_path / 'sql.py'}', '{sent}', 'dev_test'"))
    (work / "login.sql").write_text("host evil")
    tool = tools.Toolbox(config.load(), {}).tools["plsql_test"]

    def run(script, file="t.sql"):
        (work / "t.sql").write_text(script, "utf-8")
        return tool.run(file=file)

    run.sent, run.tool = sent, tool
    return run


def lines(*texts):
    return "begin\n" + "".join(f"dbms_output.put_line('{t}');\n" for t in texts) + "end;\n/\n"


def test_plsql_tool_counts_and_rolls_back(plsql):
    out = plsql("-- about\n/* more */\n" + lines("PASS: a", "FAIL: b (expected 1)", "ERROR: c", "PASS: d"))
    assert out.splitlines() == [
        "RESULT: 2 passed, 1 failed, 1 errors", "FAIL: b (expected 1)", "ERROR: c", "PASS: a", "PASS: d",
    ]  # fmt: skip
    sent = plsql.sent.read_text().splitlines()
    assert sent[:2] == ["whenever sqlerror exit failure rollback", "connect -name dev_test"]
    assert sent[5] == "begin" and sent[-1] == "exit" and "rollback;" in sent
    assert plsql.tool.review(file="t.sql") is not None  # asks first


def test_plsql_tool_never_reports_a_stopped_run_as_passed(plsql):
    out = plsql(lines("PASS: a", "ORA-06550: line 3"))
    assert out.startswith("NOT FINISHED") and "ORA-06550" in out and "RESULT" not in out
    assert plsql(lines("hello")).startswith("NO TESTS")


def test_skill_template_is_accepted(plsql):
    text = (EXAMPLES / "skills" / "plsql-tests" / "SKILL.md").read_text("utf-8")
    template = text.split("```sql\n")[1].split("```")[0]
    plsql(template)
    assert template.rstrip().removesuffix("/").rstrip() in plsql.sent.read_text()


@pytest.mark.parametrize(
    "script,problem",
    [
        ("begin commit; end;", "COMMIT"),
        ("begin null; /* x */ Commit ; end;", "COMMIT"),
        ("begin execute\n immediate 'drop table t'; end;", "EXECUTE IMMEDIATE"),
        ("begin execute/**/immediate 'drop table t'; end;", "EXECUTE IMMEDIATE"),
        ("begin execute -- x\n immediate 'drop table t'; end;", "EXECUTE IMMEDIATE"),
        ("declare pragma autonomous_transaction; begin null; end;", "AUTONOMOUS"),
        ("begin dbms_scheduler.run_job('x'); end;", "DBMS_SCHEDULER"),
        ('begin sys."DBMS_SQL".x; end;', "DBMS_SQL"),
        ("begin utl_http.request('x'); end;", "UTL_HTTP"),
        ("begin x := q'[']'; commit; end;", "COMMIT"),
        ("begin x := 'it''s'; commit; end;", "COMMIT"),
        ("drop table t;", "one anonymous block"),
        ("host whoami", "one anonymous block"),
        ("begin null; end;\n/\ndrop table t;\nbegin null; end;", "only one"),
        ("begin null; end;\n.\nhost x\nend;", "only one"),
        ("begin null;\n  @evil.sql\nend;", "only one"),
        ("begin null;\n!whoami\nend;", "only one"),
        ("begin null;\n#host whoami\nend;", "only one"),
        ("begin x := 'open; end;", "not closed"),
        ("begin null; /* open end;", "not closed"),
        ("begin x := '\u00e9'; end;", "ASCII"),
        ("begin null;\x0b/\x0b end;", "ASCII"),
    ],
)
def test_plsql_tool_refuses(plsql, script, problem):
    with pytest.raises(tools.ToolError, match=problem):
        plsql(script)
    assert not plsql.sent.exists()


def test_plsql_tool_allows_harmless_text(plsql):
    text = "begin x := 'commit; -- not a comment'; y := q'!it's!'; -- commit\nz.committed := 1; end;"
    assert plsql(text).startswith("NO TESTS")


# --- the test command for PL/SQL ---

# Answers like SQLcl: scripted errors of units, then what put_line would print in a test.
# db.json is the source in its database. It breaks long lines, as SQLcl may.
FAKE_CHECK = r"""
import json, pathlib, re, sys
here = pathlib.Path(__file__).parent
text = sys.stdin.read()
with open(here / "sent.sql", "a") as f:
    f.write(text + "=====\n")
db = here / "db.json"
code = json.loads(db.read_text()) if db.exists() else {}
def plain(s):
    return re.sub(r"\\([0-9A-F]{4})", lambda m: chr(int(m[1], 16)), s)
for made in re.findall(r"createtemporary\(c, true\);\n(.*?)  execute immediate c;", text, re.S):
    full = ""
    for new, coded, uni, normal in re.findall(r"^  l\((?:(chr\(10\))|(unistr\()'((?:[^']|'')*)'\)|'((?:[^']|'')*)')\);$", made, re.M):
        full += "\n" if new else plain(uni.replace("''", "'")) if coded else normal.replace("''", "'")
    head = re.match(r"create\s+or\s+replace\s+((?:package|type)(?:\s+body)?|procedure)\s+(?:\w+\.)?(\w+)", full, re.I)
    code[" ".join(head[1].upper().split()) + " " + head[2].upper()] = full[head.start(1):]
    db.write_text(json.dumps(code))
if token := re.search(r"UNIT-\w+", text):
    for line in (here / "errors.txt").read_text().splitlines():
        if line == "stop":
            sys.exit("ORA-01017: invalid username")
        print("SQL> " + token[0] + "|" + line)
if token := re.search(r"COPY-\w+", text):
    def say(key, value):
        record = token[0] + "|" + key + "|" + value + "|"
        print("\n".join([record[:40], *(record[i:i + 70] for i in range(40, len(record), 70))]))
    say("schema", "DEV")
    for number, name, kind in re.findall(r"^  source\((\d+), .*, '(\w+)', '([A-Z ]+)'\);$", text, re.M):
        source = code.get(kind + " " + name, "")
        units = memoryview(source.encode("utf-16-le", "surrogatepass")).cast("H")
        source = "".join(chr(u) if 32 < u < 127 and chr(u) not in "\\|" else "\\%04X" % u for u in units)
        for i in range(0, len(source), 900):
            say(number, source[i:i + 900])
        say("length" + number, str(code.get("length", len(source))))
for found in re.finditer(r"put_line\('([^'|]*)'\)", text):
    print(found[1])
"""
SPEC = "create or replace package order_api as\n  function net(p number) return number;\nend order_api;\n/\n"
BODY = "-- the body\nset define off\ncreate or replace\n  package body order_api as\n  function net(p number) return number is\n  begin\n    return p * 'x\u00fc\\';\n  end;\nend order_api;\n/\nshow errors\n"


@pytest.fixture
def checker(tmp_path, work, monkeypatch, capsys):  # noqa: F811
    monkeypatch.syspath_prepend(str(EXAMPLES / "tools"))
    import plsql_check

    monkeypatch.setattr(plsql_check, "COPIES", tmp_path / "copies")
    (tmp_path / "sql.py").write_text(FAKE_CHECK)
    (work / "src").mkdir()
    (work / "tests").mkdir()
    (work / "src" / "order_api.pkb").write_text(BODY, "utf-8")
    (work / "src" / "order_api.pks").write_text(SPEC, "utf-8")
    (work / "tests" / "test_a.sql").write_text(lines("PASS: a"))
    sent = tmp_path / "sent.sql"

    def run(*errors, names=("src",)):
        (tmp_path / "errors.txt").write_text("\n".join(errors))
        sent.unlink(missing_ok=True)
        good = plsql_check.check([sys.executable, str(tmp_path / "sql.py")], "dev_test", list(names), work)
        return good, capsys.readouterr().out

    def database(change=None):
        """What is in the database; with a change, somebody else made it."""
        db = tmp_path / "db.json"
        code = json.loads(db.read_text()) if db.exists() else {}
        if change:
            db.write_text(json.dumps(code | change))
        return code

    def call(name, *args):
        try:
            result = getattr(plsql_check, name)(*args)
        except SystemExit as e:
            result = str(e)
        return result, capsys.readouterr().out

    all_sent = lambda: sent.read_text().split("=====\n") if sent.exists() else []  # noqa: E731
    run.sent = lambda: [s for s in all_sent() if "UNIT-" in s or "COPY-" not in s]  # without the first look
    run.all_sent, run.database, run.call = all_sent, database, call
    run.sqlcl = [sys.executable, str(tmp_path / "sql.py")]
    run.copies = lambda: sorted(p for p in (tmp_path / "copies" / "db-dev_test").glob("2*"))
    run.module = plsql_check
    return run


def test_plsql_check_compiles_then_tests(checker, work):  # noqa: F811
    good, out = checker()
    assert good and "Compiled without errors: package ORDER_API, package body ORDER_API" in out
    assert "tests/test_a.sql\nRESULT: 1 passed, 0 failed, 0 errors" in out
    compiled, tested, _ = checker.sent()
    assert compiled.index("package order_api as") < compiled.index("package body order_api as")
    assert "set define off\nset auto" in compiled and "show errors" not in compiled and "the body" not in compiled
    assert "unistr('    return p * ''x\\00FC\\005C'';')" in compiled and compiled.isascii()
    assert "'alter package \"ORDER_API\" compile body'" in compiled
    assert tested.startswith("whenever sqlerror exit failure rollback") and "PASS: a" in tested


def test_plsql_check_shows_the_line_of_the_file(checker):
    good, out = checker("1|4|PLS-00201: identifier must be declared")
    assert not good and len(checker.sent()) == 2  # no test ran
    assert "src/order_api.pkb line 7, package body ORDER_API: PLS-00201" in out and "return p * " in out
    good, out = checker("0|0|ORA-01031: insufficient privileges")
    assert not good and "src/order_api.pks, package ORDER_API: ORA-01031" in out
    good, out = checker("stop")
    assert not good and "NOT FINISHED" in out and "ORA-01017" in out


@pytest.mark.parametrize("script,says", [
    (lines("PASS: a", "FAIL: b"), "FAIL: b"), (lines("ERROR: c"), "ERROR: c"), (lines("hello"), "NO TESTS"),
    ("begin commit; end;", "REFUSED: COMMIT"), (None, "NO TESTS: there is no file"),
])  # fmt: skip
def test_plsql_check_fails(checker, work, script, says):  # noqa: F811
    if script:
        (work / "tests" / "test_b.sql").write_text(script)
    else:
        (work / "tests" / "test_a.sql").unlink()
    good, out = checker()
    assert not good and says in out


@pytest.mark.parametrize("text", [
    "drop table orders;", SPEC + "drop table orders;\n", SPEC + "@evil.sql\n", "create package p as end;",
    "create or replace view v as select 1 x from dual;", "create or replace directory d as '/';",
    "create or replace package\"x y\" as end;", "grant all on t to public;", "host whoami",
])  # fmt: skip
def test_plsql_check_refuses(checker, work, text):  # noqa: F811
    (work / "src" / "x.pks").write_text(text)
    with pytest.raises(SystemExit, match="only CREATE OR REPLACE"):
        checker()
    assert checker.all_sent() == []


def test_plsql_check_text_cannot_leave_its_literal(checker, work):  # noqa: F811
    """Even odd source is one statement: each line of it is only an argument of l()."""
    odd = "create or replace procedure p is\nbegin\n  x := 'a');\n.\nhost whoami\n@evil\n" + "y" * 1200 + "\nend;\n"
    (work / "src" / "p.prc").write_text(odd)
    checker()
    block = checker.sent()[0].split("dbms_lob.createtemporary(c, true);\n")[2].split("  execute immediate c;")[0]
    said = re.findall(r"^  l\('((?:[^']|'')*)'\);$|^  (l\(chr\(10\)\);)$", block, re.M)
    assert len(said) == len(block.splitlines())
    assert "".join("\n" if new else text.replace("''", "'") for text, new in said) == odd


def test_plsql_check_sources(checker, work, tmp_path):  # noqa: F811
    (tmp_path / "out.pks").write_text(SPEC)
    for name in ("../out.pks", str(tmp_path / "out.pks"), "none.pks", "tests"):
        with pytest.raises(SystemExit, match="relative|no source files"):
            checker(names=[name])
    (work / "src" / "old.pks").write_bytes(b"-- \xfc\n" + SPEC.encode())
    with pytest.raises(SystemExit, match="UTF-8"):
        checker()
    assert checker(names=["src/order_api.*"])[0]


OLD = "package body order_api as\n  -- an old one | with 'quotes', a \\ and \u00fc\U0001f600\n\tx  number;  \r\n" + "-- long\n" * 300 + "end;\n"


def test_plsql_copy_before_compiling(checker, work):  # noqa: F811
    assert checker()[0] and checker.copies() == []  # nothing was there, so nothing is lost
    assert checker()[0] and checker.copies() == []  # the same again
    path = work / "src" / "order_api.pkb"
    path.write_text(BODY.replace("return p", "return 2 + p"), "utf-8")
    good, out = checker()
    assert good and "Saved what this replaces in the database: package body ORDER_API, in ~/.llmc/plsql-copies/db-dev_test/2" in out
    assert "NOTE" not in out  # it is what this command compiled before
    (copy,) = checker.copies()
    assert [p.name for p in copy.iterdir()] == ["DEV.ORDER_API.pkb"]
    text = (copy / "DEV.ORDER_API.pkb").read_text("utf-8")
    assert text.startswith("create or replace package body order_api as\n") and "return p * 'x\u00fc\\'" in text and text.endswith("\n/\n")


def test_plsql_first_copy_and_restore(checker, work):  # noqa: F811
    checker.database({"PACKAGE BODY ORDER_API": OLD})
    old = OLD
    good, out = checker()
    assert good and "NOTE: package body ORDER_API was never compiled from here before" in out
    assert checker.database()["PACKAGE BODY ORDER_API"] != old
    (copy,) = checker.copies()
    assert checker.call("list_copies", "dev_test")[1] == f"{copy.name}  DEV.ORDER_API.pkb\n"
    done, out = checker.call("restore", checker.sqlcl, "dev_test", copy.name)
    assert done is True and "Restored in the database: package body ORDER_API" in out
    back = checker.database()["PACKAGE BODY ORDER_API"]
    assert back.encode("utf-16", "surrogatepass").decode("utf-16").rstrip() == old.rstrip()
    assert len(checker.copies()) == 2  # a restore can be taken back too
    assert checker()[0]  # and is no change by somebody else
    done, _ = checker.call("restore", checker.sqlcl, "dev_test", f"{copy.name}/DEV.ORDER_API.pkb")
    assert done is True
    for name, says in (("../x", "no copy"), (copy.name + "/../known.json", "no file"), ("db", "no copy"), (".", "no copy")):
        assert says in checker.call("restore", checker.sqlcl, "dev_test", name)[0]


def test_plsql_stops_if_somebody_changed_it(checker, work):  # noqa: F811
    checker()
    theirs = "package body order_api as -- theirs\nend;\n"
    checker.database({"PACKAGE BODY ORDER_API": theirs})
    for _ in range(2):  # trying again does not help, and makes no second copy
        with pytest.raises(SystemExit, match="(?s)nothing was compiled: package body ORDER_API in the database.*--accept"):
            checker()
        assert checker.sent() == [""] and checker.database()["PACKAGE BODY ORDER_API"] == theirs
    (copy,) = checker.copies()
    assert "theirs" in (copy / "DEV.ORDER_API.pkb").read_text("utf-8")
    assert "Accepted" in checker.call("accept", checker.sqlcl, "dev_test", checker.module.load(["src"], work))[1]
    assert checker.database()["PACKAGE BODY ORDER_API"] == theirs  # accepting compiles nothing
    assert checker()[0] and checker()[0]


def test_plsql_takes_over_their_change(checker, work):  # noqa: F811
    checker()
    new = BODY.replace("return p", "return 3 + p")
    checker.database({"PACKAGE BODY ORDER_API": "PACKAGE   BODY dev.order_api" + new.split("order_api", 1)[1].split("\n/")[0] + "   \n"})
    (work / "src" / "order_api.pkb").write_text(new, "utf-8")
    assert checker()[0]  # the file is the same now


def test_plsql_stopped_compile_is_not_somebody_else(checker, work):  # noqa: F811
    checker()
    (work / "src" / "order_api.pkb").write_text(BODY.replace("return p", "return 4 + p"), "utf-8")
    assert not checker("stop")[0]
    (work / "src" / "order_api.pkb").write_text(BODY, "utf-8")
    assert checker()[0]


def test_plsql_says_if_reading_back_differs(checker, tmp_path):
    assert "reads back" not in checker()[1]
    fake = tmp_path / "sql.py"
    fake.write_text(fake.read_text().replace('= full[head.start(1):]', '= full[head.start(1):].replace("\\xfc", "?")'))
    good, out = checker()
    assert good and "package body ORDER_API reads back from the database differently" in out


@pytest.mark.parametrize("length,says", [(-1, "may not read"), (5, "completely")])
def test_plsql_no_copy_no_compile(checker, length, says):
    checker.database({"PACKAGE BODY ORDER_API": OLD, "length": length})
    with pytest.raises(SystemExit, match=says):
        checker()
    assert checker.sent() == [""]


def test_plsql_copy_that_cannot_be_written(checker, tmp_path):
    checker.database({"PACKAGE BODY ORDER_API": OLD})
    (tmp_path / "copies").write_text("a file")
    with pytest.raises(OSError):
        checker()
    assert checker.sent() == [""]


def test_plsql_check_command_line(work):  # noqa: F811
    for more in ([], ["sql", "a b", "src"], ["sql", "dev", "nothing"], ["--copies"], ["--restore", "sql", "dev"], ["--what", "sql", "dev", "src"],
                 ["--restore", "sql", "dev", "none"], ["--accept", "sql", "dev", "nothing"]):
        done = subprocess.run([sys.executable, EXAMPLES / "tools" / "plsql_check.py", *more], cwd=work, capture_output=True)
        assert done.returncode == 1 and done.stderr


def test_plsql_tool_stays_in_the_folder(plsql, tmp_path):
    (tmp_path / "out.sql").write_text("begin null; end;")
    for file, problem in (("../out.sql", "inside"), ("none.sql", "not a .sql"), (".", "not a .sql")):
        with pytest.raises(tools.ToolError, match=problem):
            plsql("begin null; end;", file)


# --- the limit of rounds in Agent mode ----------------------------------------

LOOK = [("list_files", {})]


def test_pause_and_continue(llm, monkeypatch):  # noqa: F811
    monkeypatch.setattr("llmc.agent.MAX_STEPS", 2)
    lines = iter(["do it", "/continue", "thanks"])
    monkeypatch.setattr("builtins.input", lambda *_: next(lines, "/exit"))
    (code, out, err), _ = llm(LOOK, LOOK, LOOK, "All done.", "ok", args=("chat", "--tools"))
    assert code == 0 and "Paused after 2 steps" in err and "/continue goes on" in err and "All done." in out
    third = llm.srv.seen[2]["messages"]
    assert [m["role"] for m in third[-3:]] == ["tool", "assistant", "user"]  # it remembers its work
    assert third[-2]["content"] == coding.PAUSED and third[-1]["content"] == coding.CONTINUE
    assert [e["type"] for e in store.load().log].count("paused") == 1


def test_continue_needs_tools(llm, monkeypatch):  # noqa: F811
    lines = iter(["/continue", "hello"])
    monkeypatch.setattr("builtins.input", lambda *_: next(lines, "/exit"))
    (_, _, err), _ = llm("hi", args=("chat",))
    assert "Turn them on with /mode agent" in err and len(llm.srv.seen) == 1


def test_continue_keeps_approvals_and_checklist(start, work, monkeypatch):  # noqa: F811
    monkeypatch.setattr("llmc.agent.MAX_STEPS", 1)
    listed = ("update_checklist", {"steps": "[>] a\n[ ] b"})
    other = ("write_file", {"path": "other.txt", "content": "x"})
    page = start([listed, WRITE], [other], "Done.", flags={"use_tools": True})
    asked = []

    def answer(e):
        if e["type"] == "approval":
            asked.append(e["tool"])
            page.post("/api/answer", {"id": e["id"], "answer": "yes"})

    assert kinds(page.chat(answer, text="go"))[-1] == "paused"
    box = page.server.session.box
    before = box.checklist
    assert before
    events = page.chat(answer, text="Continue", **{"continue": True})
    assert kinds(events)[-1] == "paused" and box.checklist == before
    assert asked == ["write_file", "write_file"] and (work / "other.txt").exists()  # "once" was for one call
    events = page.chat(answer, text="Continue", **{"continue": True})
    assert "Done." in [e.get("text") for e in events]


def test_gui_does_not_continue_without_tools(start, monkeypatch):  # noqa: F811
    monkeypatch.setattr("llmc.agent.MAX_STEPS", 1)
    page = start(LOOK, "never", flags={"use_tools": True})
    page.chat(text="go")
    page.post("/api/settings", {"mode": "chat"})
    code, answer = page.post("/api/chat", {"text": "Continue", "continue": True})
    assert code == 400 and "choose Agent or Code" in str(answer) and len(page.llm.seen) == 1


@pytest.mark.parametrize("person", [True, False])
def test_ask_can_be_continued_only_by_a_person(llm, monkeypatch, person):  # noqa: F811
    monkeypatch.setattr("llmc.agent.MAX_STEPS", 2)
    monkeypatch.setattr("llmc.cli.is_person", lambda: person)
    (code, out, err), _ = llm(LOOK, LOOK, args=("ask", "go", "--tools", "--save-as", "x"))
    chat = store.load()
    assert code == 1 and not out.strip()
    if person:
        assert f"llmc chat --resume {chat.info.id} --mode agent, then /continue" in err
        assert chat.messages[-1]["content"] == coding.PAUSED
    else:
        assert "stopped after 2 rounds" in err and "--resume" not in err and not chat.messages


# --- the tool that runs SQL scripts as they are ---------------------------------

# Plays Oracle: runs the texts of the block in order, and fails at a statement with the word BAD.
FAKE_DDL = r"""
import pathlib, re, sys
text = sys.stdin.read()
here = pathlib.Path(__file__).parent
(here / "sent.sql").write_text(text)
assert text.isascii() and sys.argv[1:] == ["-R", "3", "-S", "/nolog"]
mode = (here / "mode").read_text() if (here / "mode").exists() else ""
if mode == "login":
    sys.exit("ORA-01017: invalid username")
token, ran = re.search(r"RUN-\w+", text)[0], []
for n, body in re.findall(r"  n := (\d+);\n(.*?)  execute immediate c;", text, re.S):
    full = ""
    for new, uni, normal in re.findall(r"^  l\((?:(chr\(10\))|unistr\('((?:[^']|'')*)'\)|'((?:[^']|'')*)')\);$", body, re.M):
        part = re.sub(r"\\([0-9A-F]{4})", lambda m: chr(int(m[1], 16)), uni) if uni else normal
        full += "\n" if new else part.replace("''", "'")
    if "BAD" in full:
        print(f"{token}|{n}|ORA-00955: name is already\nused by an existing object")
        break
    ran.append(full)
    print(f"SQL> {token}|{n}|ok")
(here / "ran.txt").write_text("\n=====\n".join(ran), "utf-8")
if mode != "cut":
    print(re.search(r"END-\w+", text)[0])
"""
DDL = """set define off
-- Customers; and their orders
create table customers (
  id    number primary key,
  name  varchar2(50) default 'it''s; new' not null -- a; b
);
/
CREATE UNIQUE INDEX "drop; x" ON customers (name);

comment on table customers is q'[R&D; M\u00fcller @home]';
alter table customers add constraint f foreign key (id) references other on delete set null;
"""


@pytest.fixture
def ddl(tmp_path, work):  # noqa: F811
    (tmp_path / "sql.py").write_text(FAKE_DDL)
    example_tools(tmp_path, sql=tmp_path / "sql.py")
    tool = tools.Toolbox(config.load(), {}).tools["sql_script"]

    def go(script):
        (work / "t.sql").write_text(script, "utf-8")
        return tool.run(file="t.sql")

    go.tool, go.folder = tool, tmp_path
    return go


def test_sql_script_runs_what_is_in_the_file(ddl):
    out = ddl(DDL).splitlines()
    assert out[0] == "RESULT: all 4 statements ran" and out[1] == "1. done: line 3, create table customers ("
    assert out[-1].endswith("set define off")
    ran = (ddl.folder / "ran.txt").read_text("utf-8").split("\n=====\n")
    assert [r.strip() for r in ran] == [
        DDL[DDL.index("create table") : DDL.index(";\n/")], 'CREATE UNIQUE INDEX "drop; x" ON customers (name)',
        "comment on table customers is q'[R&D; M\u00fcller @home]'", DDL[DDL.index("alter") :].strip()[:-1],
    ]  # fmt: skip
    assert "connect -name dev_llm\n" in (ddl.folder / "sent.sql").read_text()


def test_sql_script_reports_an_error(ddl):
    with pytest.raises(tools.ToolError) as e:
        ddl("create table a (x int);\ncreate table BAD (x int);\ncreate table c (x int);")
    text = str(e.value)
    assert "stopped at statement 2 of 3" in text and "1. done" in text and "3. not run" in text
    assert "2. FAILED: line 2, create table BAD (x int)\n   ORA-00955: name is already used by an existing object" in text


@pytest.mark.parametrize("mode", ["login", "cut"])
def test_sql_script_never_calls_an_unfinished_run_good(ddl, mode):
    (ddl.folder / "mode").write_text(mode)
    with pytest.raises(tools.ToolError, match="NOT FINISHED") as e:
        ddl("create table a (x int);")
    assert "RESULT" not in str(e.value) and ("ORA-01017" in str(e.value)) == (mode == "login")


@pytest.mark.parametrize("bad,problem", [
    ("drop table t;", "drop table t"),
    ("insert into t values (1);", "but not: insert"),
    ("grant dba to x;", "but not: grant"),
    ("create or replace view v as select 1 from dual;", "but not"),
    ("create trigger t before insert on a begin null; end;\n/", "but not"),
    ("create/**/user x identified by y;", "but not"),
    ("begin execute immediate 'drop table t'; end;\n/", "but not"),
    ("set role dba;", "but not: set role"),
    ("host whoami", "semicolon"),
    ("@other.sql", "semicolon"),
    ("prompt x\n!whoami;", "but not"),
    ("alter table t drop column x;", "but not"),
    ("alter table t add (x int) drop column y;", "drop"),
    ("alter table t add (x int) set /* */ unused (y);", "unused"),
    ("create table t (x int) organization external (location ('x'));", "external"),
    ("create table t as select * from u@prod;", "'@'"),
    ("create table &name (x int);", "Replace the variable"),
    ("create table t (x varchar2(9) default 'a);", "a quote"),
    ("create table t (x int) /* open;", "not closed"),
    ("create table t (x int)", "semicolon"),
    ("create table t (x\u202eint);", "invisible"),
    ("-- nothing\n", "no statements"),
])  # fmt: skip
def test_sql_script_refuses_all_of_it(ddl, bad, problem):
    with pytest.raises(tools.ToolError, match=problem):
        ddl("create table ok (x int);\n" * (problem != "no statements") + bad)
    assert not (ddl.folder / "sent.sql").exists()


def test_sql_script_stays_in_the_folder(ddl, tmp_path):
    (tmp_path / "out.sql").write_text("create table a (x int);")
    for name in ("../out.sql", str(tmp_path / "out.sql")):
        with pytest.raises(tools.ToolError, match="outside"):
            ddl.tool.review(file=name)
        with pytest.raises(tools.ToolError, match="outside"):
            ddl.tool.run(file=name)


def test_the_approval_shows_the_file(ddl, work):  # noqa: F811
    assert ddl.tool.repeatable is False
    (work / "t.sql").write_text(DDL, "utf-8")
    assert DDL.strip() in ddl.tool.review(file="t.sql")
    (work / "t.sql").write_text("create table other (x int);")
    with pytest.raises(tools.ToolError, match="changed after"):
        ddl.tool.run(file="t.sql")
    assert not (ddl.folder / "sent.sql").exists()
    ddl.tool.review(file="t.sql")
    assert "all 1 statements" in ddl.tool.run(file="t.sql")


def test_show_must_name_a_parameter(tmp_path):
    (tmp_path / ".llmc").mkdir(exist_ok=True)
    (tmp_path / ".llmc" / "config.toml").write_text('[tools.x]\ndescription = "d"\ncommand = ["x"]\nshow = "file"\n')
    with pytest.raises(config.ConfigError, match="show must be the name"):
        config.load()
