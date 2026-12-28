"""Saved questions for agents: llmc test."""

import json

import pytest
from test_llmc import isolated, run  # noqa: F401
from test_schedule import ready, write_agent  # noqa: F401
from test_tools import llm, work  # noqa: F401

from llmc import activity, checks, store
from llmc.errors import ConfigError

TWO = """
[[test]]
name = "notice"
ask = "What is the notice period?"
contains = ["acme", ["90 days", "three months"]]
uses = ["read_file: a.txt"]
never_uses = ["write_file"]

[[test]]
ask = "How many?"
contains = "42"
lacks = ["sorry"]
"""
READ, GOOD = [("read_file", {"path": "a.txt"})], "Acme: **90  days**"


@pytest.fixture
def test(run, llm, ready):  # noqa: F811
    (ready / "tests").mkdir()

    def go(*script, tests=TWO, args=("helper",)):
        if tests:
            (ready / "tests" / "helper.toml").write_text(tests, "utf-8")
        llm.srv.script, llm.srv.seen = list(script), []
        return run("test", *args)

    return go


def test_pass_then_worse_then_better(test, llm, ready):  # noqa: F811
    code, out, err = test(READ, GOOD, "It is 42.")
    assert code == 0 and "2 of 2 passed" in out, (out, err)
    assert "answer:" not in out and "last time" not in out.lower()
    first, last = llm.srv.seen[0]["messages"], llm.srv.seen[-1]["messages"]
    assert first[0]["content"].startswith("Help.") and first[-1]["content"] == "What is the notice period?"
    assert [m["role"] for m in last] == ["system", "user"]  # each question starts anew
    assert store.recent() == []

    code, out, _ = test("Acme: 30 days", "It is 42.")
    assert code == 1 and "1 of 2 passed, 1 got worse" in out and "FAILED       notice" in out and "(was ok last time)" in out
    assert "does not contain '90 days' or 'three months'" in out and "did not use read_file: a.txt" in out
    assert "tools: none" in out and "answer: Acme: 30 days" in out
    code, out, _ = test(args=())
    assert code == 0 and "FAILED       notice" in out and "ok           How many?" in out

    write_agent(ready, "read_file")
    code, out, _ = test(READ, GOOD, args=("helper", "--only", "NOTICE", "-m", "new", "--show"))
    assert code == 0 and "1 of 1 passed, 1 got better" in out and "answer: Acme" in out
    assert "the model was m and the agent's instructions or tools were different" in out
    assert len(checks.past("helper", ready / "tests" / "helper.toml")) == 2  # the other result is kept


def test_nobody_approves(test, work, ready, monkeypatch):  # noqa: F811
    class Person:
        def isatty(self):
            return True

    monkeypatch.setattr("sys.stdin", Person())  # it must not ask, even if somebody is there
    write = [("write_file", {"path": "new.txt", "content": "x"})]
    only = '[[test]]\nask = "Write"\nuses = ["write_file"]\n'
    code, out, _ = test(write, "Done", tests=only)
    assert code == 1 and not (work / "new.txt").exists()
    assert "did not use write_file successfully" in out and "write_file (denied)" in out
    assert activity.entries(1)[-1]["approval"] == "nobody"
    assert test(write, "Done", tests=only, args=("helper", "--allow", "write_file"))[0] == 0
    assert (work / "new.txt").exists()
    # Trying counts for never_uses, also when it was refused
    code, out, _ = test(write, "Done", tests=only.replace("uses", "never_uses"))
    assert code == 1 and "it tried to use write_file" in out


def test_several_times(test):
    one = '[[test]]\nask = "How many?"\ncontains = ["42"]\n'
    code, out, _ = test("42", "7", "42", tests=one, args=("helper", "--times", "3"))
    assert code == 1 and "FAILED 1/3" in out and "answer 2 of 3" in out and "answer 1 of 3" not in out


def test_tools_of_another_agent_count(test, ready):  # noqa: F811
    write_agent(ready, "run_agent")
    (ready / "agents" / "reader.md").write_text("---\ndescription: Reads\n---\nRead.\n")
    task = [("run_agent", {"agent": "reader", "task": "read it"})]
    code, out, _ = test(task, READ, "found", "done", tests='[[test]]\nask = "x"\nuses = ["read_file"]\n')
    assert code == 0, out


