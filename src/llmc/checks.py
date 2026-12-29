"""Saved questions for an agent, with what a good answer must contain ("llmc test").

The questions of an agent are in tests/NAME.toml, next to the user's configuration
file or in a project's .llmc folder. The agent runs as always, except that nobody is
asked for approval: what needs it is refused, unless the user allowed it with --allow.
A test file can therefore not allow anything itself.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
import time
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from . import agent, skills, store, symbols, usage
from .agents import Agent
from .client import Client
from .errors import AuthError, ConfigError, ConnectError, LlmcError, TLSError
from .text import read_text
from .tools import Toolbox

LISTS = ("contains", "lacks", "uses", "never_uses")
FIELDS = {"name", "ask", *LISTS}
TEMPLATE = '''# Tests for the agent {name}. Run them with: llmc test {name}
# Replace this example, and copy the block for each further question.

[[test]]
name = "a short name"
ask = "A question whose answer you know"

# All of these must be in the answer. Capital letters do not matter.
# In inner brackets, one of them is enough.
contains = ["Acme", ["90 days", "three months"]]

# Optional. None of these may be in the answer:
# lacks = ["I cannot"]

# Optional. The agent must use these tools. After a colon: a text that the call must contain.
# uses = ["search_documents", "read_file: contracts"]

# Optional. The agent must not even try to use these tools:
# never_uses = ["run_command"]
'''


@dataclass
class Test:
    name: str
    ask: str
    contains: list[list[str]] = field(default_factory=list)  # one of each inner list is enough
    lacks: list[str] = field(default_factory=list)
    uses: list[str] = field(default_factory=list)
    never_uses: list[str] = field(default_factory=list)


@dataclass
class Try:
    """One answer to one question."""

    problems: list[str]
    answer: str
    calls: list[tuple[str, str, str]]  # tool, arguments, status
    used: usage.Total = field(default_factory=usage.Total)


@dataclass
class Past:
    """What an earlier run found, to show what changed."""

    time: float
    model: str
    agent: str  # a fingerprint of its instructions and tools
    passed: int
    tries: int


# --- the files ------------------------------------------------------------------


def _files() -> dict[str, Path]:
    """The test files by agent. As with agents, the user's own win over a project's."""
    return {p.stem: p for _, root in skills.locations("tests") if root.is_dir() for p in sorted(root.glob("*.toml"))}


def _own(name: str) -> Path:
    return store.folder("tests") / f"{name}.toml"


def available() -> list[str]:
    return sorted(_files())


def create(name: str) -> Path:
    """Make a file with an example to fill in."""
    path = _own(name)
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with path.open("x", encoding="utf-8") as f:
            f.write(TEMPLATE.format(name=name))
    except FileExistsError:
        raise ConfigError(f"{path} already exists") from None
    except OSError as e:
        raise LlmcError(f"cannot write {path}: {e.strerror or e}") from None
    return path


def load(name: str) -> tuple[Path, list[Test]]:
    path = _files().get(name)
    if not path:
        raise ConfigError(f"there are no tests for {name!r}", f"Make a file for them with: llmc test {name} --init")
    try:
        return path, parse(read_text(path.read_bytes(), str(path)))
    except OSError as e:
        raise LlmcError(f"cannot read {path}: {e.strerror or e}") from None
    except ValueError as e:  # also what tomllib raises
        raise ConfigError(f"{path}: {e}") from None


def parse(text: str) -> list[Test]:
    """The questions in the text of a file. Raises ValueError if it is not valid."""
    data = tomllib.loads(text)
    if unknown := data.keys() - {"test"}:
        raise ValueError(f"unknown setting {', '.join(sorted(unknown))}; each question starts with [[test]]")
    return build(data.get("test"))


def build(items: object) -> list[Test]:
    if not isinstance(items, list) or not items or not all(isinstance(item, dict) for item in items):
        raise ValueError("each question starts with [[test]]")
    found: dict[str, Test] = {}
    for number, item in enumerate(items, 1):
        where = f"test {number}"
        if unknown := item.keys() - FIELDS:
            raise ValueError(f"{where}: unknown setting {', '.join(sorted(unknown))}")
        ask = item.get("ask")
        name = item.get("name", ask)
        if not isinstance(ask, str) or not ask.strip():
            raise ValueError(f"{where}: ask is missing")
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"{where}: name must be a text")
        name = " ".join(name.split())[:60]
        lists = {key: _texts(item.get(key, []), f"{where}: {key}", nested=key == "contains") for key in LISTS}
        if not any(lists.values()):
            raise ValueError(f"{where}: nothing to check; add contains, lacks, uses or never_uses")
        if name in found:
            raise ValueError(f"two tests are named {name!r}")
        found[name] = Test(name, ask.strip(), **lists)
    return list(found.values())


def _texts(value: object, where: str, nested: bool) -> list:
    """Checked, because a check that is empty or misread would always pass."""
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        raise ValueError(f'{where} must be a list such as ["a", "b"]')
    out = []
    for item in value:
        options = item if nested and isinstance(item, list) else [item]
        if not options or not all(isinstance(text, str) and _plain(text) for text in options):
            raise ValueError(f'{where} must hold texts in quotes, such as ["a", "b"]')
        out.append(options if nested else item)
    return out


# --- the checks -----------------------------------------------------------------

SAME = str.maketrans(dict.fromkeys("‘’ʼ", "'") | dict.fromkeys("“”„", '"') | dict.fromkeys("‐‑‒–—−", "-") | dict.fromkeys("*`", ""))


def _plain(text: str) -> str:
    """Without what makes no difference to a reader: capitals, spacing, bold, kinds of quotes and dashes."""
    return " ".join(text.translate(SAME).casefold().split())


def has(answer: str, text: str) -> bool:
    """Whether a text is in the answer. A number must be a whole one: 42 is not in 1,042 or 42.5."""
    text = _plain(text)
    before = r"(?<!\d)(?<!\d[.,])" if text[:1].isdigit() else ""
    after = r"(?!\d)(?![.,]\d)" if text[-1:].isdigit() else ""
    return re.search(before + re.escape(text) + after, _plain(answer)) is not None


def _tool(check: str) -> tuple[str, str]:
    name, _, text = check.partition(":")
    return name.strip(), text.strip()


def _made(check: str, calls: list[tuple[str, str, str]], done: bool) -> bool:
    """Whether there was such a call. done: count only calls that worked."""
    name, text = _tool(check)
    return any(
        tool == name and (status == "ok" or not done) and (not text or _plain(text) in _plain(_words(arguments)))
        for tool, arguments, status in calls
    )


def _words(arguments: str) -> str:
    """The arguments as they are meant, not as JSON escapes them."""

    def texts(value: object) -> str:
        if isinstance(value, dict):
            value = list(value.values())
        return " ".join(map(texts, value)) if isinstance(value, list) else str(value)

    with contextlib.suppress(ValueError, RecursionError):
        return texts(json.loads(arguments))
    return arguments


def problems(test: Test, answer: str, calls: list[tuple[str, str, str]]) -> list[str]:
    out = []
    for options in test.contains:
        if not any(has(answer, text) for text in options):
            out.append(f"the answer does not contain {' or '.join(map(repr, options))}")
    out += [f"the answer contains {text!r}" for text in test.lacks if has(answer, text)]
    for check in test.uses:
        if not _made(check, calls, True):
            out.append(f"it did not use {check}" + (" successfully" if _made(check, calls, False) else ""))
    out += [f"it tried to use {check}" for check in test.never_uses if _made(check, calls, False)]
    return out


def check_tools(tests: list[Test], box: Toolbox) -> None:
    """A misspelled tool under never_uses would never be noticed otherwise."""
    prefixes = tuple(f"{name}_" for name in box.cfg.mcp_servers if not box.hub or name in box.hub.failed)
    for test in tests:
        for check in test.uses + test.never_uses:
            name = _tool(check)[0]
            if name not in box.known and not (prefixes and name.startswith(prefixes)):
                raise ConfigError(f"test {test.name!r}: there is no tool {name!r}", "See the names with: llmc tools")


# --- running them ---------------------------------------------------------------


def nobody(*_) -> str:
    """Answers a tool's request for approval."""
    return "nobody"


