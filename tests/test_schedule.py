"""Agents at fixed times. Nothing is added to the Windows Task Scheduler here."""

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from xml.etree import ElementTree

import pytest
from test_gui import Page
from test_llmc import isolated, run  # noqa: F401
from test_tools import llm, work  # noqa: F401

from llmc import agents, config, gui, schedule, skills, store
from llmc.errors import LlmcError

NS = "{http://schemas.microsoft.com/windows/2004/02/mit/task}"
windows = pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")


@pytest.fixture
def tasks(monkeypatch):
    """What Windows would have been asked: the tasks by name."""
    known = {}

    def schtasks(*args):
        name, code = args[args.index("/TN") + 1], 0
        if args[0] == "/Create":
            known[name] = Path(args[-1]).read_text(encoding="utf-16")
        elif args[0] == "/Delete":
            del known[name]
        else:
            code = int(name not in known)
        return subprocess.CompletedProcess([], code, "", "")

    monkeypatch.setattr(schedule, "_schtasks", schtasks)
    return known


@pytest.fixture
def shown(monkeypatch):
    """The messages, and the windows opened after a Yes."""
    out = []
    monkeypatch.setattr(schedule, "_message", lambda title, text, question: out.append(text) or question)
    real = subprocess.Popen

    def popen(command, **kwargs):
        if "llmc.window" in command:
            return out.append(command)
        return real(command, **kwargs)

    monkeypatch.setattr(schedule.subprocess, "Popen", popen)
    return out


@pytest.fixture
def ready(llm, work, tmp_path, monkeypatch):  # noqa: F811
    """A configuration and an agent, also for the llmc that a schedule starts."""
    settings = tmp_path / "home" / "config.toml"
    (settings.parent / "agents").mkdir(parents=True)
    settings.write_text(
        f'base_url = "http://127.0.0.1:{llm.srv.server_port}/v1"\nmodel = "m"\n[tools.look]\ndescription = "Look"\n'
        f"command = ['{sys.executable}', '-c', 'print(42)']\nask = false\n"
    )
    monkeypatch.setenv("LLMC_CONFIG", str(settings))
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).parent.parent / "src"))
    write_agent(settings.parent)
    return settings.parent


def write_agent(folder, tools="read_file, write_file, save_document, look"):
    (folder / "agents").mkdir(parents=True, exist_ok=True)
    (folder / "agents" / "helper.md").write_text(f"---\ndescription: Helps\ntools: {tools}\n---\nHelp.\n")


ADD = ("schedule", "add", "check", "--agent", "helper", "--at", "13:00", "8:30", "--task", 'Look at "a.txt" & report')


@windows
def test_add_list_remove(run, ready, tasks, work):  # noqa: F811
    code, out, err = run(*ADD, "--allow", "write_file", "--days", "fri,Mon")
    assert code == 0, err
    assert "mon, fri at 08:30, 13:00" in out
    assert "without asking: look, read_file, write_file\n" in out and "approve: save_document\n" in out
    task = ElementTree.fromstring(tasks["llmc agent check"].split("?>", 1)[1])
    assert [e.text[-9:] for e in task.iter(f"{NS}StartBoundary")] == ["T08:30:00", "T13:00:00"]
    assert [e.tag for e in task.find(f".//{NS}DaysOfWeek")] == [f"{NS}Monday", f"{NS}Friday"]
    assert task.find(f".//{NS}RunLevel").text == "LeastPrivilege"
    arguments = task.find(f".//{NS}Arguments").text
    assert arguments.startswith("-P -m llmc.schedule check ") and arguments.endswith("config.toml")
    plan = schedule.load("check")
    assert plan.task == 'Look at "a.txt" & report' and plan.folder == str(work) and plan.source == "user"
    assert "has not run yet" in run("schedule")[1] and "does NOT run" not in run("schedule")[1]
    assert run(*ADD)[0] == 1 and run(*ADD, "--replace")[0] == 0
    assert schedule.load("check").allow == []
    tasks.clear()
    assert "does NOT run" in run("schedule")[1] and "Look at" in run("schedule", "show", "check")[1]
    assert run("schedule", "remove", "check")[0] == 0 and schedule.everything() == []
    code, _, err = run("schedule", "remove", "check")
    assert code == 1 and "no schedule" in err


