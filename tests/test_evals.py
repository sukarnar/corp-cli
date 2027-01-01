"""What a skill adds: llmc eval."""

import json

import pytest
from test_llmc import isolated, run  # noqa: F401
from test_schedule import ready, write_agent  # noqa: F401
from test_tools import llm, work  # noqa: F401

from llmc import evals, skills, store
from llmc.errors import ConfigError

CASE = {"id": "april", "prompt": "Write notes from commits.txt", "files": ["evals/files/commits.txt"], "assertions": ["Has Added", "Is short"]}


def graded(*marks, quote="Added"):
    return json.dumps(
        {"results": [{"number": n, "quote": quote, "reason": "seen", "passed": m} for n, m in enumerate(marks, 1)]}
    )


@pytest.fixture
def skill(ready):  # noqa: F811
    folder = ready / "skills" / "notes"
    (folder / "evals" / "files").mkdir(parents=True)
    (folder / "SKILL.md").write_text("---\nname: notes\ndescription: Notes\n---\nGroup changes.\n")
    (folder / "style.md").write_text("Be brief.")
    (folder / "evals" / "files" / "commits.txt").write_text("fix login")
    return folder


@pytest.fixture
def go(run, llm, skill):  # noqa: F811
    def go(*script, cases=(CASE,), args=()):
        (skill / "evals" / "evals.json").write_text(json.dumps({"skill_name": "notes", "evals": list(cases)}))
        llm.srv.script, llm.srv.seen = list(script), []
        return run("eval", "notes", *args)

    return go


def test_with_and_without(go, llm, skill, work, run, ready):  # noqa: F811
    write = [("write_file", {"path": "notes.md", "content": "## Added\nlogin"})]
    code, out, err = go(write, "Done", graded(True, True), "Here: login", graded(False, True, quote="login"))
    assert code == 0, (out, err)
    assert "with       2 of 2 passed" in out and "without    1 of 2 passed" in out
    assert "FAILED Has Added" in out and 'seen "login"' in out and "+50 points" in out
    assert "Always passed on both sides" in out and "- april: Is short" in out and "Never passed" not in out
    seen = llm.srv.seen
    asked = seen[0]["messages"][-1]["content"]
    assert "Group changes." in asked and "commits.txt" in asked
    assert "Group changes." not in json.dumps(seen[3]) and "load_skill" not in json.dumps(seen[3])
    # The grader sees the file, but not whether there was a skill
    check = seen[2]["messages"][0]["content"]
    assert "## Added\nlogin" in check and "write_file (ok)" in check and "1. Has Added" in check and "skill" not in check
    assert seen[2]["temperature"] == 0 and not seen[2].get("tools")
    assert not (work / "notes.md").exists()

    kept = ready / "skill-evals" / "notes" / "iteration-1"
    assert (kept / "eval-april" / "with_skill" / "outputs" / "notes.md").read_text() == "## Added\nlogin"
    assert not (kept / "eval-april" / "with_skill" / "outputs" / "commits.txt").exists()  # it did not change
    assert (kept / "eval-april" / "without_skill" / "answer.md").read_text() == "Here: login"
    grading = json.loads((kept / "eval-april" / "without_skill" / "grading.json").read_text())
    assert grading["summary"] == {"passed": 1, "failed": 1, "total": 2, "pass_rate": 0.5}
    assert grading["assertion_results"][0] == {"text": "Has Added", "passed": False, "evidence": 'seen "login"'}
    assert "duration_ms" in json.loads((kept / "eval-april" / "with_skill" / "timing.json").read_text())
    data = json.loads((kept / "benchmark.json").read_text())["run_summary"]
    assert data["with_skill"]["pass_rate"] == {"mean": 1.0, "stddev": 0} and data["delta"]["pass_rate"] == 0.5
    assert (kept / "skill" / "style.md").is_file() and not (kept / "skill" / "evals").exists()
    code, out, _ = run("eval")
    assert code == 0 and "notes" in out and "1 eval " in out and "100% with it, 50% without, on m" in out
    assert store.recent() == []


def test_the_answers_are_hidden(go, llm):  # noqa: F811
    look = [("read_file", {"path": "../skill/style.md"}), ("read_file", {"path": "../skill/evals/evals.json"})]
    assert go(look, "Added", graded(True, True), look, "Added", graded(True, True))[0] == 0
    results = [[m["content"] for m in llm.srv.seen[n]["messages"] if m["role"] == "tool"] for n in (1, 4)]
    assert "Be brief." in results[0][0] and "there is no file" in results[0][1]
    assert all("outside the working folder" in r for r in results[1])


def test_worse_than_before(go, skill):
    old = (skill / "SKILL.md").read_text()
    code, _, err = go(args=("--previous",))
    assert code == 2 and "no earlier version" in err
    assert go("Added", graded(True, True), "Added", graded(True, True))[0] == 0
    code, _, err = go(args=("--previous",))
    assert code == 2 and "no earlier version" in err  # nothing changed since
    (skill / "SKILL.md").write_text(old.replace("Group changes", "Say nothing"))
    code, out, _ = go("no", graded(False, False, quote="no"), "Added", graded(True, True), args=("--previous",))
    assert code == 1 and "before     2 of 2" in out and "-100 points" in out and "the version of iteration 1" in out


def test_find(go, llm):  # noqa: F811
    load = [("load_skill", {"name": "notes"})]
    good = graded(True, True)
    code, out, _ = go(load, "Added", good, "Added", good, "Added", good, "Added", good, args=("--find", "--times", "2"))
    assert code == 0 and "loaded the skill" in out and "DID NOT LOAD" in out and "in 1 of 2 runs" in out
    assert "Group changes." not in llm.srv.seen[0]["messages"][-1]["content"]
    assert "load_skill" not in llm.srv.seen[2]["messages"][0]["content"]  # would tell the grader