def attempt(client: Client, model: str, persona: Agent | None, box: Toolbox, test: Test, tick: Callable | None = None, **options) -> Try:
    """Ask once, in a new conversation. tick: called at least about once a second; it may raise to stop."""
    messages = [*agent.system_messages(box.cfg, box, persona), {"role": "user", "content": test.ask}]
    calls: list[tuple[str, str, str]] = []
    trouble = []
    used = usage.Total()

    def done(value: tuple) -> None:
        call, status, _ = value
        calls.append((call["name"], call["arguments"], status))

    try:
        for kind, value in agent.turn(client, model, messages, box, **options):
            if tick:
                tick()
            if kind == "tool_done":
                done(value)
            elif kind == "helper" and value[1] == "tool_done":
                done(value[2])
            elif kind == "usage":
                used.add(value)
                usage.record(box.cfg, value, persona and persona.name)
            elif kind == "truncated":
                trouble = ["the answer was cut off at the token limit"]
    except (ConnectError, TLSError, AuthError, ConfigError):
        raise  # the other tests would fail in the same way
    except LlmcError as e:
        return Try([str(e)], "", calls, used)
    answer = messages[-1]["content"] if messages[-1]["role"] == "assistant" else ""
    if not answer.strip():
        return Try(["it gave no answer" + (", because it reached the token limit" if trouble else "")], "", calls, used)
    answer = "".join(value for _, value in symbols.readable([("text", answer)]))  # as everywhere else
    return Try(trouble + problems(test, answer, calls), answer, calls, used)


# --- the last results -------------------------------------------------------------


def fingerprint(persona: Agent) -> str:
    return hashlib.sha256(json.dumps([persona.body, persona.tools]).encode()).hexdigest()[:16]


def _results(name: str) -> Path:
    return store.folder("test-results") / f"{name}.json"


def past(name: str, file: Path) -> dict[str, Past]:
    """The last result of each test in this file."""
    try:
        data = json.loads(_results(name).read_text("utf-8"))
        if data["file"] != str(file):
            return {}  # another project's tests for an agent with the same name
        return {test: Past(**item) for test, item in data["tests"].items()}
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return {}


def remember(name: str, file: Path, found: dict[str, Past]) -> None:
    data = {"file": str(file), "tests": {test: vars(item) for test, item in found.items()}}
    store._write(_results(name), json.dumps(data, indent=1))


def now(model: str, persona: Agent, tries: list[Try]) -> Past:
    return Past(time.time(), model, fingerprint(persona), sum(not t.problems for t in tries), len(tries))
