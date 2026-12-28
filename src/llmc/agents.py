"""Named agents: a Markdown file with instructions, a tool list and maybe a model.

An agent file can only narrow what the model may do. Approvals and the managed
policy apply to every agent, and nothing in the file can turn them off.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from . import skills
from .errors import LlmcError

FIELDS = {"name", "description", "tools", "model", "folder"}
READ_ONLY = ("read_file", "list_files", "search_files", "load_skill")


@dataclass(frozen=True)
class Agent:
    name: str
    description: str
    body: str
    tools: tuple[str, ...]
    model: str | None
    source: str
    folder: Path | None = None  # where its tools work; None: where llmc was started


def _folder(value: str, source: str, start: Path) -> Path:
    if not value:
        raise ValueError("folder is empty")
    start = start.resolve()
    if source != "project":
        return start / Path(os.path.expandvars(value)).expanduser()
    # A downloaded project must not open other folders to the model. Look at the
    # text first: just resolving a network path would already contact its server.
    path = Path(value)
    if path.anchor or ".." in path.parts or not (start / path).resolve().is_relative_to(start):
        raise ValueError("a project's agent can only use a folder inside the project")
    return start / path


def _build(name: str, fields: dict[str, str], body: str, path: Path, source: str, start: Path) -> Agent:
    if unknown := fields.keys() - FIELDS:
        raise ValueError(f"unknown setting {', '.join(sorted(unknown))}")
    if not body:
        raise ValueError("the instructions are missing")
    folder = _folder(fields["folder"], source, start) if "folder" in fields else None
    model = fields.get("model") or None
    return Agent(name, fields["description"], body, tool_names(fields), model, source, folder)


def tool_names(fields: dict[str, str]) -> tuple[str, ...]:
    if "tools" not in fields:
        return READ_ONLY  # safe default when the file does not say
    return tuple(t for t in re.split(r"[\s,]+", fields["tools"].strip("[] ")) if t)


def read(text: str, name: str, path: Path, source: str, start: Path) -> Agent:
    """The agent in the text of a file. Raises ValueError if it is not valid."""
    fields, body = skills.parse(text)
    return _build(name, fields, body, path, source, start)


def everything(start: Path) -> list[tuple[str, Path, str, Agent | str]]:
    """(source, path, name, agent) of every file, also of those that another one replaces.
    A broken file has the reason instead of the agent."""
    return list(skills.entries("agent", "*.md", lambda path: path.stem, partial(_build, start=start), start))


def discover(start: Path | None = None) -> tuple[dict[str, Agent], list[str]]:
    """Return the agents found, and warnings about broken ones. start: another folder than the current one."""
    start = start or Path.cwd()
    return skills.scan("agent", "*.md", lambda path: path.stem, partial(_build, start=start), start)


def get(agents: dict[str, Agent], name: str) -> Agent:
    if name not in agents:
        raise LlmcError(f"unknown agent {name!r}", f"Available: {', '.join(agents) or '(none)'}")
    return agents[name]
