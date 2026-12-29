"""Skills: folders with a SKILL.md that hold instructions for a kind of task.

Only names and descriptions go into the system prompt. The model loads the full
instructions with the load_skill tool, or the user names a skill directly.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import config
from .errors import LlmcError
from .text import read_text

NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    body: str
    folder: Path
    source: str

    def _has_files(self) -> bool:
        try:
            return any(p.name != "evals" and not p.name.startswith("SKILL.md") for p in self.folder.iterdir())
        except OSError:
            return False

    def prompt(self, request: str = "") -> str:
        text = f"Follow the instructions of the skill {self.name!r}.\n"
        if self._has_files():  # otherwise small models go looking for some
            text += (
                "Files it mentions are in the working folder, unless it says they come with the "
                f"skill; those are in {self.folder}\n"
            )
        text += f"\n{self.body}"
        return f"{text}\n\nRequest: {request}" if request else text


def locations(kind: str = "skills", start: Path | None = None) -> list[tuple[str, Path]]:
    # Later entries win, so a cloned project cannot replace your own or IT's files.
    return [
        ("project", (start or Path.cwd()) / ".llmc" / kind),
        ("user", config.user_path().parent / kind),
        ("managed", config.managed_path().parent / kind),
    ]


def parse(text: str) -> tuple[dict[str, str], str]:
    """Split SKILL.md into its header fields and body.

    Handles the YAML that skills use in practice: "key: value" lines, quotes,
    and values that continue on indented lines.
    """
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        raise ValueError("it must start with a --- header")
    try:
        end = next(i for i, line in enumerate(lines[1:], 1) if line.strip() == "---")
    except StopIteration:
        raise ValueError("the --- header is not closed") from None
    fields: dict[str, str] = {}
    key = None
    for line in lines[1:end]:
        if line[:1] in (" ", "\t"):
            if key:
                fields[key] = f"{fields[key]} {line.strip()}".strip()
        elif ":" in line and not line.startswith("#"):
            key, _, value = line.partition(":")
            key, value = key.strip(), value.strip()
            fields[key] = "" if re.fullmatch(r"[>|][+-]?", value) else value
    for key, value in fields.items():
        if len(value) > 1 and value[0] == value[-1] and value[0] in "\"'":
            fields[key] = value[1:-1]
    return fields, "\n".join(lines[end + 1 :]).strip()


def entries(
    kind: str, pattern: str, default_name: Callable[[Path], str], build: Callable[..., Any],
    start: Path | None = None,
) -> Iterator[tuple[str, Path, str, Any]]:  # fmt: skip
    """(source, path, name, item) for every file of one kind. A broken file has the reason as its item."""
    for source, root in locations(f"{kind}s", start):
        if not root.is_dir():
            continue
        for path in sorted(root.glob(pattern)):
            name = default_name(path)
            try:
                fields, body = parse(read_text(path.read_bytes(), str(path)))
                name = fields.get("name") or name
                if not NAME.fullmatch(name):
                    raise ValueError("name must use only a-z, 0-9 and hyphens")
                if not fields.get("description"):
                    raise ValueError("description is missing")
                yield source, path, name, build(name, fields, body, path, source)
            except (OSError, ValueError, LlmcError) as e:
                yield source, path, name, str(e)


def scan(
    kind: str, pattern: str, default_name: Callable[[Path], str], build: Callable[..., Any],
    start: Path | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Load the files of one kind from all locations. Shared by skills and agents."""
    found: dict[str, Any] = {}
    warnings: list[str] = []
    for source, path, name, item in entries(kind, pattern, default_name, build, start):
        if isinstance(item, str):
            warnings.append(f"skipped {kind} {path}: {item}")
            continue
        if name in found:
            warnings.append(f"{source} {kind} {name!r} replaces the {found[name].source} one")
        found[name] = item
    return found, warnings


def _build(name: str, fields: dict, body: str, path: Path, source: str) -> Skill:
    return Skill(name, fields["description"], body, path.parent.resolve(), source)


def everything() -> list[tuple[str, Path, str, Skill | str]]:
    """(source, path, name, skill) of every file, also of those that another one replaces.
    A broken file has the reason instead of the skill."""
    return list(entries("skill", "*/SKILL.md", lambda path: path.parent.name, _build))


def discover() -> tuple[dict[str, Skill], list[str]]:
    """Return the skills found, and warnings about broken ones."""
    return scan("skill", "*/SKILL.md", lambda path: path.parent.name, _build)


def get(skills: dict[str, Skill], name: str) -> Skill:
    if name not in skills:
        raise LlmcError(f"unknown skill {name!r}", f"Available: {', '.join(skills) or '(none)'}")
    return skills[name]
