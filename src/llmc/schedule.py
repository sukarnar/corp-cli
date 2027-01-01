"""Agents that run at fixed times, with the Windows Task Scheduler.

Nobody is there to approve anything. So a schedule names the tools that may run
without asking; llmc refuses the others, and says afterwards which it refused.
Each schedule is a file in schedules/, next to the user's configuration file.
Windows starts this module with pythonw, which has no console.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING
from xml.sax.saxutils import escape

from . import agents, checklist, config, store
from .errors import ConfigError, LlmcError
from .process import kill_tree
from .tools import Toolbox

if TYPE_CHECKING:
    from .mcp import Hub
    from .skills import Skill

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
NOTIFY = ("always", "needed", "never")
KEEP_DAYS = 14
MINUTES = 30  # for one run
MAX_TASK = 8000  # characters; a command line on Windows has a limit
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
SAVED = re.compile(r"^Saved as chat ([0-9a-f]{8})\s*$", re.M)
DENIED = re.compile(r"^\s*(?:\S+: )?\[denied\] Denied: (\S+) needs approval", re.M)
QUIET = "Nothing to report"
ONLY_IF = f"\n\nIf there is nothing the user needs to know or do, end with this line and write nothing else: {QUIET}"

TASK_XML = """<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>Runs an agent of llmc. Change it with: llmc schedule</Description></RegistrationInfo>
  <Triggers>{triggers}</Triggers>
  <Principals><Principal id="Author"><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>
  <Settings>
    <MultipleInstancesPolicy>StopExisting</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <Enabled>{enabled}</Enabled>
    <StartWhenAvailable>true</StartWhenAvailable>
    <ExecutionTimeLimit>PT12H</ExecutionTimeLimit>
  </Settings>
  <Actions Context="Author"><Exec><Command>{program}</Command><Arguments>{arguments}</Arguments></Exec></Actions>
