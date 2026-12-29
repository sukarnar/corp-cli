"""The part of the Skills page where the evals of a skill are seen, changed and run.

It is the same file and the same evaluation as for "llmc eval". A change touches one eval
only, and keeps settings of it that llmc does not know.
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import re
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from . import agents, evals, schedule, skills, store
from .editor import change, free, stamp
from .errors import LlmcError
from .skills import Skill
from .text import read_text

if TYPE_CHECKING:
    from .gui import Session

TIMES = 10
MAX_UPLOAD = 20_000_000


class Evaluator:
    def __init__(self, session: Session):
        self.session = session

    def _skill(self, body: dict) -> Skill:
        return skills.get(self.session.skills, str(body.get("skill") or ""))

    def _agent(self, body: dict) -> agents.Agent | None:
        return agents.get(self.session.crew, str(body["agent"])) if body.get("agent") else None

    def act(self, body: dict) -> dict:
        skill, action = self._skill(body), body.get("action")
        if action == "show":
            return self._show(skill, self._agent(body))
        with self.session.idle():
            if skill.source == "managed":
                raise LlmcError("this skill comes from IT and cannot be changed here")
            if action == "save":
                return self._save(skill, body)
            if action == "remove":
                return self._remove(skill, body)
        raise LlmcError("unknown action")

    # --- the file ---

    @staticmethod
    def _read(skill: Skill) -> tuple[bytes, dict]:
        """The file and what is in it, or nothing if there is none."""
        path = evals.file_of(skill)
        if not path.exists():
            return b"", {"skill_name": skill.name, "evals": []}
        evals.load(skill)  # says what is wrong with it
        try:
            data = path.read_bytes()
        except OSError as e:
            raise LlmcError(f"cannot read {path}: {e.strerror or e}") from None
        return data, json.loads(read_text(data, str(path)))

    def _show(self, skill: Skill, persona: agents.Agent | None) -> dict:
        s = self.session
        shown = {
            "skill": skill.name, "path": str(evals.file_of(skill)), "stamp": "", "editable": skill.source != "managed", "problem": "",
            "evals": [], "agents": list(s.crew), "agent": persona and persona.name, "ask": [], "never": [], "files": [],
            "model": (persona and persona.model) or s.model or "", "previous": None, "last": evals.last(skill.name),
        }  # fmt: skip
        try:
            shown["previous"] = evals.previous(skill)[1]
        except (LlmcError, OSError):
            pass
        inputs = skill.folder / "evals" / "files"
        shown["files"] = [p.relative_to(skill.folder).as_posix() for p in sorted(inputs.rglob("*")) if p.is_file()][:200]
        try:
            with tempfile.TemporaryDirectory(prefix="llmc-") as folder:
                box = evals.toolbox(s.cfg, persona, s.hub if persona else None, Path(folder), skill)
                never = schedule.never(box)
                shown["never"] = sorted(never & set(box.tools))
                shown["ask"] = [
                    {"name": name, "about": box.tools[name].description}
                    for name in schedule.alone(box, list(evals.WRITERS))[1] if name not in never
                ]  # fmt: skip
        except LlmcError as e:
            shown["problem"] = f"The agent does not work: {e}"
        try:
            data, content = self._read(skill)
        except LlmcError as e:
            return shown | {"problem": f"{e}. Correct the file by hand.", "editable": False}
        shown["stamp"] = stamp(data) if data else ""
        for number, item in enumerate(content["evals"], 1):
            shown["evals"].append({
                "id": self._id(item, number), "prompt": item["prompt"].strip(), "expected": item.get("expected_output", "").strip(),
                "assertions": [" ".join(a.split()) for a in item.get("assertions", item.get("expectations", []))],
                "files": item.get("files", []),
            })  # fmt: skip
        return shown

    @staticmethod
    def _id(item: dict, number: int) -> str:
        return " ".join(str(item.get("id", number)).split())[:60]  # as in evals.load

    def _open(self, skill: Skill, body: dict) -> dict:
        """The file as the page showed it."""
        data, content = self._read(skill)
        if (stamp(data) if data else "") != body.get("stamp"):
            raise LlmcError("the evals were changed meanwhile", "Go back and open them again.")
        return content

    def _find(self, content: dict, name: object) -> int:
        for number, item in enumerate(content["evals"], 1):
            if self._id(item, number) == name:
                return number - 1
        raise LlmcError("this eval no longer exists")

    @staticmethod
    def _store(skill: Skill, content: dict) -> None:
        path = evals.file_of(skill)
        change(lambda: store._write(path, json.dumps(content, indent=2, ensure_ascii=False) + "\n"), path)

    def _save(self, skill: Skill, body: dict) -> dict:
        content = self._open(skill, body)
        items = content["evals"]
        old, names = body.get("old"), body.get("files", [])
        number = self._find(content, old) if old else len(items)
        name = " ".join(str(body.get("id") or "").split())
        if len(name) > 60:
            raise LlmcError("the name is too long", "Use at most 60 characters.")
        if not name:
            raise LlmcError("Give it a short name.")
        if any(evals._slug(self._id(other, n)) == evals._slug(name) for n, other in enumerate(items, 1) if n != number + 1):
            raise LlmcError(f"there is already a task named {name!r}, or nearly so", "Give it another name.")
        if not isinstance(names, list):
            raise LlmcError("wrong format")
        item = dict(items[number]) if old else {}
        if not old or name != old:
            item["id"] = name
        item["prompt"] = str(body.get("prompt") or "").strip()
        item["expected_output"] = str(body.get("expected") or "").strip()
        lines = [" ".join(line.split()) for line in str(body.get("assertions") or "").splitlines() if line.strip()]
        item["expectations" if "expectations" in item and "assertions" not in item else "assertions"] = lines
        uploads = self._uploads(body.get("uploads", []))
        item["files"] = list(dict.fromkeys([*names, *(f"evals/files/{short}" for short in uploads)]))
        wanted = content | {"evals": [*items[:number], item, *items[number + 1 :]]}
        new: list[Path] = []
        try:
            for short, data in uploads.items():
                path = skill.folder / "evals" / "files" / short
                if path.exists():
                    if path.read_bytes() == data:
                        continue
                    raise LlmcError(f"there is already another file {short}", "Rename yours, or remove the old one from the folder of the skill.")
                path.parent.mkdir(parents=True, exist_ok=True)
                new.append(path)
                path.write_bytes(data)
            evals._cases(wanted, skill.folder)
            self._store(skill, wanted)
        except (LlmcError, ValueError, OSError) as e:
            for path in new:
                path.unlink(missing_ok=True)
            if isinstance(e, LlmcError):
                raise
            text = str(e) if isinstance(e, ValueError) else f"cannot save the files: {e.strerror or e}"
            raise LlmcError(text.removeprefix(f"eval {name}: ")) from None
        return {}

    @staticmethod
    def _uploads(items: object) -> dict[str, bytes]:
        found = {}
        if not isinstance(items, list):
            raise LlmcError("wrong format")
        for item in items:
            name = str(item.get("name") or "") if isinstance(item, dict) else ""
            if not name or re.search(r'[<>:"/\\|?*\x00-\x1f]', name) or name.startswith(".") or name != name.rstrip(". "):
                raise LlmcError(f"{name!r} is not a usable file name")
            try:
                found[name] = base64.b64decode(str(item.get("data") or ""), validate=True)
            except (binascii.Error, ValueError):
                raise LlmcError("wrong format") from None
            if len(found[name]) > MAX_UPLOAD:
                raise LlmcError(f"{name} is larger than {MAX_UPLOAD // 1_000_000} MB")
        return found

    def _remove(self, skill: Skill, body: dict) -> dict:
        content = self._open(skill, body)
        number = self._find(content, body.get("old"))
        rest = content["evals"][:number] + content["evals"][number + 1 :]
        path = evals.file_of(skill)
        if rest:
            self._store(skill, content | {"evals": rest})
        else:  # a file without evals would be a mistake
            change(lambda: os.replace(path, free(path)), path)
        return {}

    # --- running them ---

    def run(self, body: dict, send: Callable[[dict], None]) -> None:
        """Do the tasks, passing events to send. The caller holds the busy lock."""
        s = self.session
        skill, persona = self._skill(body), self._agent(body)
        times, allow = body.get("times", 1), body.get("allow") or []
        if type(times) is not int or not 1 <= times <= TIMES or not isinstance(allow, list):
            raise LlmcError("wrong format")
        cases = evals.load(skill)
        if body.get("only"):
            cases = [c for c in cases if c.id == body["only"]]
            if not cases:
                raise LlmcError("this eval no longer exists")
        old = evals.previous(skill)[0] if body.get("previous") else None
        model = (persona and persona.model) or s.model
        if not model:
            raise LlmcError("no model selected", "Choose a model first.")
        client = s.client.fresh()
        options = {key: s.options.get(key) for key in ("temperature", "max_tokens")}
        work = evals.Evaluation(
            s.cfg, client, model, skill, old, persona, s.hub if persona else None, tuple(map(str, allow)), bool(body.get("find")),
            str(body.get("grader") or "") or None, options,
        )  # fmt: skip
        s.begin(send)
        s.active = client

        def watch(box) -> None:
            s.trial = box
            if s.stopping.is_set():
                box.cancel()

        work.watch = watch
        try:
            for case in cases:
                for number in range(1, times + 1):
                    for side in work.sides:
                        s.emit({"type": "evaluating", "case": case.id, "side": side, "number": number})
                        run = work.run(case, side, number, s.tick)
                        s.emit({"type": "evaluated", "rate": run.rate} | vars(run) | {"grades": [vars(g) for g in run.grades]})
        except LlmcError as e:
            if not s.stopping.is_set():
                s.emit({"type": "error", "text": str(e), "hint": e.hint})
        finally:
            s.active = s.trial = None
            if s.hub:
                s.hub.pictures()  # or the next chat would show them
            if work.folder:
                always, never = work.telling()
                s.emit({
                    "type": "benchmark", "summary": work.benchmark()["run_summary"], "other": work.other, "always": always,
                    "never": never, "folder": str(work.folder), "model": model, "grader": work.grader,
                })  # fmt: skip