@windows
@pytest.mark.parametrize(
    ("change", "says"),
    [
        (["--at", "25:00"], "not a time"),
        (["--days", "someday"], "not days"),
        (["--agent", "nobody"], "unknown agent"),
        (["--allow", "run_command"], "not in the agent's list"),
        (["--task", "x" * 9000], "longer than"),
        (["--task", ""], "--task is missing"),
        (["--base-url", "http://127.0.0.1:1/v1"], "--profile"),
    ],
)
def test_mistakes(run, ready, tasks, change, says):  # noqa: F811
    code, _, err = run(*ADD, *change)
    assert code and says in err and not tasks and not schedule.everything()


@windows
def test_other_mistakes(run, ready, tasks, monkeypatch):  # noqa: F811
    assert run("schedule", "add", "../x", *ADD[3:])[0] == 1
    (ready / "config.toml").write_text("history = false\n" + (ready / "config.toml").read_text())
    code, _, err = run(*ADD)
    assert code == 2 and "saving chats is off" in err and not tasks
    monkeypatch.setattr(schedule, "_schtasks", lambda *a: subprocess.CompletedProcess([], 1, "", "Access denied"))
    (ready / "config.toml").write_text((ready / "config.toml").read_text().replace("history = false\n", ""))
    code, _, err = run(*ADD)
    assert code == 1 and "Access denied" in err and not schedule.everything()


@windows
def test_a_key_of_this_window_only(run, ready, tasks, monkeypatch):  # noqa: F811
    monkeypatch.setenv("LLMC_API_KEY", "secret-key")
    code, out, err = run(*ADD)
    assert code == 0 and ("only in this window" in err) == schedule.temporary("LLMC_API_KEY") and "secret-key" not in out + err
    monkeypatch.setenv("LLMC_SURELY_NOT_SET_ANYWHERE", "x")
    assert schedule.temporary("LLMC_SURELY_NOT_SET_ANYWHERE") and not schedule.temporary("PATH")


def plan(work, **changes):  # noqa: F811
    values = {"name": "check", "agent": "helper", "task": "Do it.", "times": ["08:30"], "days": ["mon"]}
    made = schedule.Schedule(**values | {"folder": str(work), "source": "user"} | changes)
    store._write(schedule._path(made.name), json.dumps(vars(made)))
    return made


@windows
def test_a_run(llm, ready, work, shown):  # noqa: F811
    """The real llmc, started as Windows would, with a scripted model."""
    plan(work, allow=["write_file"])
    llm.srv.script = [
        [("look", {}), ("write_file", {"path": "new.txt", "content": "x"})],
        [("save_document", {"path": "r.docx", "content": "x"})],
        "All fine größe",
    ]
    assert schedule.main(["check"]) == 0, shown
    results = [m["content"] for m in llm.srv.seen[-1]["messages"] if m["role"] == "tool"]
    assert results[0] == "42" and (work / "new.txt").exists()
    assert "Denied" in results[2] and not (work / "r.docx").exists()
    message, window = shown
    assert "helper is done" in message and "approve it: save_document." in message and "größe" not in message
    (done,) = schedule.runs("check")
    assert window[-2:] == ["--resume", done.chat] and done.denied == ["save_document"]
    chat = store.load(done.chat)
    assert chat.info.title.startswith("check 20") and "größe" in chat.log[-1]["text"]
    assert "größe" not in schedule._path("check", "runs").read_text("utf-8")


