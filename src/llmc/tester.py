"""The page of the GUI where the saved questions of an agent are seen, changed and run.

They are the same files as for "llmc test", and they are checked in the same way. A
change replaces the text of one question only, so notes at the other ones stay.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from . import agents, checks, schedule, skills, store
from .editor import change, free, stamp
from .errors import LlmcError
from .text import read_text
from .tools import Toolbox

if TYPE_CHECKING:
    from .gui import Session

HEADER = re.compile(r"[ \t]*\[\[[ \t]*test[ \t]*\]\]")
TIMES = 10


# --- the text of a file -----------------------------------------------------------


def write(test: checks.Test) -> str:
    """One question, as it stands in a file."""
    quoted = lambda value: json.dumps(value, ensure_ascii=False)  # noqa: E731 (TOML has the same escapes)
    lines = ["[[test]]", f"name = {quoted(test.name)}", f"ask = {quoted(test.ask)}"]
    if test.contains:
        lines.append(f"contains = {quoted([one[0] if len(one) == 1 else one for one in test.contains])}")
    lines += [f"{key} = {quoted(getattr(test, key))}" for key in ("lacks", "uses", "never_uses") if getattr(test, key)]
    return "\n".join(lines) + "\n"


def rewrite(text: str, number: int | None, test: checks.Test | None) -> str:
    """The file with one question replaced, removed (test is None) or added (number is None)."""
    if number is None:
        return f"{text.rstrip()}\n\n{write(test)}" if text.strip() else write(test)
    lines = text.splitlines(True)
    starts = [i for i, line in enumerate(lines) if HEADER.match(line)]
    if number >= len(starts):
        raise ValueError
    begin, end = starts[number], (starts + [len(lines)])[number + 1]
    if end < len(lines):  # a note right above the next question belongs to that one
        while end > begin + 1 and lines[end - 1].startswith("#"):
            end -= 1
    new = "" if test is None else write(test) + ("\n" if end < len(lines) else "")
    return "".join(lines[:begin]) + new + "".join(lines[end:])


def _simple(test: checks.Test) -> bool:
    """Whether the form can show it: one text per line, with | between alternatives."""
    texts = [text for options in test.contains for text in options]
    return not any("|" in t for t in texts) and not any("\n" in t for t in texts + test.lacks + test.uses + test.never_uses)


# --- the page -----------------------------------------------------------------------


class Tester:
    def __init__(self, session: Session):
        self.session = session
        self.start = Path.cwd()

    def _agent(self, body: dict) -> agents.Agent:
        return agents.get(self.session.crew, str(body.get("agent") or ""))

    def _box(self, persona: agents.Agent, allow: tuple[str, ...] = ()) -> Toolbox:
        s = self.session
        others = {name: a for name, a in s.crew.items() if name != persona.name}
        return Toolbox(
            s.cfg, s.skills, allow, checks.nobody, persona.tools, others, hub=s.hub, folder=persona.folder, owner=persona.name
        )

    def _source(self, path: Path) -> str:
        return next(source for source, root in skills.locations("tests", self.start) if root == path.parent)

    def act(self, body: dict) -> dict:
        persona, action = self._agent(body), body.get("action")
        if action == "show":
            return self._show(persona)
        with self.session.idle():
            if action == "save":
                return self._save(persona, body)
            if action == "remove":
                return self._remove(persona, body)
        raise LlmcError("unknown action")

    def _show(self, persona: agents.Agent) -> dict:
        shown = {"agent": persona.name, "path": "", "stamp": "", "editable": True, "problem": "", "tests": [], "ask": [], "never": []}
        shown["model"] = persona.model or self.session.model or ""
        shown["works_in"] = str(persona.folder or self.start)
        try:
            box = self._box(persona)
            never = schedule.never(box)
            shown["never"] = sorted(never & set(box.tools))
            shown["ask"] = [
                {"name": name, "about": box.tools[name].description if name in box.tools else "for an agent it gives work to"}
                for name in schedule.alone(box, [])[1] if name not in never
            ]  # fmt: skip
        except LlmcError as e:
            shown["problem"] = f"The agent does not work: {e}"
        if persona.name not in checks.available():
            return shown
        try:
            path, tests, text = self._read(persona.name)
        except LlmcError as e:
            return shown | {"problem": f"{e}. Correct the file by hand.", "editable": False}
        shown |= {"path": str(path), "stamp": stamp(text.encode()), "editable": self._source(path) != "managed"}
        known = checks.past(persona.name, path)
        now = checks.fingerprint(persona)
        for test in tests:
            last = known.get(test.name)
            shown["tests"].append(vars(test) | {
                "simple": _simple(test),
                "last": last and {"time": last.time, "model": last.model, "passed": last.passed, "tries": last.tries,
                                  "changed": last.agent != now},
            })  # fmt: skip
        return shown

    @staticmethod
    def _read(name: str) -> tuple[Path, list[checks.Test], str]:
        path, tests = checks.load(name)
        try:
            return path, tests, read_text(path.read_bytes(), str(path))
        except OSError as e:
            raise LlmcError(f"cannot read {path}: {e.strerror or e}") from None

    def _open(self, name: str, body: dict) -> tuple[Path, list[checks.Test], str]:
        """The file as the page showed it."""
        if name in checks.available():
            path, tests, text = self._read(name)
            if self._source(path) == "managed":
                raise LlmcError("these tests come from IT and cannot be changed here")
        else:
            path, tests, text = store.folder("tests") / f"{name}.toml", [], ""
        if (stamp(text.encode()) if text else "") != body.get("stamp"):
            raise LlmcError("the tests were changed meanwhile", "Close this page and open it again.")
        return path, tests, text

    @staticmethod
    def _number(tests: list[checks.Test], name: object) -> int:
        for number, test in enumerate(tests):
            if test.name == name:
                return number
        raise LlmcError("this test no longer exists")

    def _store(self, path: Path, text: str, wanted: list[checks.Test]) -> None:
        """Write the file, if it then says exactly what was meant."""
        try:
            right = checks.parse(text) == wanted
        except ValueError:
            right = False
        if not right:
            raise LlmcError("llmc cannot make this change", f"Change it by hand in {path}")
        crlf = path.exists() and b"\r\n" in path.read_bytes()
        text = text.replace("\r\n", "\n")
        change(lambda: store._write(path, text.replace("\n", "\r\n") if crlf else text), path)

    def _save(self, persona: agents.Agent, body: dict) -> dict:
        path, tests, text = self._open(persona.name, body)
        item = {"ask": str(body.get("ask") or "").strip()}
        for key in checks.LISTS:
            lines = [line.strip() for line in str(body.get(key) or "").splitlines() if line.strip()]
            if key == "contains":
                lines = [[part.strip() for part in line.split("|") if part.strip()] for line in lines]
            item[key] = lines
        if name := str(body.get("name") or "").strip():
            item["name"] = name
        try:
            [test] = checks.build([item])
        except ValueError as e:
            raise LlmcError(str(e).removeprefix("test 1: ")) from None
        checks.check_tools([test], self._box(persona))
        old = body.get("old")
        number = self._number(tests, old) if old else None
        if any(t.name == test.name for i, t in enumerate(tests) if i != number):
            raise LlmcError(f"there is already a test named {test.name!r}", "Give it another name.")
        wanted = [*tests, test] if number is None else [*tests[:number], test, *tests[number + 1 :]]
        try:
            changed = rewrite(text, number, test)
        except ValueError:
            changed = ""  # refused below
        self._store(path, changed, wanted)
        if number is not None and tests[number] != test:  # the old result says nothing about it
            self._forget(persona.name, path, tests[number].name)
        answer, calls = body.get("answer"), body.get("calls")
        if not isinstance(answer, str) or not isinstance(calls, list):
            return {"problems": []}
        made = [tuple(call) for call in calls if isinstance(call, list) and len(call) == 3 and all(isinstance(c, str) for c in call)]
        return {"problems": checks.problems(test, answer, made)}

    @staticmethod
    def _forget(name: str, path: Path, test: str) -> None:
        known = checks.past(name, path)
        if known.pop(test, None):
            change(lambda: checks.remember(name, path, known), path)

    def _remove(self, persona: agents.Agent, body: dict) -> dict:
        path, tests, text = self._open(persona.name, body)
        number = self._number(tests, body.get("old"))
        self._forget(persona.name, path, tests[number].name)
        if len(tests) == 1:  # a file without questions would be a mistake
            change(lambda: os.replace(path, free(path)), path)
            return {}
        try:
            changed = rewrite(text, number, None)
        except ValueError:
            changed = ""
        self._store(path, changed, tests[:number] + tests[number + 1 :])
        return {}

    # --- running them ---

    def run(self, body: dict, send: Callable[[dict], None]) -> None:
        """Ask the questions, passing events to send. The caller holds the busy lock."""
        s = self.session
        persona = self._agent(body)
        times, allow = body.get("times", 1), body.get("allow") or []
        if type(times) is not int or not 1 <= times <= TIMES or not isinstance(allow, list):
            raise LlmcError("wrong format")
        path, tests = checks.load(persona.name)
        box = self._box(persona, tuple(map(str, allow)))
        checks.check_tools(tests, box)
        if body.get("only"):
            tests = [tests[self._number(tests, body["only"])]]
        model = persona.model or s.model
        if not model:
            raise LlmcError("no model selected", "Choose a model first.")
        s.begin(send, box)
        client = s.active = s.client.fresh()
        options = {key: s.options.get(key) for key in ("temperature", "max_tokens")}
        known = checks.past(persona.name, path)
        try:
            for test in tests:
                s.emit({"type": "testing", "name": test.name})
                last, tries = known.get(test.name), []
                for _ in range(times):
                    tries.append(checks.attempt(client, model, persona, box, test, s.tick, **options))
                    s.tick()  # after a stop, an answer that was cut short is not a result
                result = known[test.name] = checks.now(model, persona, tries)
                change(lambda: checks.remember(persona.name, path, known), path)
                s.emit({
                    "type": "tested", "name": test.name, "passed": result.passed, "tries": result.tries,
                    "was": None if not last else last.passed == last.tries,
                    "answers": [{"problems": t.problems, "answer": t.answer, "tools": [[name, status] for name, _, status in t.calls]}
                                for t in tries],
                })  # fmt: skip
        except LlmcError as e:
            if not s.stopping.is_set():
                s.emit({"type": "error", "text": str(e), "hint": e.hint})
        finally:
            s.active = s.trial = None
            if s.hub:
                s.hub.pictures()  # or the next chat would show them
