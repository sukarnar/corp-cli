"""Token counts: what one reply took, and a record of it for "llmc usage".

The record is one line per request, with no text of the chat. It is kept next to
the configuration file, and only while saving chats is on.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Iterator
from pathlib import Path

from . import config
from .errors import LlmcError


def counts(reported: object) -> dict[str, int]:
    """The numbers in a server's "usage", without what is missing or makes no sense."""
    if not isinstance(reported, dict):
        return {}
    names = {"prompt": "prompt_tokens", "completion": "completion_tokens"}
    found = {key: reported.get(name) for key, name in names.items()}
    return {k: v for k, v in found.items() if isinstance(v, int) and not isinstance(v, bool) and v >= 0}


class Total:
    """The requests of one turn together. With tools, there are several."""

    def __init__(self) -> None:
        self.prompt = self.completion = 0
        self.seconds = 0.0

    def add(self, value: dict) -> None:
        self.prompt += value.get("prompt", 0)
        self.completion += value.get("completion", 0)
        self.seconds += value["seconds"]

    def __bool__(self) -> bool:
        return bool(self.prompt or self.completion)

    def __str__(self) -> str:
        text = f"{self.prompt:,} tokens in, {self.completion:,} out"
        return text + (f", {speed}/s" if (speed := rate(self.completion, self.seconds)) else "")


def rate(tokens: int, seconds: float) -> str:
    """Tokens per second. Nothing for replies too short to tell."""
    return f"{tokens / seconds:,.0f}" if tokens >= 10 and seconds >= 0.05 else ""


def path() -> Path:
    return config.user_path().parent / "usage.jsonl"


def record(cfg: config.Config, value: dict, agent: str | None) -> None:
    if not cfg.history:
        return
    entry = {
        "time": round(time.time()),
        "server": cfg.base_url,
        "model": value["model"],
        "agent": value.get("agent") or agent,
        "prompt": value.get("prompt", 0),
        "completion": value.get("completion", 0),
        "seconds": round(value["seconds"], 2),
    }
    try:
        path().parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with open(os.open(path(), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "ab") as f:
            f.write(json.dumps(entry).encode() + b"\n")
    except OSError:  # never worth stopping a chat
        pass


def _entries(since: float) -> Iterator[dict]:
    try:
        with path().open(encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    entry = json.loads(line)
                    if entry["time"] >= since:
                        entry["prompt"] + entry["completion"] + entry["seconds"]  # must be numbers
                        yield entry
                except (ValueError, KeyError, TypeError):  # damaged: leave it out
                    continue
    except FileNotFoundError:
        return
    except OSError as e:
        raise LlmcError(f"cannot read {path()}: {e.strerror or e}") from None


def report(days: int, by: str) -> list[tuple[str, int, Total]]:
    """(name, requests, total) for each model, agent or day, and "Total" at the end."""
    groups: dict[str, tuple[list, Total]] = {}
    for entry in _entries(time.time() - days * 86400):
        name = time.strftime("%Y-%m-%d", time.localtime(entry["time"])) if by == "day" else entry.get(by)
        for key in (str(name or "(none)"), ""):
            requests, total = groups.setdefault(key, ([], Total()))
            requests.append(1)
            total.add(entry)
    everything = groups.pop("", None)
    if by == "day":
        order = sorted(groups.items())
    else:
        order = sorted(groups.items(), key=lambda g: -(g[1][1].prompt + g[1][1].completion))
    rows = [(name, len(requests), total) for name, (requests, total) in order]
    return rows + ([("Total", len(everything[0]), everything[1])] if everything else [])


def delete() -> None:
    try:
        path().unlink(missing_ok=True)
    except OSError as e:
        raise LlmcError(f"cannot delete {path()}: {e.strerror or e}") from None
