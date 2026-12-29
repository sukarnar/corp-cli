"""The page of the GUI where skills are seen, written and changed.

It works like the page for agents: a skill stays a SKILL.md that can also be edited by
hand, saving changes only what differs, and the page can only touch files it lists itself.
"""

from __future__ import annotations

import os
import re
import shutil
from pathlib import Path
from typing import TYPE_CHECKING

from . import agents, evals, installer, skills, store
from .editor import _set, _split, change, free, stamp
from .errors import LlmcError
from .skills import Skill
from .text import read_text
from .tools import MAX_OUTPUT

if TYPE_CHECKING:
    from .gui import Session

FILES = 50  # shown for a skill


def rewrite(old: str | None, name: str, description: str, body: str) -> str:
    """The text of a SKILL.md with this description and these instructions."""
    text = old if old is not None else f"---\nname: {name}\n---\n"
    header, rest = _split(text)
    fields, before = skills.parse(text)
    if body != before:
        rest = body + "\n"
    if fields.get("description") != description:
        header = _set(header, "description", description)
    return "\n".join(["---", *header, "---", rest])


def _others(folder: Path) -> list[str]:
    """The files that come with a skill."""
    found = []
    for path in sorted(folder.rglob("*")):
        if len(found) > FILES:
            break
        if path.is_file() and path.name != "SKILL.md" and not re.search(r"\.old\d*$", path.name) and "__pycache__" not in path.parts:
            found.append(path.relative_to(folder).as_posix())
    return found


def _left_out(folder: str, names: list[str]) -> list[str]:
    """What is not copied with a skill. A link could lead anywhere."""
    return [n for n in names if n == "SKILL.md" or n == "__pycache__" or re.search(r"\.old\d*$", n) or Path(folder, n).is_symlink()]


class SkillEditor:
    def __init__(self, session: Session):
        self.session = session

    def show(self) -> dict:
        found = skills.everything()
        used = {name: item for _, _, name, item in found if isinstance(item, Skill)}  # the later one wins
        crew = [a for a in agents.discover()[0].values() if "load_skill" in a.tools]
        shown = [self._entry(*one, used, crew) for one in found]
        shown.sort(key=lambda e: (e["name"], not e["used"]))
        return {"skills": shown, "place": str(store.folder("skills")), "limit": MAX_OUTPUT}

    @staticmethod
    def _entry(source: str, path: Path, name: str, item: Skill | str, used: dict, crew: list) -> dict:
        entry = {
            "name": name, "source": source, "path": str(path), "about": "", "body": "", "stamp": "", "files": [], "size": 0,
            "used": False, "replaced_by": "", "problem": "", "agents": [], "ready_made": "", "editable": False, "evals": "",
        }  # fmt: skip
        if isinstance(item, str):
            return entry | {"problem": item}
        try:
            data = path.read_bytes()
            body = skills.parse(read_text(data, str(path)))[1]
            entry |= {"files": _others(path.parent)}
        except (OSError, ValueError, LlmcError) as e:
            return entry | {"problem": str(e)}
        entry |= {
            "about": item.description, "body": body, "stamp": stamp(data), "size": len(item.prompt()),
            "used": used[name] is item, "editable": source != "managed",
        }  # fmt: skip
        if not entry["used"]:
            return entry | {"replaced_by": used[name].source}
        entry["evals"] = evals.known(item)
        word = re.compile(rf"(?<![\w-]){re.escape(name)}(?![\w-])")
        entry["agents"] = [a.name for a in crew if word.search(a.body)]
        if path == installer.home() / "skills" / name / "SKILL.md":
            came = [agent for agent, needs in installer.AGENTS.items() if f"skills/{name}/SKILL.md" in needs]
            entry["ready_made"] = came[0] if came else ""
        return entry

    def act(self, body: dict) -> dict:
        action = body.get("action")
        if action == "show":  # files may have changed since llmc was started
            return {"changed": self.session.refresh()} | self.show()
        with self.session.idle():
            if action == "save":
                self._save(body)
            elif action == "remove":
                path = self._find(body)[1]
                change(lambda: os.replace(path, free(path)), path)
            else:
                raise LlmcError("unknown action")
        self.session.refresh()
        return {}

    @staticmethod
    def _find(body: dict, changing: bool = True) -> tuple[str, Path, Skill]:
        """The listed file that a request means, if nobody changed it meanwhile."""
        for source, path, _, item in skills.everything():
            if str(path) == body.get("path") and isinstance(item, Skill) and not (changing and source == "managed"):
                if stamp(path.read_bytes()) != body.get("stamp"):
                    raise LlmcError(f"{path} was changed meanwhile", "Close the form and open it again to see the new text.")
                return source, path, item
        raise LlmcError("this skill no longer exists or cannot be changed here")

    def _save(self, body: dict) -> None:
        name = str(body.get("name") or "").strip()
        description = " ".join(str(body.get("description") or "").split())
        text = "\n".join(str(body.get("body") or "").strip().splitlines())
        for value, missing in ((name, "Give it a name."), (description, "Describe what it does and when to use it."), (text, "Write the instructions.")):
            if not value:
                raise LlmcError(missing)
        old, raw, copied = None, b"", None
        if body.get("path") and not body.get("copy"):
            _, path, item = self._find(body)
            name, raw = item.name, path.read_bytes()
            old = read_text(raw, str(path)).replace("\r\n", "\n")
        else:
            if not skills.NAME.fullmatch(name):
                raise LlmcError(f"{name!r} is not a usable name", "Use a-z, 0-9 and hyphens.")
            path = store.folder("skills") / name / "SKILL.md"
            if path.exists() or any(found == name for _, _, found, _ in skills.everything()):
                raise LlmcError(f"there is already a skill {name!r}", "Choose another name, or edit that one.")
            if body.get("path"):
                copied = self._find(body, changing=False)[1].parent
        new = rewrite(old, name, description, text)
        fields, stored = skills.parse(new)
        if (fields.get("description"), stored) != (description, text):
            raise LlmcError("this text cannot be stored in a SKILL.md", "Leave out quotes at the start and end of the description.")
        if copied and _others(copied):
            if path.parent.exists():  # left over from a removed one
                raise LlmcError(f"the folder {path.parent} exists already", "Choose another name.")
            change(lambda: shutil.copytree(copied, path.parent, ignore=_left_out), path.parent)
        change(lambda: store._write(path, new.replace("\n", "\r\n") if b"\r\n" in raw else new), path)
