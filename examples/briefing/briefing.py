"""Has llmc write a briefing from your emails and calendar, and tells you when it is ready.

    python briefing.py                          once, now
    python briefing.py --schedule 08:30 13:00   from Monday to Friday at these times
    python briefing.py --unschedule             stop that

It runs the agent "briefing" while nobody is there to approve anything. So it
allows the five tools below by name, which can only read. llmc refuses the rest.
"""

import argparse
import ctypes
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from xml.sax.saxutils import escape

AGENT = "briefing"
ALLOWED = ["folders", "search", "read", "calendar", "read_event"]  # of the MCP server "outlook"
FOLDER = Path.home() / ".llmc" / "briefings"
KEEP_DAYS = 14
MINUTES = 10
TASK = "llmc briefing"
SAVED = re.compile(r"^Saved as chat ([0-9a-f]{8})\s*$", re.M)
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

TASK_XML = """<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>Writes a briefing from Outlook with llmc</Description></RegistrationInfo>
  <Triggers>{triggers}</Triggers>
  <Principals><Principal id="Author"><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>
  <Settings>
    <MultipleInstancesPolicy>StopExisting</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <ExecutionTimeLimit>PT12H</ExecutionTimeLimit>
  </Settings>
  <Actions Context="Author"><Exec><Command>{program}</Command><Arguments>{arguments}</Arguments></Exec></Actions>
</Task>"""
TRIGGER = """<CalendarTrigger><StartBoundary>{day}T{time}:00</StartBoundary><ScheduleByWeek><WeeksInterval>1</WeeksInterval>
<DaysOfWeek><Monday/><Tuesday/><Wednesday/><Thursday/><Friday/></DaysOfWeek></ScheduleByWeek></CalendarTrigger>"""


class Failed(Exception):
    pass


def python(name: str) -> str:
    """python.exe, or pythonw.exe: the same without a console, and so without output."""
    here = Path(sys.executable)
    other = here.with_name(f"{name}.exe")
    return str(other if other.is_file() else here)


def write_briefing() -> tuple[str, str]:
    """Run the agent. Returns the text from its line "Needs you" on, and the ID of the chat."""
    now = datetime.now()
    command = [python("python"), "-m", "llmc", "ask", "--agent", AGENT]
    command += ["--save-as", f"Briefing {now:%Y-%m-%d %H:%M}"]
    for tool in ALLOWED:
        command += ["--allow", f"outlook_{tool}"]
    command.append(f"It is {now:%A, %Y-%m-%d, %H:%M}. Write my briefing.")
    try:
        done = subprocess.run(
            command,
            cwd=FOLDER,  # not in a project, whose files could change what llmc does
            input=b"",  # nobody is there; Windows takes DEVNULL for a terminal
            capture_output=True,
            timeout=MINUTES * 60,
            env=os.environ | {"PYTHONUTF8": "1"},
            creationflags=NO_WINDOW,
        )
    except subprocess.TimeoutExpired as e:
        saved_chat((e.stderr or b"").decode("utf-8", "replace"), delete=True)
        raise Failed(f"The model did not finish within {MINUTES} minutes.") from None
    text = done.stdout.decode("utf-8", "replace").strip()
    said = done.stderr.decode("utf-8", "replace").strip()
    chat = saved_chat(said, delete=bool(done.returncode or not text))
    if done.returncode or not text:
        said = SAVED.sub("", said).strip()
        if "No module named llmc" in said:
            said = f"llmc is not installed in {sys.executable}. Start this script with the Python that has it."
        raise Failed(said[-600:] or "llmc gave no answer.")
    # Before it, the model may have written what it was about to look up.
    starts = [m.start() for m in re.finditer(r"^\W*Needs you\W", text, re.M | re.I)]
    return text[starts[-1] :] if starts else text, chat


def count(text: str) -> int | None:
    found = re.match(r"\W*Needs you\W+(\d{1,3})\b", text, re.I)
    return int(found[1]) if found else None


