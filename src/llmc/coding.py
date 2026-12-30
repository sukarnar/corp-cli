"""Code mode: the model shows a plan, changes files once the user agrees, and every change can be undone."""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field, replace
from pathlib import Path

from . import project
from .agents import Agent
from .errors import LlmcError
from .text import read_text

MODES = ("chat", "agent", "code")
TOOLS = (
    "read_file", "list_files", "search_files", "search_documents", "write_file", "edit_file",
    "run_command", "load_skill", "propose_plan", "run_agent",
    "run_project_tests",
)  # fmt: skip
EDITS = ("write_file", "edit_file")
NOT_FOR_HELPERS = (*EDITS, "save_document", "run_command")  # no plan covers what they do, and no undo
RUN_TESTS = "run_project_tests"
FIXES = 3  # tries to correct a failure, for each request
TEST_TIMEOUT = 600
STEPS = 60  # model replies per request; then the user can let it continue
MAX_BYTES = 2_000_000  # of a file that can be changed, because the original is kept in memory
MAX_LINES = 20_000  # to compare

PROMPT = """\
You are in Code mode: you change the files of a project in the working folder.

1. Look first. Find and read the files that the request is about, and the tests for them.
2. Before the first change, call propose_plan. Do not write the plan as an answer. If the user declines it, change nothing, and ask what should be different.
3. Then carry out the plan. Make the smallest change that does what was asked, in the style of the code around it. Use edit_file for existing files and copy old_text exactly from the file. Use write_file only for new files.
4. Before you change a name or the parameters of a function, search for the places that use it.
5. Read the changed parts again. If the project has tests for them, run those with run_command.
6. Finish with the files you changed, what you changed in each, and what is not tested.

If the user only asks a question, answer it without a plan and without changes."""

AGENTS = (
    "Ask an agent when you need something that you cannot reach yourself, such as the definition of a table. "
    "Do that before you propose the plan if the plan depends on it. Agents cannot change the files of the project: "
    "ask them for facts, and make the changes yourself."
)
HELPER = (
    "You cannot change files or run commands here, even if your instructions say so. "
    "If a file should change, say in your answer what to change."
)

TESTS = (
    "The user set a command that runs the tests of this project: {command}\n"
    "It runs by itself when you finish after changes. To run it earlier, call run_project_tests, not run_command. "
    "If tests fail because of your changes, correct the cause. Never weaken, skip or delete a test to make it pass; "
    "if you think that a test is wrong, say so. If they fail for another reason, such as a missing program, or "
    "failed before your changes, change nothing for it and tell the user."
)
FAILED = (
    "[Automatic message from llmc] The tests of the project failed after your changes:\n\n{result}\n\n"
    "If your changes caused this, correct the cause within the plan. Do not weaken, skip or delete a test. "
    "If something else caused it, change nothing and say what it is."
)

PAUSED = "I stopped here because I reached the limit of steps for one request. The work is not finished."
CONTINUE = "Continue with the work where you stopped."


def helpers(names: list[str], crew: dict[str, Agent]) -> tuple[dict[str, Agent], list[str]]:
    """The agents that Code mode may give work, without tools that change files, and the names that do not exist."""
    found = {
        name: replace(crew[name], tools=tuple(t for t in crew[name].tools if t not in NOT_FOR_HELPERS))
        for name in names
        if name in crew
    }
    return found, [name for name in names if name not in crew]


def is_test(name: str) -> bool:
    """Whether a file looks like a test, judging by its path."""
    *folders, file = name.lower().split("/")
    if any(re.fullmatch(r"tests?|specs?|__tests__", folder) for folder in folders):
        return True
    if re.search(r"[a-z0-9]Tests?\.\w+$", name):  # OrderTest.java
        return True
    return bool(re.match(r"(tests?|conftest)([._-]|$)|ut_", file) or re.search(r"([._-](tests?|spec))(\.\w+)*$", file))


def shorten(output: str, limit: int = 8000) -> str:
    """The output of a test run. What failed is mostly at the end."""
    if len(output) <= limit:
        return output
    first = limit // 5
    return f"{output[:first]}\n[{len(output) - limit} characters left out]\n{output[first - limit:]}"


def missing(names: list[str]) -> str:
    """A warning about names in code_agents, or nothing."""
    return f"code_agents names agents that are not here: {', '.join(names)}" if names else ""


@dataclass
class Change:
    before: bytes | None  # None: the file did not exist
    after: bytes | None  # what the model wrote last
    folders: list[Path] = field(default_factory=list)  # that were made for it, the innermost first
    mixed: bool = False  # someone else also changed it between two changes of the model


