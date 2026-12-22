"""Named agents: what they add, and what they must not be able to do."""

import pytest
from test_gui import kinds, start  # noqa: F401
from test_llmc import isolated, run  # noqa: F401
from test_tools import approve, llm, work  # noqa: F401

from llmc import agents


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
    assert offered(request) == ["read_file", "list_files", "search_files"]  # read-only


@pytest.mark.parametrize("header", ["tools: read_file", "tools: [read_file]"])
def test_agent_cannot_use_unlisted_tools(llm, work, tmp_path, approve, header):  # noqa: F811
    add_agent(tmp_path / ".llmc", header=header)
    asked = approve("yes")
    _, results = llm([WRITE], "ok", args=("ask", "go", "--agent", "reviewer", "--tools"))
    assert offered(llm.srv.seen[0]) == ["read_file"]
    assert "no tool named" in results[0] and asked == [] and not (work / "n.txt").exists()


def test_listed_tool_still_needs_approval(llm, work, tmp_path):  # noqa: F811
    add_agent(tmp_path / ".llmc", header="tools: write_file")
    _, results = llm([WRITE], "ok", args=("ask", "go", "--agent", "reviewer"))
    assert results[0].startswith("Denied") and not (work / "n.txt").exists()


def test_policy_beats_agent(llm, tmp_path):  # noqa: F811
    (tmp_path / "managed.toml").write_text('[policy]\ndisabled_tools = ["run_command"]\n')
    add_agent(tmp_path / ".llmc", header="tools: read_file, run_command")
    llm("ok", args=("ask", "go", "--agent", "reviewer"))
    assert offered(llm.srv.seen[0]) == ["read_file"]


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

    def respond(client, model, *rest):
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


def page_with(start, tmp_path, *script, **kw):  # noqa: F811
    page = start(*script, **kw)
    page.server.session.crew = agents.discover()[0]
    return page


def test_gui_switch(start, work, tmp_path):  # noqa: F811
    add_agent(tmp_path / ".llmc", header="tools: read_file\nmodel: big")
    page = page_with(start, tmp_path, [WRITE], "ok", "plain")
    assert page.post("/api/settings", {"agent": "reviewer"})[0] == 200
    state = page.get("/api/state")
    assert (state["agent"], state["model"]) == ("reviewer", "big")
    assert [t["name"] for t in state["tools"]] == ["read_file"]
    assert "approval" not in kinds(page.chat(text="go"))
    assert not (work / "n.txt").exists()
    assert page.post("/api/settings", {"agent": None})[0] == 200
    page.chat(text="hi")
    assert "tools" not in page.llm.seen[-1]
    assert page.post("/api/settings", {"agent": "nope"})[0] == 502


def test_gui_always_allow_is_per_agent(start, work, tmp_path):  # noqa: F811
    add_agent(tmp_path / ".llmc", header="tools: write_file")
    page = page_with(start, tmp_path, [WRITE], "ok", [WRITE], "ok", flags={"use_tools": True})
    page.chat(page.answering("always"), text="go")
    page.post("/api/settings", {"agent": "reviewer"})
    assert "approval" in kinds(page.chat(page.answering("no"), text="go"))