@windows
def test_nothing_to_report(llm, ready, work, shown):  # noqa: F811
    plan(work, notify="needed")
    llm.srv.script = ["I looked.\n\n**Nothing to report.**"]
    assert schedule.main(["check"]) == 0 and shown == [] and store.recent() == []
    assert "end with this line" in llm.srv.seen[-1]["messages"][-1]["content"]
    llm.srv.script = ["The disk is full."]
    assert schedule.main(["check"]) == 0 and len(shown) == 2
    llm.srv.script = [[("write_file", {"path": "n.txt", "content": "x"})], "Nothing to report"]
    assert schedule.main(["check"]) == 0 and "write_file" in shown[2]
    assert [r.status for r in schedule.runs("check")] == ["nothing", "ok", "ok"]
    plan(work, notify="never")
    llm.srv.script = ["The disk is full."]
    assert schedule.main(["check"]) == 0 and len(shown) == 4


def test_failures_are_always_shown(ready, work, shown, run):  # noqa: F811
    assert schedule.main(["none"]) == 1 and "no schedule" in shown[0]
    plan(work, notify="never", agent="gone")
    assert schedule.main(["check"]) == 1 and "unknown agent" in shown[1]
    plan(work, folder=str(work / "gone"))
    assert schedule.main(["check"]) == 1 and len(shown) == 3
    # An agent that a project brought along must not take the place of the user's own
    plan(work)
    write_agent(work / ".llmc")
    (ready / "agents" / "helper.md").unlink()
    assert schedule.main(["check"]) == 1 and "now another one" in shown[3]
    assert "FAILED" in run("schedule")[1] and "now another one" in run("schedule")[1]


def test_a_failed_run_leaves_no_chat(ready, work, shown, monkeypatch):  # noqa: F811
    plan(work)
    (ready / "config.toml").write_text('base_url = "http://127.0.0.1:9/v1"\nmodel = "m"\n')
    write_agent(ready, "read_file")
    assert schedule.main(["check"]) == 1
    assert "nothing is listening" in shown[0]
    assert "Saved as" not in shown[0] and store.recent() == []


def test_a_run_that_takes_too_long(ready, work, monkeypatch):  # noqa: F811
    slow = "import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); time.sleep(30)"
    monkeypatch.setattr(schedule, "_command", lambda plan: [sys.executable, "-c", slow])
    monkeypatch.setattr(schedule, "MINUTES", 1.5 / 60)
    began = time.monotonic()
    result = schedule.run(plan(work))  # also ends what it started, which holds the output open
    assert result.status == "failed" and "did not finish" in result.text and time.monotonic() - began < 15


def test_old_runs_are_deleted(ready, work, monkeypatch):  # noqa: F811
    now = time.time()
    old, chats = [], {}
    for name, saved in (("old", 20), ("continued", 1)):
        chat = store.Chat()
        monkeypatch.setattr(store.time, "time", lambda saved=saved: now - saved * 86400)
        chat.save("s", "m", None)
        chats[name] = chat.info.id
        old.append(vars(schedule.Run(now - 20 * 86400, "ok", chat=chat.info.id)))
    monkeypatch.setattr(store.time, "time", lambda: now)
    store._write(schedule._path("check", "runs"), json.dumps(old))
    schedule._remember("check", schedule.Run(now, "ok", "text"))
    assert [i.id for i in store.recent()] == [chats["continued"]] and len(schedule.runs("check")) == 1


def test_run_in_the_terminal(llm, ready, work, run):  # noqa: F811
    plan(work)
    llm.srv.script = ["All fine"]
    code, out, err = run("schedule", "run", "check")
    assert (code, out) == (0, "All fine\n") and "Saved as chat" in err, err
    assert run("schedule", "run")[0] == 2 and run("schedule", "run", "none")[0] == 1