def _current(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _lines(data: bytes | None, name: str) -> list[str]:
    return read_text(data, name).splitlines() if data else []


class Changes:
    """What the model changed in one folder, until the user keeps or undoes it. It is not saved."""

    def __init__(self, root: Path):
        self.root = root.resolve()
        self.files: dict[Path, Change] = {}
        self.undone: list[str] = []  # that the model does not know about yet
        self.reports: list[str] = []  # of tests that ran after its last answer
        self.tested: bool | None = None  # whether the tests passed; None: not run since the last change

    def name(self, path: Path) -> str:
        return path.relative_to(self.root).as_posix()

    def protected(self, path: Path) -> bool:
        """Whether a plan does not cover it: .git, .llmc, .vscode and .github hold things that run by themselves,
        and LLMC.md tells the model what to do in later chats."""
        return path.name.lower() == project.NAME.lower() or any(part.startswith(".") for part in path.relative_to(self.root).parts)

    def write(self, path: Path, data: bytes) -> None:
        before = _current(path)
        change = self.files.get(path)
        if before and len(before) > MAX_BYTES:
            raise ValueError(f"{self.name(path)} is too large to change, because it could not be undone")
        if not change:
            folders = []
            for folder in path.parents:
                if folder.exists():
                    break
                folders.append(folder)
            change = self.files[path] = Change(before, before, folders)
        elif before != change.after:
            change.mixed = True
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        change.after = data
        self.tested = None

    def pending(self) -> list[Path]:
        """The files that are not as they were."""
        return [path for path, change in list(self.files.items()) if self._now(path) != change.before]

    @staticmethod
    def _now(path: Path) -> bytes | None:
        try:
            return _current(path)
        except OSError:  # cannot be read just now: show it rather than hide it
            return b"\0"

    def show(self) -> list[dict]:
        return [self._show(path) for path in sorted(self.pending())]

    def _show(self, path: Path) -> dict:
        change, now, name = self.files[path], self._now(path), self.name(path)
        kind = "new" if change.before is None else "deleted" if now is None else "changed"
        added = removed = 0
        try:
            old, new = _lines(change.before, name), _lines(now, name)
            if len(old) + len(new) > MAX_LINES:
                diff = "The file is too long to show the difference."
            else:
                lines = list(difflib.unified_diff(old, new, "before", "now", lineterm=""))[2:]
                added = sum(line.startswith("+") for line in lines)
                removed = sum(line.startswith("-") for line in lines)
                diff = "\n".join(lines) or "Only the line endings are different, or the file is empty."
        except LlmcError:
            diff = "This is not a text file."
        others = change.mixed or now != change.after
        return {
            "name": name, "kind": kind, "added": added, "removed": removed, "diff": diff, "others": others,
            "test": kind != "new" and is_test(name),
        }  # fmt: skip

    def _find(self, names: list[str] | None) -> list[Path]:
        pending = {self.name(path): path for path in self.pending()}
        if names is None:
            return list(pending.values())
        if missing := [n for n in names if n not in pending]:
            raise LlmcError(f"there is no change of {missing[0]!r}", f"Changed: {', '.join(pending) or '(nothing)'}")
        return [pending[n] for n in names]

    def keep(self, names: list[str] | None = None) -> list[str]:
        """Accept changes: they can no longer be undone here."""
        found = self._find(names)
        for path in found:
            del self.files[path]
        return [self.name(path) for path in found]

    def conflicts(self, names: list[str] | None = None) -> list[str]:
        """Files that you or a command changed too. To undo them would lose that."""
        return [self.name(p) for p in self._find(names) if self.files[p].mixed or self._now(p) != self.files[p].after]

    def undo(self, names: list[str] | None = None) -> list[str]:
        """Put files back as they were before the first change."""
        done = []
        for path in self._find(names):
            change, name = self.files[path], self.name(path)
            try:
                if path.resolve() != path:  # a folder on the way became a link since
                    raise LlmcError(f"{name} now leads to another place, so it was not undone")
                if change.before is None:
                    path.unlink(missing_ok=True)
                    for folder in change.folders:
                        try:
                            folder.rmdir()
                        except OSError:  # it holds other files by now
                            break
                else:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(change.before)
            except OSError as e:
                raise LlmcError(f"cannot undo {name}: {e.strerror or e}") from None
            del self.files[path]
            self.tested = None
            self.undone.append(name)
            done.append(name)
        return done

    def news(self) -> str:
        """What the model must know with the next message."""
        text = "".join(f"\n\n[{report}]" for report in self.reports)
        if not self.undone:
            return text
        return text + (
            f"\n\n[I undid your changes to {', '.join(dict.fromkeys(self.undone))}. "
            "Read these files again before you rely on their content.]"
        )

    def tests(self) -> str:
        return {True: "passed", False: "failed", None: "not run"}[self.tested]

    def told(self) -> tuple[int, int]:
        """What news() covers now, for heard()."""
        return len(self.undone), len(self.reports)

    def heard(self, told: tuple[int, int]) -> None:
        """The model got this news."""
        del self.undone[: told[0]]
        del self.reports[: told[1]]


def summary(found: list[dict]) -> str:
    return "\n".join(f"{f['kind']:8} {f['name']}  +{f['added']} -{f['removed']}{'  changes an existing test' if f['test'] else ''}" for f in found)