def test_only_harmless_tools_without_approval(go, work, llm):  # noqa: F811
    outside = [("write_file", {"path": str(work / "x.txt"), "content": "x"}), ("run_command", {"command": "echo hi"})]
    code, _, _ = go(outside, "Added", graded(True, True), "")
    results = [m["content"] for m in llm.srv.seen[1]["messages"] if m["role"] == "tool"]
    assert "outside the working folder" in results[0] and "nobody is there" in results[1]
    assert not (work / "x.txt").exists()


def test_grader_corrects_itself(go, llm):  # noqa: F811
    code, out, _ = go("Added", "I think it is fine", graded(True, True), "Added", graded(True, True, quote="invented"), graded(True, True))
    assert code == 0 and "check this yourself" not in out
    assert "quote is not in the result" in llm.srv.seen[-1]["messages"][-1]["content"]
    code, out, _ = go("Added", graded(True), graded(True, True), "Added", *[graded(True, True, quote="invented")] * 2)
    assert code == 0 and out.count("check this yourself") == 2
    code, _, err = go("Added", "no", "no")
    assert code == 1 and "could not grade" in err and "--grader" in err


def test_no_answer_and_stopping(go, run, ready):  # noqa: F811
    code, out, _ = go("", "Added", graded(True, True))
    assert code == 1 and "with       0 of 2" in out and "it gave no answer" in out
    code, out, _ = run("eval", "notes", "--base-url", "http://127.0.0.1:1/v1")
    assert code == 4 and "points" not in out


def test_without_history_only_numbers_are_kept(go, ready):  # noqa: F811
    config = ready / "config.toml"
    config.write_text("history = false\n" + config.read_text())
    assert go("Added", graded(True, True), "Added", graded(True, True))[0] == 0
    kept = ready / "skill-evals" / "notes" / "iteration-1"
    assert sorted(p.name for p in kept.iterdir()) == ["benchmark.json", "skill"]


def test_agent(go, ready, llm):  # noqa: F811
    write_agent(ready, "read_file")
    good = graded(True, True)
    code, out, _ = go("Added", good, "Added", good, args=("--agent", "helper", "--grader", "judge"))
    assert code == 0 and "agent helper" in out and "graded by judge" in out
    assert [s["model"] for s in llm.srv.seen][1::2] == ["judge", "judge"]
    assert [t["function"]["name"] for t in llm.srv.seen[0]["tools"]] == ["read_file", "update_checklist"]
    assert go(args=("--agent", "helper", "--allow", "run_command"))[0] == 2


def test_init(run, skill):  # noqa: F811
    assert "No skill has evals" in run("eval")[2]
    code, out, _ = run("eval", "notes", "--init")
    assert code == 0 and "evals.json" in out
    found, _ = skills.discover()
    assert evals.load(found["notes"])[0].id == "a-short-name"
    assert run("eval", "notes", "--init")[0] == 2 and run("eval", "nothing")[0] == 1
    assert run("eval", "notes", "--only", "zzz")[0] == 2


@pytest.mark.parametrize(
    ("cases", "says"),
    [
        ([], "at least one"),
        ([{"prompt": " ", "assertions": ["a"]}], "prompt is missing"),
        ([{"prompt": "x"}], "nothing to check"),
        ([{"prompt": "x", "assertions": "a"}], "must be a list"),
        ([{"prompt": "x", "assertions": ["a"], "files": ["../../config.toml"]}], "outside the folder"),
        ([{"prompt": "x", "assertions": ["a"], "files": ["evals/none.txt"]}], "there is no file"),
        ([{"id": "A b", "prompt": "x", "assertions": ["a"]}, {"id": "a-b", "prompt": "y", "assertions": ["a"]}], "two evals"),
        ([{"id": True, "prompt": "x", "assertions": ["a"]}], "id must be"),
    ],
)
def test_mistakes(skill, cases, says):
    (skill / "evals" / "evals.json").write_text(json.dumps({"evals": cases}))
    with pytest.raises(ConfigError, match=says):
        evals.load(skills.discover()[0]["notes"])


def test_lenient_format(skill):
    (skill / "evals" / "files" / "data").mkdir()
    (skill / "evals" / "files" / "data" / "a.csv").write_text("1")
    cases = [
        {"id": 1, "prompt": "x", "expected_output": "a list", "files": ["evals/files/data/a.csv", "style.md"]},
        {"prompt": "y", "expectations": ["b"], "more": 1},
    ]
    (skill / "evals" / "evals.json").write_text(json.dumps({"evals": cases}))
    first, second = evals.load(skills.discover()[0]["notes"])
    assert first.id == "1" and first.assertions == ["The result fits this description: a list"]
    assert list(first.files) == ["data/a.csv", "style.md"]
    assert second.id == "2" and second.assertions == ["b"]


def test_quotes():
    result = "The answer:\n**Total:** 1,042 orders\nand “more” text"
    assert evals._quoted("total: 1,042 orders", result) and evals._quoted('Total ... "more" text', result) and evals._quoted("", result)
    assert not evals._quoted("1,043 orders", result)


def test_the_folder_is_named_only_if_it_holds_files(skill):
    assert str(skill) in skills.discover()[0]["notes"].prompt("x")
    (skill / "style.md").unlink()
    (skill / "SKILL.md.old").write_text("x")
    text = skills.discover()[0]["notes"].prompt("x")  # evals and old versions do not count
    assert str(skill) not in text and text.endswith("\n\nGroup changes.\n\nRequest: x")