def test_days_and_times():
    assert schedule.weekdays("daily") == list(schedule.DAYS) and schedule.weekdays("Sunday, tue") == ["tue", "sun"]
    with pytest.raises(LlmcError):
        schedule.weekdays("")
    with pytest.raises(LlmcError):
        schedule.clock('08:30"/>')
    assert config.user_path() and os.name


@windows
def test_windows_understands_the_task(ready, work, tmp_path):  # noqa: F811
    """Windows reads the task here, but does not register it."""
    file = tmp_path / "task.xml"
    file.write_text(schedule.task_xml(plan(work, days=["mon", "sun"], times=["08:30", "17:00"])), encoding="utf-8")
    script = (
        "$ErrorActionPreference='Stop'; $s = New-Object -ComObject Schedule.Service; $s.Connect(); $t = $s.NewTask(0); "
        "$t.XmlText = [IO.File]::ReadAllText($env:TASK_FILE); $t.Triggers.Count; $t.Triggers.Item(1).DaysOfWeek; $t.Actions.Item(1).Arguments"
    )
    done = subprocess.run(
        ["powershell", "-NoProfile", "-Command", script],
        env=os.environ | {"TASK_FILE": str(file)}, capture_output=True, text=True, timeout=60,
    )  # fmt: skip
    count, days, arguments = done.stdout.splitlines()
    assert (count, days) == ("2", "3") and "llmc.schedule check" in arguments, done.stderr


# --- pausing, and the page of the GUI --------------------------------------------


@windows
def test_pause_and_resume(run, ready, tasks, shown, monkeypatch):  # noqa: F811
    assert run(*ADD)[0] == 0 and "<Enabled>true</Enabled>" in tasks["llmc agent check"]
    assert run("schedule", "pause", "check")[0] == 0 and "<Enabled>false</Enabled>" in tasks["llmc agent check"]
    assert "paused" in run("schedule")[1]
    monkeypatch.setattr(schedule, "run", lambda *a: pytest.fail("must not run"))
    assert schedule.main(["check"]) == 0 and shown == []
    tasks.clear()  # resuming also repairs
    assert run("schedule", "resume", "check")[0] == 0 and "<Enabled>true</Enabled>" in tasks["llmc agent check"]
    assert not schedule.load("check").paused


@pytest.fixture
def page(ready, tasks, work):  # noqa: F811
    cfg = config.load()
    server = gui.Server(gui.Session(cfg, skills.discover()[0], (), {}, agents.discover()[0]))
    threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
    yield Page(server)
    server.session.planner.close()
    server.shutdown()
    server.server_close()


FORM = {
    "action": "save", "name": "check", "agent": "helper", "task": "Do it.", "times": ["13:00", "08:30"],
    "days": ["fri", "mon"], "allow": ["write_file"], "notify": "always", "model": "",
}  # fmt: skip


def wait_for_run(page):
    end = time.monotonic() + 30
    while page.get("/api/schedules")["schedules"][0]["running"]:
        assert time.monotonic() < end
        time.sleep(0.1)
    return page.get("/api/schedules")["schedules"][0]


@windows
def test_page_makes_and_changes_a_schedule(page, tasks, work):  # noqa: F811
    offer = page.post("/api/schedule-tools", {"agent": "helper"})[1]
    assert offer["free"] == ["look", "read_file"] and offer["folder"] == str(work) and not offer["project"]
    assert [t["name"] for t in offer["blocked"]] == ["save_document", "write_file"] and offer["never"] == []
    assert page.get("/api/schedules")["problem"] is None
    assert page.post("/api/schedule", FORM)[0] == 200
    (shown,) = page.get("/api/schedules")["schedules"]
    assert shown["times"] == ["08:30", "13:00"] and shown["days"] == ["mon", "fri"] and shown["allow"] == ["write_file"]
    assert not shown["missing"] and not shown["paused"] and shown["runs"] == [] and shown["model"] is None
    status, reply = page.post("/api/schedule", FORM)
    assert status == 502 and "already" in reply["error"]
    assert page.post("/api/schedule", {"action": "pause", "name": "check"})[0] == 200
    # A change keeps it paused, and in the folder it was made for
    page.server.session.planner.folder = work.parent
    assert page.post("/api/schedule", FORM | {"replace": True, "allow": [], "notify": "needed"})[0] == 200
    plan = schedule.load("check")
    assert plan.paused and plan.folder == str(work) and plan.allow == [] and plan.notify == "needed"
    assert page.post("/api/schedule", {"action": "resume", "name": "check"})[0] == 200 and not schedule.load("check").paused
    assert page.post("/api/schedule", {"action": "remove", "name": "check"})[0] == 200
    assert page.get("/api/schedules")["schedules"] == [] and tasks == {}


