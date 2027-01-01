"""The page of the GUI where agents are seen, made and changed.

An agent stays a Markdown file that can also be edited by hand. So saving changes
only the lines that differ: "llmc add --update" can then still merge a new version.
The page can only touch files it lists itself, never a path that a request names.
"""

from __future__ import annotations

import hashlib
import os
import re
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from . import agents, checklist, checks, config, installer, schedule, skills, store
from .errors import LlmcError
from .text import read_text
from .tools import Toolbox

if TYPE_CHECKING:
    from .gui import Session

TOOL = re.compile(r"[A-Za-z0-9_-]{1,64}")
KEYS = ("description", "tools", "model", "folder")


# --- the text of a file -----------------------------------------------------------


def _split(text: str) -> tuple[list[str], str]:
    """The lines of the header, without the --- lines, and everything after it."""
    lines = text.split("\n")
    end = next(i for i, line in enumerate(lines[1:], 1) if line.strip() == "---")
    return lines[1:end], "\n".join(lines[end + 1 :])


def _line(key: str, value: str) -> str:
    # In quotes if the text would be read as something else, such as quotes around it.
    if skills.parse(f"---\n{key}: {value}\n---")[0].get(key) != value:
        value = f'"{value}"'
    return f"{key}: {value}".rstrip()


def _set(header: list[str], key: str, value: str | None) -> list[str]:
    """Replace, add or (None) remove a line, with those that continue it."""
    start = next((i for i, line in enumerate(header) if line.partition(":")[0].strip() == key and line[:1] not in " \t#"), None)
    new = [] if value is None else [_line(key, value)]
    if start is None:
        return header + new
    end = start + 1
    while end < len(header) and header[end][:1] in (" ", "\t"):
        end += 1
    return header[:start] + new + header[end:]


def rewrite(old: str | None, name: str, wanted: dict) -> str:
    """The text of an agent file with these settings: description, tools, model, folder and body."""
    text = old if old is not None else "---\n---\n"
    header, rest = _split(text)
    fields, body = skills.parse(text)
    if wanted["body"] != body:
        rest = wanted["body"] + "\n"
    had = agents.tool_names(fields)
    if old is None or set(wanted["tools"]) != set(had):
        tools = [t for t in had if t in wanted["tools"]] if old is not None else []
        tools += [t for t in wanted["tools"] if t not in tools]
        wanted = wanted | {"tools": ", ".join(tools)}
    else:
        wanted = {key: value for key, value in wanted.items() if key != "tools"}
    for key in KEYS:
        if key in wanted and wanted[key] != fields.get(key):
            header = _set(header, key, wanted[key])
    return "\n".join(["---", *header, "---", rest])


