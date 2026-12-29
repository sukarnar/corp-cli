"""The working folder of the GUI: looking for another one, and switching to it.

A browser does not tell a page where a folder is, so the page lists them itself.
"""

from __future__ import annotations

import ctypes
import os
import stat
import string
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from . import config, store
from .errors import LlmcError

if TYPE_CHECKING:
    from .gui import Session

SHOWN = 500  # folders in a list


def _drives() -> list[str]:
    if sys.platform != "win32":
        return []
    found = ctypes.windll.kernel32.GetLogicalDrives()
    return [f"{letter}:\\" for i, letter in enumerate(string.ascii_uppercase) if found >> i & 1]


def _hidden(entry: os.DirEntry) -> bool:
    if entry.name.startswith((".", "$")):
        return True
    return bool(getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_HIDDEN)


def _inside(path: Path) -> list[str]:
    try:
        names = []
        with os.scandir(path) as entries:
            for entry in entries:
                try:
                    if entry.is_dir() and not _hidden(entry):
                        names.append(entry.name)
                except OSError:  # such as a broken link
                    continue
        return sorted(names, key=str.casefold)
    except OSError as e:
        raise LlmcError(f"cannot open {path}: {e.strerror or e}") from None


def find(text: str) -> Path:
    """The folder that the user typed or chose."""
    path = Path(os.path.expandvars(text.strip().strip('"').strip())).expanduser()
    if not path.is_absolute():
        raise LlmcError("Give the full path of the folder, such as C:\\work\\contracts.")
    path = Path(os.path.abspath(path))
    try:
        if path.is_dir():
            return path
    except OSError:
        pass
    raise LlmcError(f"there is no folder {path}")


def keep_paths(session: Session) -> None:
    """Paths that were given relative to the old folder must still be found."""
    if os.environ.get("LLMC_CONFIG"):
        os.environ["LLMC_CONFIG"] = str(config.user_path().absolute())
    for key in config.PATHS:
        if value := os.environ.get(f"LLMC_{key.upper()}"):
            os.environ[f"LLMC_{key.upper()}"] = str(Path(value).absolute())
        for place in (session.cfg.given, vars(session.cfg), vars(session.client.cfg), vars(session.speech.cfg)):
            if place.get(key):
                place[key] = str(Path(place[key]).absolute())


class Folders:
    def __init__(self, session: Session):
        self.session = session

    def act(self, body: dict) -> dict:
        action, text = body.get("action"), str(body.get("path") or "")
        if action == "show":
            return self._show(find(text) if text else Path.cwd())
        if action == "use":
            return self._use(find(text))
        raise LlmcError("unknown action")

    def _show(self, path: Path) -> dict:
        names, home, now = _inside(path), Path.home(), str(Path.cwd())
        places = [str(home), *_drives()]
        return {
            "path": str(path),
            "parent": str(path.parent) if path.parent != path else "",
            "folders": [{"name": name, "path": str(path / name)} for name in names[:SHOWN]],
            "more": max(0, len(names) - SHOWN),
            "broad": path.parent == path or home.is_relative_to(path),
            "current": now,
            "recent": [p for p in store.recent_folders() if p != now],
            "places": places,
        }

    def _use(self, path: Path) -> dict:
        old, agent = Path.cwd(), self.session.agent
        with self.session.idle():
            self.session.move(path)
        store.remember_folder(str(old))
        store.remember_folder(str(path))
        lost = agent and not self.session.agent
        return {"note": f"The agent {agent.name} is not available in this folder, so no agent is chosen now." if lost else ""}