@windows
@pytest.mark.parametrize(
    "change",
    [
        {"name": ""}, {"name": "../x"}, {"agent": "nobody"}, {"task": " "}, {"times": []}, {"times": ["25:00"]}, {"days": []},
        {"days": ["x"]}, {"allow": ["run_command"]}, {"allow": "write_file"}, {"times": [1]}, {"notify": "x"}, {"action": "x"},
    ],
)  # fmt: skip
def test_page_mistakes(page, tasks, change):
    status, reply = page.post("/api/schedule", FORM | change)
    assert status == 502 and reply["error"] and tasks == {} and schedule.everything() == []


@windows
def test_page_tries_a_schedule(page, llm, work):  # noqa: F811
    page.post("/api/schedule", FORM)
    llm.srv.script = [[("save_document", {"path": "r.docx", "content": "x"})], "All fine"]
    assert page.post("/api/schedule", {"action": "run", "name": "check"})[0] == 200
    (last,) = wait_for_run(page)["runs"]
    assert last["status"] == "ok" and last["denied"] == ["save_document"]
    assert page.post("/api/open", {"id": last["chat"]})[0] == 200
    assert page.get("/api/state")["log"][-1]["text"] == "All fine" and page.get("/api/state")["agent"] == "helper"


@windows
def test_page_stops_a_run(page, monkeypatch):
    page.post("/api/schedule", FORM)
    monkeypatch.setattr(schedule, "_command", lambda plan: [sys.executable, "-c", "import time; time.sleep(30)"])
    began = time.monotonic()
    page.post("/api/schedule", {"action": "run", "name": "check"})
    for action in ("run", "remove", "save"):  # not while it runs
        status, reply = page.post("/api/schedule", FORM | {"action": action, "replace": True})
        assert status == 502 and "is running" in reply["error"]
    assert page.post("/api/schedule", {"action": "stop", "name": "check"})[0] == 200
    (last,) = wait_for_run(page)["runs"]
    assert last["status"] == "failed" and "stopped" in last["text"] and time.monotonic() - began < 15


@windows
def test_page_says_why_it_cannot(page, monkeypatch):
    planner = page.server.session.planner
    planner.connection_given = True
    assert "--base-url" in page.get("/api/schedules")["problem"] and page.post("/api/schedule", FORM)[0] == 502
    planner.connection_given = False
    monkeypatch.setattr(planner.cfg, "history", False)
    assert "Saving chats is off" in page.get("/api/schedules")["problem"] and page.post("/api/schedule", FORM)[0] == 502
    for path in ("schedule", "schedule-tools"):
        assert page.raw("POST", f"/api/{path}", FORM, headers={}).status == 401
    assert page.raw("GET", "/api/schedules", headers={}).status == 401 and schedule.everything() == []


@windows
def test_gui_command_knows_how_it_was_started(ready, run, monkeypatch):  # noqa: F811
    given = []
    monkeypatch.setattr(gui, "serve", lambda *args, **more: given.append(args[-1]) or 0)
    assert run("gui")[0] == 0 and run("gui", "--base-url", "http://127.0.0.1:1/v1")[0] == 0
    assert [p.connection_given for p in given] == [False, True]
