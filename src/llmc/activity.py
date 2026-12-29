"""A record of every tool a model called, for "llmc activity" and the GUI.

One line of JSON for each call: when, which agent and tool, a shortened form of what
was asked for, who approved it and how it ended. What a tool returned is not recorded,
except the message of a failure. It is a plain file of the user, not proof against changes.
"""

from __future__ import annotations

import csv
import json
import os
import re
import sys
import time
from pathlib import Path

from . import config
from .errors import LlmcError

SHOWN = 300  # characters of one argument or message
SECRET = re.compile(r"passw|pwd|secret|token|api_?key|credential|private_?key", re.IGNORECASE)
# How a call was approved, as recorded and as shown
APPROVAL = {
    "none": "no approval needed",
    "yes": "you approved",
    "always": "you approved, also for later",
    "before": "approved earlier in the session",
    "--allow": "allowed by --allow",
    "plan": "covered by the plan you approved",
    "no": "you declined",
    "nobody": "nobody there to approve",
    "": "",  # it failed before the question
}
COLUMNS = ("time", "agent", "tool", "arguments", "approval", "status", "detail", "seconds", "folder", "model")

_warned = False


def path() -> Path:
    return config.user_path().parent / "activity.jsonl"


def _short(text: str) -> str:
    return text if len(text) <= SHOWN else f"{text[:SHOWN]}... [{len(text):,} characters]"


def _arguments(raw: str) -> dict | str:
    """What the model asked for, without long texts and what looks like a secret."""
    try:
        found = json.loads(raw or "{}")
    except (ValueError, RecursionError):
        found = None
    if not isinstance(found, dict):
        return "(not valid)"  # not the text itself, where a secret would not be noticed
    out = {}
    for key, value in list(found.items())[:30]:
        if isinstance(value, (dict, list)):
            value = json.dumps(value, ensure_ascii=False)
            if SECRET.search(value):
                value = "(left out)"
        if SECRET.search(key):
            value = "(left out)"
        out[_short(key)] = _short(value) if isinstance(value, str) else value
    return out


def record(cfg: config.Config, tool: str, arguments: str, **more) -> None:
    global _warned
    if not cfg.records_activity:
        return
    entry = {"tool": _short(tool), "arguments": _arguments(arguments)} | more
    entry["detail"] = _short(" ".join(entry.get("detail", "").split()))
    try:
        path().parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with open(os.open(path(), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "ab") as f:
            f.write(json.dumps(entry).encode() + b"\n")
    except OSError as e:
        if not _warned:  # a gap in the record should not go unnoticed
            _warned = True
            print(f"warning: the activity is not being recorded: {e}", file=sys.stderr)


def entries(days: float, text: str = "", agent: str | None = None, problems: bool = False) -> list[dict]:
    """The calls of the last days, oldest first. text: only those that contain it."""
    since, out = time.time() - days * 86400, []
    try:
        with path().open(encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    entry = json.loads(line)
                    if not isinstance(entry["time"], (int, float)) or entry["time"] < since:
                        continue
                    entry = {key: entry[key] for key in COLUMNS}
                except (ValueError, KeyError, TypeError):  # damaged: leave it out
                    continue
                if agent is not None and entry["agent"] != agent:
                    continue
                if problems and entry["status"] == "ok" and not entry["detail"]:
                    continue
                if text.casefold() in json.dumps(entry, ensure_ascii=False).casefold():
                    out.append(entry)
    except FileNotFoundError:
        return []
    except OSError as e:
        raise LlmcError(f"cannot read {path()}: {e.strerror or e}") from None
    # A helper's calls end before the call that started it, and can begin in the same clock tick.
    return sorted(out, key=lambda e: (e["time"], e["tool"] != "run_agent"))


def readable(entry: dict) -> dict[str, str]:
    """An entry as texts for a person."""
    arguments = entry["arguments"]
    if isinstance(arguments, dict):
        arguments = ", ".join(f"{k}: {v}" for k, v in arguments.items())
    return {
        "time": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(entry["time"])),
        "agent": entry["agent"] or "",
        "tool": str(entry["tool"]),
        "arguments": str(arguments),
        "approval": APPROVAL.get(entry["approval"], str(entry["approval"])),
        "status": str(entry["status"]),
        "detail": str(entry["detail"]),
        "seconds": str(entry["seconds"]),
        "folder": str(entry["folder"]),
        "model": str(entry["model"]),
    }


def export(found: list[dict], target: Path) -> None:
    """Write a CSV file that Excel opens correctly."""
    try:
        with target.open("x", encoding="utf-8-sig", errors="replace", newline="") as f:
            table = csv.writer(f)
            table.writerow(COLUMNS)
            for entry in found:
                # Excel would run a text that starts like a formula, and a model chose these texts.
                table.writerow([f"'{v}" if v[:1] in "=+-@\t\r" and v else v for v in readable(entry).values()])
    except FileExistsError:
        raise LlmcError(f"{target} already exists", "Choose another name, or delete it first.") from None
    except OSError as e:
        raise LlmcError(f"cannot write {target}: {e.strerror or e}") from None


def delete() -> None:
    try:
        path().unlink(missing_ok=True)
    except OSError as e:
        raise LlmcError(f"cannot delete {path()}: {e.strerror or e}") from None