def test_failures(test, llm, ready, run):  # noqa: F811
    code, out, _ = test("", "42")
    assert code == 1 and "it gave no answer" in out and "1 of 2 passed" in out
    # Without a server, stop at once, and keep earlier results
    code, out, err = run("test", "helper", "--base-url", "http://127.0.0.1:1/v1")
    assert code == 4 and "passed" not in out
    assert len(checks.past("helper", ready / "tests" / "helper.toml")) == 2


@pytest.mark.parametrize(
    ("text", "says"),
    [
        ("", "[[test]]"),
        ("x = 1", "unknown setting x"),
        ("[[test]\n", "helper.toml"),
        ('[[test]]\ncontains = ["a"]', "ask is missing"),
        ('[[test]]\nask = "a"', "nothing to check"),
        ('[[test]]\nask = "a"\ncontains = []', "nothing to check"),
        ('[[test]]\nask = "a"\ncontains = [42]', "texts in quotes"),
        ('[[test]]\nask = "a"\ncontains = [[]]', "texts in quotes"),
        ('[[test]]\nask = "a"\nlacks = ["** "]', "texts in quotes"),
        ('[[test]]\nask = "a"\nlacks = [["a"]]', "texts in quotes"),
        ('[[test]]\nask = "a"\ncontain = ["a"]', "unknown setting contain"),
        ('[[test]]\nask = "a"\nlacks = ["b"]\n' * 2, "two tests"),
        ('[[test]]\nask = "a"\nnever_uses = ["write_fil"]', "no tool 'write_fil'"),
    ],
)
def test_wrong_file(test, llm, text, says):  # noqa: F811
    code, _, err = test(tests=text or "\n")
    assert code == 2 and says in err and llm.srv.seen == []


def test_make_a_file(run, ready, work):  # noqa: F811
    code, _, err = run("test", "helper")
    assert code == 2 and "--init" in err
    assert run("test", "helper", "--init")[0] == 0
    path, tests = checks.load("helper")
    assert path == ready / "tests" / "helper.toml" and tests[0].contains == [["Acme"], ["90 days", "three months"]]
    assert run("test", "helper", "--init")[0] == 2  # never overwrites
    assert run("test", "stranger", "--init")[0] == 1
    assert "helper" in run("test")[1]
    # One in the project is used, unless the user has their own
    path.unlink()
    (work / ".llmc" / "tests").mkdir(parents=True)
    (work / ".llmc" / "tests" / "helper.toml").write_text(TWO)
    assert len(checks.load("helper")[1]) == 2
    for args in (("--all", "helper"), ("--only", "x"), ("--times", "0", "helper"), ("--only", "nothing", "helper"), ("--init",)):
        assert run("test", *args)[0] == 2, args


@pytest.mark.parametrize(
    ("answer", "text", "found"),
    [
        ("There are **42** orders.", "42 orders", True),
        ("42.", "42", True),
        ("1,042", "42", False),
        ("42.5", "42", False),
        ("420", "42", False),
        ("The value is 3.42", "42", False),
        ("Order A42b", "a42b", True),
        ("don\u2019t \u2013 ever", "Don't - ever", True),
        ("STRASSE", "stra\u00dfe", True),
        ("two\nlines", "two lines", True),
    ],
)
def test_has(answer, text, found):
    assert checks.has(answer, text) is found


def test_arguments_are_read_as_meant():
    calls = [("sql", json.dumps({"q": 'SELECT "A"\nFROM Orders', "path": "C:\\new"}), "ok")]
    for text in ("from orders", '"a"', "c:\\new"):
        assert checks.problems(checks.Test("t", "a", uses=[f"sql: {text}"]), "", calls) == []
    assert checks.problems(checks.Test("t", "a", uses=["sql: customers"]), "", calls)


def test_damaged_results(ready):  # noqa: F811
    path = ready / "tests" / "helper.toml"
    for text in ("", "[]", '{"file": 1}', json.dumps({"file": str(path), "tests": {"a": {"x": 1}}})):
        store._write(checks._results("helper"), text)
        assert checks.past("helper", path) == {}


def test_unknown_agent_without_tests():
    with pytest.raises(ConfigError, match="no tests"):
        checks.load("nobody")
