"""The example script that writes a daily briefing."""

import importlib.util
import os
import subprocess
import sys
import time
from pathlib import Path
from xml.etree import ElementTree

import pytest
from llmc import store
from test_llmc import isolated, run  # noqa: F401
from test_outlook_server import email, event, fake, mailbox
from test_outlook_server import server as outlook
from test_tools import llm, work  # noqa: F401

ROOT = Path(__file__).parent.parent
SCRIPT = ROOT / "examples" / "briefing" / "briefing.py"
spec = importlib.util.spec_from_file_location("briefing", SCRIPT)
briefing = importlib.util.module_from_spec(spec)
spec.loader.exec_module(briefing)

NOW = time.time()
windows = pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")


@pytest.fixture
def shown(monkeypatch, tmp_path):
    """The windows that would have opened."""
    out = []
    monkeypatch.setattr(briefing, "FOLDER", tmp_path / "briefings")
    monkeypatch.setattr(briefing, "show", lambda title, text, question: out.append(text) or question)
    monkeypatch.setattr(os, "startfile", lambda file: out.append(Path(file)), raising=False)
    monkeypatch.setattr(sys, "argv", ["briefing.py"])
    real = subprocess.Popen

    def popen(command, **kwargs):
        if "llmc.window" in command:
            return out.append(command)
        return real(command, **kwargs)

    monkeypatch.setattr(briefing.subprocess, "Popen", popen)
    return out


@windows
def test_through_llmc(llm, shown, tmp_path, monkeypatch):  # noqa: F811
    """The real script and llmc, with a scripted model and a stand-in for Outlook."""
    start = tmp_path / "start.py"
    box = mailbox([email(1, "Budget by noon"), email(2, "News")], [event(1, "Planning", 0, 9, 10)])
    start.write_text(
        f"import sys\nsys.path.insert(0, {str(Path(outlook.__file__).parent)!r})\nimport outlook_server as s\n"
        f"s.SCRIPT = {fake(tmp_path, box)!r}\ns.main()\n",
        encoding="utf-8",
    )
    settings = tmp_path / "llmc" / "config.toml"
    (settings.parent / "agents").mkdir(parents=True)
    text = (ROOT / "examples" / "agents" / "briefing.md").read_text(encoding="utf-8")
    # A tool that is not on the script's list, as if the user had added it
    agent = text.replace("tools: ", "tools: write_file, ")
    settings.write_text(
        f'base_url = "http://127.0.0.1:{llm.srv.server_port}/v1"\nmodel = "m"\n[mcp.outlook]\n'
        f"command = ['{sys.executable}', '-B', '{start}', '--folder', 'Inbox', '--calendar', 'Calendar']\n"
    )
    monkeypatch.setenv("LLMC_CONFIG", str(settings))
    monkeypatch.setenv("PYTHONPATH", str(ROOT / "src"))
    (settings.parent / "agents" / "briefing.md").write_text(agent, encoding="utf-8")
    llm.srv.script = [
        [("outlook_calendar", {"days": 2}), ("outlook_search", {"folder": "Inbox", "days": 2})],
        [("outlook_read", {"number": 3, "subject": "Budget by noon"})],
        [("write_file", {"path": "x.txt", "content": "x"})],
        "Needs you: 1\n\nDO TODAY\n1. Send the budget größe - Ann, by noon",
    ]
    assert briefing.main() == 0, shown
    results = [m["content"] for m in llm.srv.seen[-1]["messages"] if m["role"] == "tool"]
    assert "Planning" in results[0] and "Budget by noon" in results[1]
    assert "Body of Budget by noon" in results[2]
    assert "Denied" in results[3] and not (briefing.FOLDER / "x.txt").exists()
    message, file = shown
    assert "1 thing needs you today" in message and "Budget" not in message
    # "Yes" opened the saved chat, with the agent and what it read
    assert file[1:-1] == ["-P", "-m", "llmc.window", "--resume"]
    monkeypatch.setattr(store.config, "user_path", lambda: settings)
    chat = store.load(file[-1])
    assert chat.info.title.startswith("Briefing 20") and chat.info.agent == "briefing"
    assert any("Body of Budget by noon" in str(m["content"]) for m in chat.messages)
    (file,) = briefing.FOLDER.glob(f"briefing-*-chat-{chat.info.id}.txt")
    assert file.read_text(encoding="utf-8-sig").startswith("Needs you: 1") and "größe" in file.read_text(encoding="utf-8-sig")


def answer(monkeypatch, out="", err="", code=0):
    done = subprocess.CompletedProcess([], code, out.encode(), err.encode())
    monkeypatch.setattr(briefing.subprocess, "run", lambda *a, **k: done)


@pytest.mark.parametrize(
    ("text", "news", "first"),
    [
        ("I will look at the calendar.\nNeeds you: 0\n\nGOOD TO KNOW", "Nothing needs you", "Needs you: 0"),
        ("Needs you: 9\nNeeds you: 12\nDO TODAY", "12 things need you", "Needs you: 12"),
        ("**Needs you: 2**\n", "2 things need you", "**Needs you: 2**"),
        ("Something else", "is ready. \n", "Something else"),
    ],
)
def test_message(shown, monkeypatch, text, news, first):
    answer(monkeypatch, text)
    assert briefing.main() == 0
    assert news in shown[0] and shown[1].read_text(encoding="utf-8-sig").startswith(first)