def saved_chat(said: str, delete: bool) -> str:
    """The ID that llmc printed; none if saving chats is off. A failed briefing is not kept."""
    found = SAVED.search(said)
    if found and delete:
        forget_chat(found[1], float("inf"))
    return found[1] if found else ""


def forget_chat(chat: str, before: float) -> None:
    """Delete the chat of an old briefing, unless the user has continued it since."""
    from llmc import store
    from llmc.errors import LlmcError

    try:
        if store.load(chat).info.updated < before:
            store.delete(chat)
    except LlmcError:  # the user deleted it already
        pass


def save(text: str, chat: str) -> Path:
    before = time.time() - KEEP_DAYS * 86400
    for old in FOLDER.glob("briefing-*.txt"):
        if old.stat().st_mtime < before:
            if found := re.search(r"-chat-([0-9a-f]{8})$", old.stem):
                forget_chat(found[1], before)
            old.unlink(missing_ok=True)
    ending = f"-chat-{chat}" if chat else ""
    file = FOLDER / f"briefing-{datetime.now():%Y-%m-%d-%H%M}{ending}.txt"
    file.write_text(text + "\n", encoding="utf-8-sig")
    return file


def show(title: str, text: str, question: bool) -> bool:
    """A small window in front of the others. It names no emails: others may see the screen."""
    if sys.platform != "win32":
        print(f"{title}: {text}")
        return False
    # Yes and No or only OK; information or warning; in front
    flags = (0x4 | 0x40 if question else 0x30) | 0x10000 | 0x40000
    return ctypes.windll.user32.MessageBoxW(None, text, title, flags) == 6


def once() -> int:
    FOLDER.mkdir(parents=True, exist_ok=True)
    try:
        text, chat = write_briefing()
    except Failed as e:
        show("llmc briefing", f"There is no briefing this time.\n\n{e}", False)
        return 1
    file = save(text, chat)
    number = count(text)
    news = {None: "", 0: "Nothing needs you today.", 1: "1 thing needs you today."}
    news = news.get(number, f"{number} things need you today.")
    if show("llmc briefing", f"Your briefing is ready. {news}\n\nOpen it now?", True):
        if chat:  # in the window of llmc gui, to ask questions about it
            subprocess.Popen([python("pythonw"), "-P", "-m", "llmc.window", "--resume", chat], cwd=FOLDER)
        else:
            os.startfile(file)
    return 0


def task_xml(times: list[str]) -> str:
    triggers = "".join(TRIGGER.format(day=f"{datetime.now():%Y-%m-%d}", time=t) for t in times)
    return TASK_XML.format(
        triggers=triggers,
        program=escape(python("pythonw")),
        arguments=escape(f'"{Path(__file__).resolve()}"'),
    )


def schtasks(*args: str) -> None:
    done = subprocess.run(["schtasks", *args], capture_output=True, text=True, errors="replace")
    if done.returncode:
        sys.exit(f"Windows refused: {(done.stderr or done.stdout).strip()}")


def clock(text: str) -> str:
    try:
        return f"{datetime.strptime(text, '%H:%M'):%H:%M}"
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a time such as 08:30") from None


def main() -> int:
    parser = argparse.ArgumentParser(description="Writes a briefing from Outlook with llmc")
    what = parser.add_mutually_exclusive_group()
    what.add_argument("--schedule", nargs="+", type=clock, metavar="HH:MM", help="run at these times on workdays")
    what.add_argument("--unschedule", action="store_true", help="remove the schedule")
    args = parser.parse_args()
    if args.schedule:
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder, "task.xml")
            file.write_text(task_xml(args.schedule), encoding="utf-16")
            schtasks("/Create", "/F", "/TN", TASK, "/XML", str(file))
        print(f"From Monday to Friday at {', '.join(args.schedule)}, while you are signed in to Windows.")
        return 0
    if args.unschedule:
        schtasks("/Delete", "/F", "/TN", TASK)
        print("Removed.")
        return 0
    return once()


if __name__ == "__main__":
    sys.exit(main())