def stamp(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _names(body: dict) -> list[str]:
    names = body.get("names")
    if not isinstance(names, list) or not names or not all(isinstance(n, str) for n in names):
        raise LlmcError("wrong format")
    return names


def _tested(name: str) -> str:
    """What is known about the tests of an agent, in a few words."""
    if name not in checks.available():
        return ""
    try:
        path, tests = checks.load(name)
    except LlmcError:
        return "The file with its tests has a mistake"
    known = checks.past(name, path)
    last = [known[test.name] for test in tests if test.name in known]
    count = f"{len(tests)} test{'s' if len(tests) > 1 else ''}"
    if not last:
        return f"{count}, not run yet"
    failed = sum(p.passed < p.tries for p in last)
    return f"{count}, {f'{failed} failed' if failed else 'passed' if len(last) == len(tests) else f'{len(last)} passed'} last time"


# --- the page -----------------------------------------------------------------------


class Editor:
    def __init__(self, session: Session):
        self.session = session
        self.start = Path.cwd()

    def _toolbox(self, persona: agents.Agent, crew: dict[str, agents.Agent]) -> Toolbox:
        s = self.session
        others = {name: a for name, a in crew.items() if name != persona.name}
        return Toolbox(s.cfg, s.skills, only=persona.tools, crew=others, hub=s.hub, folder=persona.folder, owner=persona.name)

    def show(self) -> dict:
        found = agents.everything(self.start)
        crew = {name: item for _, _, name, item in found if isinstance(item, agents.Agent)}  # the later one wins
        plans: dict[str, list[str]] = {}
        for plan in schedule.everything():
            plans.setdefault(plan.agent, []).append(plan.name)
        entries = [self._entry(*one, crew, plans) for one in found]
        entries.sort(key=lambda e: (e["name"], not e["used"]))
        return {
            "agents": entries,
            "tools": self._tools(),
            "folder": str(self.start),
            "place": str(store.folder("agents")),
            "current": self.session.agent.name if self.session.agent else None,
        }

    def _entry(self, source: str, path: Path, name: str, item, crew: dict, plans: dict) -> dict:
        entry = {
            "name": name, "source": source, "path": str(path), "about": "", "tools": [], "model": "", "folder": "", "works_in": "",
            "body": "", "stamp": "", "used": False, "replaced_by": "", "problem": "", "schedules": [],
            "tests": "", "ready_made": source == "user" and name in installer.AGENTS and path == installer.home() / "agents" / f"{name}.md",
            "editable": source != "managed" and isinstance(item, agents.Agent),
        }  # fmt: skip
        if not isinstance(item, agents.Agent):
            return entry | {"problem": item}
        try:
            data = path.read_bytes()
            fields, body = skills.parse(read_text(data, str(path)))
        except (OSError, ValueError, LlmcError) as e:
            return entry | {"problem": str(e), "editable": False}
        entry |= {
            "about": item.description, "tools": list(item.tools), "model": item.model or "", "folder": fields.get("folder", ""),
            "works_in": str(item.folder or self.start), "body": body, "stamp": stamp(data), "used": crew[name] is item,
        }  # fmt: skip
        if not entry["used"]:
            return entry | {"replaced_by": crew[name].source}
        entry |= {"schedules": plans.get(name, []), "tests": _tested(name)}
        try:
            self._toolbox(item, crew)
        except LlmcError as e:
            known = self.session.boxes[None].known
            servers = tuple(f"{server}_" for server in self.session.cfg.mcp_servers)
            missing = [t for t in item.tools if t not in known and not (servers and t.startswith(servers))]
            entry["problem"] = str(e) if not missing else (
                f"it needs {', '.join(missing)}. Set this up in config.toml, then choose Restart connections under Settings"
                + (". Choose Set up to see what to add" if entry["ready_made"] else ", or untick it under Edit")
            )
        return entry

    def _tools(self) -> list[dict]:
        """Every tool an agent could get here, and whether it asks first."""
        box = self.session.boxes[None]
        free = set(schedule.alone(box, [])[0])
        never = schedule.never(box)
        groups = {shown: server.name for shown, server, _ in box.hub.offered()} if box.hub else {}
        return [
            {
                "name": name,
                "about": tool.description,
                "asks": "every time" if name in never else "no" if name in free else "yes",
                "group": f"Server {groups[name]}" if name in groups else "Your own" if name in box.cfg.custom_tools else "Built in",
            }
            for name, tool in box.tools.items()
            if name != checklist.TOOL  # every agent has it
        ]

    def act(self, body: dict) -> dict:
        action = body.get("action")
        if action == "reload":  # files may have changed since llmc was started
            return {"changed": self.session.refresh()}
        if action == "ready":
            return {"agents": [{"name": n, "state": state, "about": about} for n, state, about in installer.status()]}
        if action == "setup":
            return self._missing(_names(body))
        done = {}
        with self.session.idle():
            if action == "install":
                done = self._install(body)
            elif action == "save":
                self._save(body)
            elif action == "remove":
                path = self._find(body)[1]
                change(lambda: os.replace(path, free(path)), path)
            else:
                raise LlmcError("unknown action")
        self.session.refresh()
        return done

    def _install(self, body: dict) -> dict:
        names = installer.installed() if body.get("all") else _names(body)
        if body.get("replace") and len(names) != 1:
            raise LlmcError("wrong format")
        results = installer.install(names, bool(body.get("replace")))
        files = [{"path": str(r.path), "state": r.state, "backup": r.backup.name if r.backup else ""} for r in results if r.state != "same"]
        try:
            return {"files": files} | self._missing(names)
        except LlmcError as e:  # the files are there all the same
            return {"files": files, "sections": [], "steps": [], "config": str(config.user_path()), "problem": str(e)}

    @staticmethod
    def _missing(names: list[str]) -> dict:
        sections, steps = installer.missing(names)
        return {"sections": sections, "steps": steps, "config": str(config.user_path()), "problem": ""}

    def _find(self, body: dict) -> tuple[str, Path, agents.Agent]:
        """The listed file that a request means, if nobody changed it meanwhile."""
        for source, path, _, item in agents.everything(self.start):
            if str(path) == body.get("path") and source != "managed" and isinstance(item, agents.Agent):
                if stamp(path.read_bytes()) != body.get("stamp"):
                    raise LlmcError(f"{path.name} was changed meanwhile", "Close the form and open it again to see the new text.")
                return source, path, item
        raise LlmcError("this agent file no longer exists or cannot be changed here")

    def _save(self, body: dict) -> None:
        texts = {key: str(body.get(key) or "").strip() for key in ("name", "description", "model", "folder", "body")}
        tools = body.get("tools")
        if not isinstance(tools, list) or not all(isinstance(t, str) and TOOL.fullmatch(t) for t in tools):
            raise LlmcError("wrong format")
        texts |= {key: " ".join(texts[key].split()) for key in ("description", "model")}
        texts["body"] = "\n".join(texts["body"].splitlines())
        for key, missing in (("name", "Give it a name."), ("description", "Describe in one sentence what it does."),
                             ("body", "Write the instructions.")):  # fmt: skip
            if not texts[key]:
                raise LlmcError(missing)
        if "\n" in texts["folder"] or "\r" in texts["folder"]:
            raise LlmcError("the folder must be one line")
        name, old, raw = texts["name"], None, b""
        if body.get("path"):
            source, path, item = self._find(body)
            name, raw = item.name, path.read_bytes()
            old = read_text(raw, str(path)).replace("\r\n", "\n")
        else:
            if not skills.NAME.fullmatch(name):
                raise LlmcError(f"{name!r} is not a usable name", "Use a-z, 0-9 and hyphens.")
            source, path = "user", store.folder("agents") / f"{name}.md"
            if path.exists() or any(found == name for _, _, found, _ in agents.everything(self.start)):
                raise LlmcError(f"there is already an agent {name!r}", "Choose another name, or edit that one.")
        wanted = {
            "description": texts["description"], "tools": tools, "model": texts["model"] or None,
            "folder": texts["folder"] or None, "body": texts["body"],
        }  # fmt: skip
        text = rewrite(old, name, wanted)
        try:
            made = agents.read(text, name, path, source, self.start)
        except ValueError as e:
            raise LlmcError(str(e)) from None
        fields, _ = skills.parse(text)
        same = (made.description, set(made.tools), made.model, fields.get("folder"), made.body)
        if same != (wanted["description"], set(tools), wanted["model"], wanted["folder"], wanted["body"]):
            raise LlmcError("these settings cannot be stored in an agent file", "Leave out quotes at the start and end of a text.")
        if made.folder and not made.folder.is_dir():
            raise LlmcError(f"the folder {made.folder} does not exist")
        change(lambda: store._write(path, text.replace("\n", "\r\n") if b"\r\n" in raw else text), path)


def change(action: Callable[[], object], path: Path) -> None:
    try:
        action()
    except OSError as e:
        raise LlmcError(f"cannot change {path}: {e.strerror or e}") from None


def free(path: Path) -> Path:
    """A name for a removed file, which llmc does not read."""
    number = 1
    while (target := path.with_name(f"{path.name}.old{number if number > 1 else ''}")).exists():
        number += 1
    return target
