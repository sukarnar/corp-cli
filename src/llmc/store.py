"""Saved chats and prompts, as files next to the user's configuration file.

A chat is one file in history/: a line of JSON for the list, then a line of JSON
with the messages for the model and the log for the reader. A prompt is a plain
text file in prompts/. Nothing here is encrypted.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import config
from .errors import LlmcError
from .text import read_text

CHAT_ID = re.compile(r"[0-9a-f]{8}")
PROMPT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
SHOWN = 50  # chats in a list


def folder(kind: str) -> Path:
    return config.user_path().parent / kind


def _write(path: Path, text: str | bytes) -> None:
    """Replace the file in one step, so a crash cannot leave half of it."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.{secrets.token_hex(4)}.tmp")
    try:
        with open(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
            f.write(text if isinstance(text, bytes) else text.encode("utf-8", "replace"))
        now = time.time_ns()
        os.utime(temporary, ns=(now, now))  # finer than the file system's own clock on Windows
        for wait in (0.05, 0.2, 0.5, None):
            try:
                os.replace(temporary, path)
                break
            except PermissionError:  # on Windows, while another program reads the file
                if wait is None:
                    raise
                time.sleep(wait)
    finally:
        temporary.unlink(missing_ok=True)


# --- chats ------------------------------------------------------------------


@dataclass
class Info:
    """What the list of chats shows."""

    id: str = ""
    title: str = ""
    updated: float = 0
    server: str = ""
    model: str = ""
    agent: str | None = None


@dataclass
class Chat:
    info: Info = field(default_factory=Info)
    messages: list[dict] = field(default_factory=list)  # for the model, without the system prompt
    log: list[dict] = field(default_factory=list)  # for the reader, the events the GUI shows
    folder: str = ""  # where it was held
    mode: str = ""  # "code" if it was held in Code mode
    stamp: tuple[int, int] | None = None  # of the file, to notice that another window changed it

    def add(self, event: dict) -> None:
        add_event(self.log, event)

    def last_prompt(self) -> str:
        return next((e["text"] for e in reversed(self.log) if e["type"] == "user" and e["text"]), "")

    def save(self, server: str, model: str | None, agent: str | None) -> None:
        info = self.info
        if not info.title:
            info.title = _title(self.log)
        if info.id and self._changed_elsewhere():
            info.id = ""  # keep both versions
        while not info.id or (self.stamp is None and _path(info.id).exists()):
            info.id, self.stamp = secrets.token_hex(4), None
        info.updated, info.server, info.model, info.agent = time.time(), server, model or "", agent
        self.folder = str(Path.cwd())
        body = {"messages": self.messages, "log": self.log, "folder": self.folder, "mode": self.mode}
        path = _path(info.id)
        _write(path, f"{json.dumps(asdict(info))}\n{json.dumps(body)}\n")
        self.stamp = _stamp(path)

    def _changed_elsewhere(self) -> bool:
        try:
            return _stamp(_path(self.info.id)) != self.stamp
        except FileNotFoundError:
            return False


def _stamp(path: Path) -> tuple[int, int]:
    # Every save makes a new file, so the number differs even within one clock tick.
    stat = path.stat()
    return stat.st_mtime_ns, stat.st_ino


def add_event(log: list[dict], event: dict) -> None:
    last = log[-1] if log else {}
    if event["type"] in ("text", "thinking") and last.get("type") == event["type"]:
        last["text"] += event["text"]
    else:
        log.append(dict(event) if "text" in event else event)


def tool_event(kind: str, value, helper: str | None = None) -> dict:
    """A "tool" or "tool_done" item of agent.turn, as an event."""
    if kind == "tool":
        return {"type": kind, "name": value["name"], "arguments": value["arguments"], "agent": helper}
    return {"type": kind, "status": value[1], "text": value[2]}


def _title(log: list[dict]) -> str:
    first = next((e for e in log if e["type"] == "user"), None)
    if not first:
        return "Untitled"
    text = first["text"] or ", ".join(first.get("files") or []) or first.get("skill") or "Untitled"
    text = " ".join(text[:400].split())
    return text[:79] + "…" if len(text) > 80 else text


def _path(chat_id: str) -> Path:
    if not CHAT_ID.fullmatch(chat_id):  # also keeps the path inside the folder
        raise LlmcError(f"there is no saved chat {chat_id!r}", "See the list: llmc history")
    return folder("history") / f"{chat_id}.jsonl"


def _files() -> list[Path]:
    """All chats, the latest first."""
    found = []
    for path in folder("history").glob("*.jsonl"):
        try:
            if CHAT_ID.fullmatch(path.stem):
                found.append((path.stat().st_mtime_ns, path))
        except OSError:  # deleted just now
            continue
    return [path for _, path in sorted(found, reverse=True)]


def recent(limit: int = SHOWN) -> list[Info]:
    """The latest chats."""
    found = []
    for path in _files():
        try:
            with path.open(encoding="utf-8") as f:
                found.append(_info(json.loads(f.readline()), path))
        except (OSError, ValueError, KeyError, TypeError, LlmcError):  # damaged: leave it alone
            continue
        if len(found) == limit:
            break
    return found


def wanted(search: str) -> list[str]:
    """What a search looks for: every word, or the exact text in double quotes."""
    parts = re.findall(r'"([^"]+)"|([^\s"]+)', search.lower())
    return list(dict.fromkeys(" ".join((exact or word).split()) for exact, word in parts if (exact or word).strip()))


def search(text: str, limit: int = SHOWN) -> list[tuple[Info, tuple[str, str, str]]]:
    """The latest chats whose title, prompts, file names or replies contain all words of a text,
    each with a place where one was found: what is before it, the word, and what is after it."""
    words, found = wanted(text), []
    if not words:
        return []
    for path in _files():
        try:
            chat = load(path.stem)
            place = _place(chat, words)
        except (LlmcError, KeyError, TypeError, AttributeError):  # damaged: leave it alone
            continue
        if place:
            found.append((chat.info, place))
            if len(found) == limit:
                break
    return found


def _place(chat: Chat, words: list[str]) -> tuple[str, str, str] | None:
    """The part of a chat with most of the words, around the first of them. None if a word is missing."""
    texts = []
    for event in chat.log:
        if event["type"] in ("user", "text", "transcript"):
            texts += [event["text"], *(event.get("files") or [])]
    missing, best, most = set(words), "", 0
    for part in [*texts, chat.info.title]:
        part = " ".join(part.split())
        low = part.lower()
        here = {word for word in words if word in low}
        missing -= here
        if len(here) > most:
            best, most = part, len(here)
    if missing:
        return None
    low = best.lower()
    at, word = min((low.find(word), word) for word in words if word in low)
    end = at + len(word)
    before, after = best[max(0, at - 30) : at], best[end : end + 60]
    return ("…" if at > 30 else "") + before, best[at:end], after + ("…" if len(best) > end + 60 else "")


def _info(data: dict, path: Path) -> Info:
    info = Info(**data)
    if not info.title or not isinstance(info.title, str) or not isinstance(info.updated, (int, float)):
        raise ValueError("wrong types")
    info.id = path.stem
    return info


def load(chat_id: str = "") -> Chat:
    """A saved chat, or the latest one."""
    if not chat_id:
        latest = recent(limit=1)
        if not latest:
            raise LlmcError("there are no saved chats")
        chat_id = latest[0].id
    path = _path(chat_id)
    try:
        stamp = _stamp(path)
        first, second = path.read_text(encoding="utf-8").splitlines()
        info, body = _info(json.loads(first), path), json.loads(second)
        chat = Chat(info, body["messages"], body["log"], str(body.get("folder") or ""), str(body.get("mode") or ""), stamp)
        if not all(isinstance(m, dict) and "role" in m for m in chat.messages):
            raise ValueError("wrong messages")
        if not all(isinstance(e, dict) and "type" in e for e in chat.log):
            raise ValueError("wrong log")
        return chat
    except FileNotFoundError:
        raise LlmcError(f"there is no saved chat {chat_id!r}", "See the list: llmc history") from None
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise LlmcError(f"cannot read the saved chat {path}: {e}") from None


def delete(chat_id: str) -> None:
    _remove(_path(chat_id), f"there is no saved chat {chat_id!r}")


def delete_all() -> int:
    paths = _files()
    for path in paths:
        _remove(path, "")
    return len(paths)


def _remove(path: Path, missing: str) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        if missing:
            raise LlmcError(missing) from None
    except OSError as e:
        raise LlmcError(f"cannot delete {path}: {e.strerror or e}") from None


# --- prompts ----------------------------------------------------------------


def _prompt_path(name: str) -> Path:
    if not PROMPT_NAME.fullmatch(name):
        raise LlmcError(f"{name!r} is not a usable name", "Use letters, digits, - and _.")
    return folder("prompts") / f"{name}.md"


def prompts() -> dict[str, str]:
    found = {}
    for path in sorted(folder("prompts").glob("*.md"), key=lambda p: p.stem.lower()):
        try:
            if PROMPT_NAME.fullmatch(path.stem):
                found[path.stem] = read_text(path.read_bytes(), str(path)).strip()
        except (OSError, LlmcError):
            continue
    return found


def prompt(name: str, request: str = "") -> str:
    """The text of a saved prompt, followed by what the user adds."""
    path = _prompt_path(name)
    try:
        text = read_text(path.read_bytes(), str(path)).strip()
    except OSError:
        known = ", ".join(prompts()) or "(none)"
        raise LlmcError(f"there is no saved prompt {name!r}", f"Available: {known}") from None
    return f"{text}\n\n{request}" if request else text


def save_prompt(name: str, text: str, replace: bool = False) -> None:
    path = _prompt_path(name)
    if not text.strip():
        raise LlmcError("the prompt is empty")
    if path.exists() and not replace:
        raise LlmcError(f"there is already a prompt {name!r}", "Delete it first, or use another name.")
    try:
        _write(path, text.strip() + "\n")
    except OSError as e:
        raise LlmcError(f"cannot save {path}: {e.strerror or e}") from None


def delete_prompt(name: str) -> None:
    _remove(_prompt_path(name), f"there is no saved prompt {name!r}")


# --- the page ----------------------------------------------------------------

REGIONS = ("chats", "prompts", "skills")  # parts of the side panel that can be folded
THEMES = ("light", "dark", "sepia", "midnight", "forest", "contrast")  # as in style.css
FOLDERS = 8  # that were used last


def _remembered(key: str) -> list[str]:
    try:
        found = json.loads(folder("gui.json").read_text("utf-8"))[key]
        return [item for item in found if isinstance(item, str)] if isinstance(found, list) else []
    except (OSError, ValueError, TypeError, KeyError):
        return []


def _remember(**new: list[str]) -> None:
    kept = {"closed": closed_regions(), "folders": recent_folders(), "theme": [theme()]} | new
    try:
        _write(folder("gui.json"), json.dumps(kept))
    except OSError:
        pass  # it only matters at the next start


def closed_regions() -> list[str]:
    found = _remembered("closed")
    return [name for name in REGIONS if name in found]


def save_closed_regions(names) -> None:
    _remember(closed=[name for name in REGIONS if isinstance(names, list) and name in names])


def theme() -> str:
    """The colors of the page. Empty means light or dark, as the system is."""
    found = _remembered("theme")
    return found[0] if found and found[0] in THEMES else ""


def save_theme(name) -> None:
    _remember(theme=[name if name in THEMES else ""])


def recent_folders() -> list[str]:
    """The working folders of the GUI, the latest first."""
    return _remembered("folders")[:FOLDERS]


def remember_folder(path: str) -> None:
    before = recent_folders()
    if before[:1] != [path]:
        _remember(folders=[path, *(p for p in before if p != path)][:FOLDERS])
