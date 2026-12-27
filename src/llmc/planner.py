"""The page of the GUI where scheduled agents are made, tried and paused."""

from __future__ import annotations

import sys
import threading
import time
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING

from . import agents, schedule
from .config import Config
from .errors import LlmcError

if TYPE_CHECKING:
    from .mcp import Hub
    from .skills import Skill

SHOWN = 10  # runs of each schedule
RECHECK = 30  # seconds; asking Windows for each task takes a moment


def _texts(value) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise LlmcError("wrong format")
    return value


class Planner:
    def __init__(
        self, cfg: Config, skills: dict[str, Skill], hub: Hub | None = None, profile: str | None = None, connection_given: bool = False
    ):
        """connection_given: this window uses a connection that a schedule would not know."""
        self.cfg, self.skills, self.hub, self.profile = cfg, skills, hub, profile
        self.folder = Path.cwd()
        self.connection_given = connection_given
        self.lock = threading.Lock()
        self.running: dict[str, tuple[schedule.Watch, threading.Thread]] = {}
        self._tasks: dict[str, tuple[float, bool]] = {}  # when asked, and whether Windows has it

    def problem(self) -> str | None:
        """Why no schedule can be made here."""
        if sys.platform != "win32":
            return "Schedules work only on Windows."
        if self.connection_given:
            return (
                "This window was started with options for the connection, such as --base-url. A schedule takes the "
                "connection from the configuration file, so start llmc gui without them to add or change one."
            )
        if not self.cfg.history:
            return "Saving chats is off, so the answers could not be kept."
        return None

    def _exists(self, name: str) -> bool:
        asked, found = self._tasks.get(name, (0, False))
        if time.monotonic() - asked > RECHECK or not asked:
            found = schedule.exists(name)
            self._tasks[name] = time.monotonic(), found
        return found

    def show(self) -> dict:
        plans = []
        for plan in schedule.everything():
            done = [asdict(r) for r in reversed(schedule.runs(plan.name)[-SHOWN:])]
            state = {"missing": not self._exists(plan.name), "running": plan.name in self.running, "runs": done}
            plans.append(asdict(plan) | state)
        found = agents.discover(self.folder)[0].values()
        return {
            "problem": self.problem(),
            "folder": str(self.folder),
            "keep_days": schedule.KEEP_DAYS,
            "agents": [{"name": a.name, "about": a.description} for a in found],
            "schedules": plans,
        }

    def _place(self, name: str, agent: str) -> tuple[Path, schedule.Schedule | None]:
        """Where a schedule works: a changed one stays in its folder, unless it gets another agent."""
        old = next((s for s in schedule.everything() if s.name == name), None)
        return (Path(old.folder) if old and old.agent == agent else self.folder), old

    def _toolbox(self, folder: Path, agent: str, allow: list[str]):
        crew = agents.discover(folder)[0]
        persona = agents.get(crew, agent)
        return persona, schedule.toolbox(self.cfg, self.skills, crew, persona, folder, allow, self.hub)

    def tools(self, body: dict) -> dict:
        """What an agent can do alone, and what the user can allow."""
        agent = str(body.get("agent") or "")
        folder, _ = self._place(str(body.get("name") or ""), agent)
        persona, box = self._toolbox(folder, agent, [])
        free, blocked = schedule.alone(box, [])
        never = schedule.never(box) & set(blocked)
        about = {name: tool.description for name, tool in box.tools.items()}
        return {
            "free": free,
            "blocked": [{"name": n, "about": about.get(n, "Used by an agent that gets work from this one.")} for n in blocked if n not in never],
            "never": sorted(never),
            "folder": str(box.root),
            "project": persona.source == "project",
        }

    def act(self, body: dict) -> dict:
        action, name = body.get("action"), str(body.get("name") or "")
        if action == "save":
            return self._save(name, body)
        plan = schedule.load(name)
        if action == "run":
            self._start(plan)
        elif action == "stop":
            if found := self.running.get(name):
                found[0].stop()
        elif action in ("pause", "resume"):
            schedule.pause(plan, action == "pause")
        elif action == "remove":
            self._idle(name)
            schedule.remove(name)
        else:
            raise LlmcError("unknown action")
        self._tasks.pop(name, None)
        return {}

    def _idle(self, name: str) -> None:
        if name in self.running:
            raise LlmcError(f"{name} is running", "Stop it first, or wait until it is done.")

    def _save(self, name: str, body: dict) -> dict:
        if problem := self.problem():
            raise LlmcError(problem)
        self._idle(name)
        agent, task, model = (str(body.get(key) or "").strip() for key in ("agent", "task", "model"))
        times, days, allow = (_texts(body.get(key)) for key in ("times", "days", "allow"))
        notify = body.get("notify")
        for value, missing in ((name, "Give it a name."), (agent, "Choose an agent."), (task, "Write what the agent should do."),
                               (times, "Add a time."), (days, "Choose at least one day.")):  # fmt: skip
            if not value:
                raise LlmcError(missing)
        if notify not in schedule.NOTIFY:
            raise LlmcError("wrong format")
        folder, old = self._place(name, agent)
        persona, _ = self._toolbox(folder, agent, allow)
        plan = schedule.Schedule(
            name, persona.name, task, sorted({schedule.clock(t) for t in times}), schedule.weekdays(",".join(days)),
            str(folder), persona.source, allow, model or None, old.profile if old else self.profile, notify,
            bool(old and old.paused),
        )  # fmt: skip
        schedule.add(plan, replace=bool(body.get("replace")))
        self._tasks.pop(name, None)
        key = self.cfg.api_key_env
        note = None
        if schedule.temporary(key):
            note = f"{key} is set only for this window, so the schedule will not find it. Make it a permanent variable of your Windows account."
        return {"note": note}

    def _start(self, plan: schedule.Schedule) -> None:
        watch = schedule.Watch()

        def work() -> None:
            try:
                schedule.run(plan, watch)
            finally:
                with self.lock:
                    self.running.pop(plan.name, None)

        with self.lock:
            self._idle(plan.name)
            thread = threading.Thread(target=work, daemon=True)
            self.running[plan.name] = watch, thread
        thread.start()

    def close(self) -> None:
        """Stop what was started from the page. Runs that Windows started go on."""
        found = list(self.running.values())
        for watch, _ in found:
            watch.stop()
        for _, thread in found:
            thread.join(5)