def test_failures_are_shown(shown, monkeypatch):
    answer(monkeypatch, err="error: cannot connect to llm.corp.example", code=4)
    assert briefing.main() == 1 and "cannot connect" in shown[0]
    answer(monkeypatch, err="python.exe: No module named llmc", code=1)
    assert briefing.main() == 1 and "not installed in" in shown[1]

    def slow(*args, **kwargs):
        raise subprocess.TimeoutExpired("llmc", 1)

    monkeypatch.setattr(briefing.subprocess, "run", slow)
    assert briefing.main() == 1 and "did not finish" in shown[2]
    assert not list(briefing.FOLDER.glob("*.txt"))


def test_old_briefings_are_deleted(shown, monkeypatch):
    briefing.FOLDER.mkdir()
    for name, days in (("briefing-old.txt", 20), ("briefing-new.txt", 3), ("mine.txt", 99)):
        file = briefing.FOLDER / name
        file.write_text("x")
        os.utime(file, (time.time() - days * 86400,) * 2)
    answer(monkeypatch, "Needs you: 0")
    briefing.main()
    names = {f.name for f in briefing.FOLDER.iterdir()}
    assert "briefing-old.txt" not in names and {"briefing-new.txt", "mine.txt"} <= names


@pytest.mark.parametrize("slow", [False, True])
def test_failed_briefings_leave_no_chat(shown, monkeypatch, tmp_path, slow):
    monkeypatch.setattr(store.config, "user_path", lambda: tmp_path / "c" / "config.toml")
    chat = store.Chat()
    chat.save("s", "m", None)
    said = f"Saved as chat {chat.info.id}\nerror: the server is gone\n"
    answer(monkeypatch, err=said, code=4)
    if slow:

        def run(*args, **kwargs):
            raise subprocess.TimeoutExpired("llmc", 1, stderr=said.encode())

        monkeypatch.setattr(briefing.subprocess, "run", run)
    assert briefing.main() == 1 and "Saved as" not in shown[0]
    assert store.recent() == []


def test_old_chats_are_deleted_too(shown, monkeypatch, tmp_path):
    monkeypatch.setattr(store.config, "user_path", lambda: tmp_path / "c" / "config.toml")
    briefing.FOLDER.mkdir()
    ids = {}
    for name, days in (("old", 20), ("continued", 1), ("other", 20)):
        chat = store.Chat()
        monkeypatch.setattr(store.time, "time", lambda days=days: NOW - days * 86400)
        chat.save("s", "m", None)
        ids[name] = chat.info.id
        if name != "other":  # a chat of the user, not a briefing
            file = briefing.FOLDER / f"briefing-2026-01-01-0830-chat-{chat.info.id}.txt"
            file.write_text("x")
            os.utime(file, (NOW - 20 * 86400,) * 2)
    monkeypatch.setattr(store.time, "time", lambda: NOW)
    answer(monkeypatch, "Needs you: 0")
    assert briefing.main() == 0
    assert {i.id for i in store.recent()} == {ids["continued"], ids["other"]}


def test_schedule(monkeypatch, capsys):
    """What Windows would be asked to do. Nothing is added to its Task Scheduler here."""
    asked = []

    def schtasks(*args):
        asked.append(args)
        if "/XML" in args:
            asked.append(Path(args[-1]).read_text(encoding="utf-16"))

    monkeypatch.setattr(briefing, "schtasks", schtasks)
    monkeypatch.setattr(sys, "argv", ["briefing.py", "--schedule", "8:30", "13:00"])
    assert briefing.main() == 0 and "08:30, 13:00" in capsys.readouterr().out
    task = ElementTree.fromstring(asked[1].split("?>", 1)[1])
    ns = "{http://schemas.microsoft.com/windows/2004/02/mit/task}"
    starts = [e.text[-9:] for e in task.iter(f"{ns}StartBoundary")]
    assert starts == ["T08:30:00", "T13:00:00"]
    assert task.find(f".//{ns}RunLevel").text == "LeastPrivilege"
    assert task.find(f".//{ns}Arguments").text == f'"{SCRIPT.resolve()}"'
    assert Path(task.find(f".//{ns}Command").text).is_file()
    monkeypatch.setattr(sys, "argv", ["briefing.py", "--unschedule"])
    assert briefing.main() == 0 and asked[-1] == ("/Delete", "/F", "/TN", briefing.TASK)


@pytest.mark.parametrize("bad", ["8.30", "25:00", "soon", '08:30"/>'])
def test_bad_times(monkeypatch, bad):
    monkeypatch.setattr(sys, "argv", ["briefing.py", "--schedule", bad])
    monkeypatch.setattr(briefing, "schtasks", lambda *a: pytest.fail("must not get here"))
    with pytest.raises(SystemExit):
        briefing.main()


def test_agent_can_only_read():
    text = (ROOT / "examples" / "agents" / "briefing.md").read_text(encoding="utf-8")
    listed = text.split("tools: ")[1].split("\n")[0].split(", ")
    assert listed == [f"outlook_{name}" for name in briefing.ALLOWED]
    assert set(briefing.ALLOWED) <= set(outlook.TOOLS)