</Task>"""
TRIGGER = """<CalendarTrigger><StartBoundary>{day}T{time}:00</StartBoundary><ScheduleByWeek><WeeksInterval>1</WeeksInterval>
<DaysOfWeek>{days}</DaysOfWeek></ScheduleByWeek></CalendarTrigger>"""


@dataclass
class Schedule:
    name: str
    agent: str
    task: str
    times: list[str]
    days: list[str]
    folder: str  # where it runs
    source: str  # of the agent: another one with the same name must not take its place
    allow: list[str] = field(default_factory=list)
    model: str | None = None
    profile: str | None = None
    notify: str = "always"
    paused: bool = False


@dataclass
class Run:
    """What came of it."""

    time: float
    status: str  # "ok", "nothing" to report, or "failed"
    text: str = ""  # the answer; in the saved list only the reason of a failure
    chat: str = ""
    denied: list[str] = field(default_factory=list)


# --- the files ----------------------------------------------------------------


def _path(name: str, kind: str = "json") -> Path:
    if not store.PROMPT_NAME.fullmatch(name):
        raise LlmcError(f"{name!r} is not a usable name", "Use letters, digits, - and _.")
    return store.folder("schedules") / f"{name}.{kind}"


def load(name: str) -> Schedule:
    path = _path(name)
    try:
        return Schedule(**json.loads(path.read_text("utf-8")))
    except FileNotFoundError:
        known = ", ".join(s.name for s in everything()) or "(none)"
        raise LlmcError(f"there is no schedule {name!r}", f"Available: {known}") from None
    except (OSError, ValueError, TypeError) as e:
        raise LlmcError(f"cannot read {path}: {e}") from None


def everything() -> list[Schedule]:
    found = []
    for path in sorted(store.folder("schedules").glob("*.json")):
        with contextlib.suppress(LlmcError):
            found.append(load(path.stem))
    return found


def runs(name: str) -> list[Run]:
    """The latest runs, the newest last."""
    try:
        return [Run(**item) for item in json.loads(_path(name, "runs").read_text("utf-8"))]
    except (OSError, ValueError, TypeError):
        return []


def _remember(name: str, run: Run) -> None:
    """Add a run to the list, and delete old ones with their chats."""
    before = time.time() - KEEP_DAYS * 86400
    kept = []
    for old in runs(name):
        if old.time >= before:
            kept.append(old)
        else:
            _forget(old.chat, before)
    short = Run(run.time, run.status, run.text if run.status == "failed" else "", run.chat, run.denied)
    store._write(_path(name, "runs"), json.dumps([asdict(r) for r in [*kept, short]]))


def _forget(chat: str, before: float = float("inf")) -> None:
    """Delete the chat of a run, unless the user has continued it since."""
    with contextlib.suppress(LlmcError):  # the user deleted it already
        if chat and store.load(chat).info.updated < before:
            store.delete(chat)


# --- the Windows Task Scheduler -------------------------------------------------


def clock(text: str) -> str:
    try:
        return f"{datetime.strptime(text, '%H:%M'):%H:%M}"
    except ValueError:
        raise LlmcError(f"{text!r} is not a time such as 08:30") from None


def weekdays(text: str) -> list[str]:
    """ "workdays", "daily", or days such as "mon,thu"."""
    if text in ("workdays", "daily"):
        return list(DAYS[:5] if text == "workdays" else DAYS)
    chosen = [part.strip().lower()[:3] for part in text.split(",")]
    if not set(chosen) <= set(DAYS):
        raise LlmcError(f"{text!r} are not days", "Use workdays, daily, or a list such as mon,wed,fri.")
    return [day for day in DAYS if day in chosen]


def task_name(name: str) -> str:
    return f"llmc agent {name}"  # not "llmc briefing", which belongs to the briefing script


def _program() -> Path:
    python = Path(sys.executable).with_name("pythonw.exe")
    if not python.is_file():
        raise LlmcError(f"{python} does not exist, so Windows could not start llmc")
    return python


def task_xml(plan: Schedule) -> str:
    names = "".join(f"<{NAMES[DAYS.index(day)]}/>" for day in plan.days)
    today = f"{datetime.now():%Y-%m-%d}"
    # -P: a file in some folder must not replace a part of llmc
    arguments = ["-P", "-m", "llmc.schedule", plan.name]
    if os.environ.get("LLMC_CONFIG"):
        arguments.append(str(config.user_path().absolute()))
    return TASK_XML.format(
        enabled=str(not plan.paused).lower(),
        triggers="".join(TRIGGER.format(day=today, time=t, days=names) for t in plan.times),
        program=escape(str(_program())),
        arguments=escape(subprocess.list2cmdline(arguments)),
    )


def _schtasks(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["schtasks", *args], capture_output=True, text=True, errors="replace", creationflags=NO_WINDOW)


def _refused(done: subprocess.CompletedProcess) -> LlmcError:
    return LlmcError(f"Windows refused: {(done.stderr or done.stdout).strip()}", "IT may have turned off the Task Scheduler.")


def only_windows() -> None:
    if sys.platform != "win32":
        raise LlmcError("schedules work only on Windows", "Elsewhere, run llmc ask --agent NAME from cron.")


def exists(name: str) -> bool:
    return sys.platform == "win32" and _schtasks("/Query", "/TN", task_name(name)).returncode == 0


def add(plan: Schedule, replace: bool = False) -> None:
    only_windows()
    path = _path(plan.name)
    if path.exists() and not replace:
        raise LlmcError(f"there is already a schedule {plan.name!r}", "Use --replace, or another name.")
    if len(plan.task) > MAX_TASK:
        raise LlmcError(f"the task is longer than {MAX_TASK} characters", "Put the instructions into the agent's file.")
    with tempfile.TemporaryDirectory() as folder:
        file = Path(folder, "task.xml")
        file.write_text(task_xml(plan), encoding="utf-16")
        done = _schtasks("/Create", "/F", "/TN", task_name(plan.name), "/XML", str(file))
    if done.returncode:
        raise _refused(done)
    try:
        store._write(path, json.dumps(asdict(plan), indent=2))
    except OSError as e:
        _schtasks("/Delete", "/F", "/TN", task_name(plan.name))
        raise LlmcError(f"cannot write {path}: {e.strerror or e}") from None


def pause(plan: Schedule, on: bool) -> None:
    """Also makes the task anew, if it is missing."""
    before, plan.paused = plan.paused, on
    try:
        add(plan, replace=True)
    except LlmcError:
        plan.paused = before
        raise


def remove(name: str) -> None:
    """Chats of earlier runs stay."""
    path = _path(name)
    if not path.exists():
        load(name)  # says which there are
    if exists(name):
        done = _schtasks("/Delete", "/F", "/TN", task_name(name))
        if done.returncode:
            raise _refused(done)
    path.unlink(missing_ok=True)
    _path(name, "runs").unlink(missing_ok=True)


def temporary(variable: str) -> bool:
    """Whether a variable is set only in this window, so that a schedule would not see it."""
    if sys.platform != "win32" or not os.environ.get(variable):
        return False
    import winreg

    places = (
        (winreg.HKEY_CURRENT_USER, "Environment"),
        (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
    )
    for root, key in places:
        with contextlib.suppress(OSError), winreg.OpenKey(root, key) as opened:
            winreg.QueryValueEx(opened, variable)
            return False
    return True


# --- what it may do ---------------------------------------------------------------


def toolbox(
    cfg: config.Config, skills: dict[str, Skill], crew: dict[str, agents.Agent], persona: agents.Agent,
    folder: Path, allow: list[str], hub: Hub | None,
) -> Toolbox:  # fmt: skip
    """The tools the agent will have. Fails if the schedule cannot work this way."""
    if not cfg.history:
        raise ConfigError("the answers could not be kept, because saving chats is off")
    others = {name: a for name, a in crew.items() if name != persona.name}
    box = Toolbox(
        cfg, skills, tuple(allow), only=persona.tools, crew=others, hub=hub, folder=persona.folder or folder, owner=persona.name
    )
    for name in allow:
        if name in never(box):
            raise ConfigError(f"{name} needs your approval every time, so a schedule cannot use it")
    return box


def never(box: Toolbox) -> set[str]:
    """Tools that need a person each time."""
    offered = box.hub.offered() if box.hub else []
    return {shown for shown, server, tool in offered if server.every_time(tool)}


def alone(box: Toolbox, allow: list[str]) -> tuple[list[str], list[str]]:
    """The tools of an agent that run while nobody is there, and those that llmc refuses."""
    names = set(box.tools) - {checklist.TOOL}  # which only shows something
    if "run_agent" in names:  # and those of the agents it can give work to
        names |= {t for a in box.crew.values() for t in a.tools if t != "run_agent"} - set(box.cfg.disabled_tools)
    trusted = {shown for shown, server, tool in box.hub.offered() if server.trusts(tool)} if box.hub else set()
    trusted |= {name for name, spec in box.cfg.custom_tools.items() if not spec["ask"]}
    trusted |= {"read_file", "list_files", "search_files", "search_documents", "load_skill", "run_agent"}
    free = names & (trusted | set(allow))
    return sorted(free), sorted(names - free)


# --- one run --------------------------------------------------------------------


def _command(plan: Schedule) -> list[str]:
    now = datetime.now()
    python = Path(sys.executable)
    if python.stem.lower() == "pythonw":
        python = python.with_name("python.exe")
    command = [str(python), "-P", "-m", "llmc", "ask", "--agent", plan.agent]
    command += ["--save-as", f"{plan.name} {now:%Y-%m-%d %H:%M}"]
    for tool in plan.allow:
        command += ["--allow", tool]
    if plan.model:
        command += ["--model", plan.model]
    if plan.profile:
        command += ["--profile", plan.profile]
    ending = ONLY_IF if plan.notify == "needed" else ""
    return [*command, f"It is {now:%A, %Y-%m-%d, %H:%M}. Nobody is there to answer questions. {plan.task}{ending}"]


class Watch:
    """Lets another thread stop a run."""

    def __init__(self) -> None:
        self.proc: subprocess.Popen | None = None
        self.stopped = False

    def stop(self) -> None:
        self.stopped = True
        if self.proc:
            kill_tree(self.proc)


def _check_agent(plan: Schedule) -> None:
    if not Path(plan.folder).is_dir():
        raise LlmcError(f"the folder {plan.folder} does not exist")
    found = agents.get(agents.discover(Path(plan.folder))[0], plan.agent)
    if found.source != plan.source:
        raise LlmcError(
            f"the agent {plan.agent} is now another one: it came from {plan.source!r}, now from {found.source!r}",
            "If that is right, add the schedule again with --replace.",
        )


def run(plan: Schedule, watch: Watch | None = None) -> Run:
    """Let the agent work. A failure is a result too."""
    began = time.time()
    try:
        _check_agent(plan)
        result = _run(plan, began, watch or Watch())
    except (LlmcError, OSError) as e:
        result = Run(began, "failed", "\n".join(filter(None, (str(e), getattr(e, "hint", None)))))
    with contextlib.suppress(OSError):
        _remember(plan.name, result)
    return result


def _run(plan: Schedule, began: float, watch: Watch) -> Run:
    proc = subprocess.Popen(
        _command(plan),
        cwd=plan.folder,
        stdin=subprocess.PIPE,  # empty: nobody is there. Windows takes DEVNULL for a terminal
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=os.environ | {"PYTHONUTF8": "1"},
        creationflags=NO_WINDOW,
        start_new_session=sys.platform != "win32",
    )
    watch.proc = proc
    if watch.stopped:  # before there was a program to stop
        kill_tree(proc)
    late = False
    try:
        out, err = proc.communicate(b"", timeout=MINUTES * 60)
    except subprocess.TimeoutExpired:
        late = True
        kill_tree(proc)  # with the MCP servers
        out, err = proc.communicate()
    except BaseException:  # Ctrl+C must not leave it running
        kill_tree(proc)
        raise
    text, said = (part.decode("utf-8", "replace").replace("\r\n", "\n").strip() for part in (out, err))
    found = SAVED.search(said)
    chat = found[1] if found else ""
    denied = sorted(set(DENIED.findall(said)))
    if watch.stopped:
        _forget(chat)
        return Run(began, "failed", "You stopped it.", denied=denied)
    if late or proc.returncode or not text:
        _forget(chat)
        reason = f"The agent did not finish within {MINUTES} minutes." if late else SAVED.sub("", said).strip()[-600:]
        return Run(began, "failed", reason or "The agent gave no answer.", denied=denied)
    last = text.splitlines()[-1].strip(" \t*_.#>`").lower()
    if plan.notify == "needed" and last == QUIET.lower() and not denied:
        _forget(chat)
        return Run(began, "nothing", text)
    return Run(began, "ok", text, chat, denied)


def _message(title: str, text: str, question: bool) -> bool:
    """A small window in front of the others. It does not show the answer: others may see the screen."""
    if sys.platform != "win32":
        print(f"{title}: {text}")
        return False
    import ctypes

    # Yes and No or only OK; information or warning; in front
    flags = (0x4 | 0x40 if question else 0x30) | 0x10000 | 0x40000
    return ctypes.windll.user32.MessageBoxW(None, text, title, flags) == 6


def refused(denied: list[str]) -> str:
    return f"Not allowed, because nobody was there to approve it: {', '.join(denied)}."


def main(argv: list[str] | None = None) -> int:
    """What Windows starts."""
    name, *settings = sys.argv[1:] if argv is None else argv
    if settings:
        os.environ["LLMC_CONFIG"] = settings[0]
    title = f"llmc: {name}"
    try:
        plan = load(name)
    except LlmcError as e:
        _message(title, f"The schedule cannot run.\n\n{e}", False)
        return 1
    if plan.paused:
        return 0
    result = run(plan)
    if result.status == "failed":  # always shown: silence would look like good news
        _message(title, f"The agent {plan.agent} did not finish.\n\n{result.text}", False)
        return 1
    if result.status == "nothing" or plan.notify == "never":
        return 0
    more = f"\n\n{refused(result.denied)}" if result.denied else ""
    if not result.chat:
        _message(title, f"The agent {plan.agent} is done, but the answer was not saved, because saving chats is off.", False)
        return 1
    if _message(title, f"The agent {plan.agent} is done.{more}\n\nOpen the answer now?", True):
        options = ["--resume", result.chat, *(["--profile", plan.profile] if plan.profile else [])]
        subprocess.Popen([str(_program()), "-P", "-m", "llmc.window", *options], cwd=plan.folder)
    return 0


if __name__ == "__main__":
    sys.exit(main())
