"""Named agents: a Markdown file with instructions, a tool list and maybe a model.

An agent file can only narrow what the model may do. Approvals and the managed
policy apply to every agent, and nothing in the file can turn them off.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from . import skills
from .errors import LlmcError

FIELDS = {"name", "description", "tools", "model"}
READ_ONLY = ("read_file", "list_files", "search_files", "load_skill")


@dataclass(frozen=True)
class Agent:
    name: str
    description: str
    body: str
    tools: tuple[str, ...]
    model: str | None
    source: str


def _build(name: str, fields: dict[str, str], body: str, path: Path, source: str) -> Agent:
    if unknown := fields.keys() - FIELDS:
        raise ValueError(f"unknown setting {', '.join(sorted(unknown))}")
    if not body:
        raise ValueError("the instructions are missing")
    tools = READ_ONLY  # safe default when the file does not say
    if "tools" in fields:
        tools = tuple(t for t in re.split(r"[\s,]+", fields["tools"].strip("[] ")) if t)
    return Agent(name, fields["description"], body, tools, fields.get("model") or None, source)


def discover() -> tuple[dict[str, Agent], list[str]]:
    """Return the agents found, and warnings about broken ones."""
    return skills.scan("agent", "*.md", lambda path: path.stem, _build)


def get(agents: dict[str, Agent], name: str) -> Agent:
    if name not in agents:
        raise LlmcError(f"unknown agent {name!r}", f"Available: {', '.join(agents) or '(none)'}")
    return agents[name]
