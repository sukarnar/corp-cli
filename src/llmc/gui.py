"""The graphical interface: a web page served to this computer only.

Any website open in the browser, and other users of this computer, can try to
reach a local port. So the server listens on 127.0.0.1 only, checks the Host
header, and every API call needs a random token that only the opened page has.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import hmac
import json
import os
import secrets
import sys
import threading
import webbrowser
from collections.abc import Callable, Iterator
from dataclasses import fields, replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import __version__, activity, agent, agents, coding, context, doctor, documents, manual, notes, office, project, skills as skill_files, store, symbols, usage, window
from .client import Client
from .config import Config
from .editor import Editor, stamp
from .errors import LlmcError
from .evaluator import Evaluator
from .folders import Folders, keep_paths
from .mcp import Hub
from .planner import Planner
from .settings import Settings
from .share import Sharer
from .skill_editor import SkillEditor
from .skills import Skill, get
from .tester import Tester
from .tools import Toolbox

WEB = Path(__file__).parent / "web"
PAGES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/icon.ico": ("icon.ico", "image/x-icon"),
}
MAX_BODY = 140_000_000  # recordings of 100 MB, as base64
CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; "
    "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)


# A browser passes on the name and content of an attached file, never its place.
ATTACHED = (
    "The attached files are copies, and where the originals are is unknown. To change one, "
    "first find the original in the working folder with your tools, and edit it there. If it is "
    "not there, do not write a new file: say that you cannot reach it, and show the change."
)


SILENCE = "(no speech found)"
CODE = "/code"  # among the toolboxes of the agents, whose names have no slash


class Stopped(Exception):
    pass


class BadRequest(Exception):
    pass


class Session:
    """The open conversation, and its settings. A page reload shows it again."""

    def __init__(
        self,
        cfg: Config,
        skills: dict[str, Skill],
        allow: tuple[str, ...],
        options: dict,
        crew: dict[str, agents.Agent] | None = None,
        start_agent: str | None = None,
        start_model: str | None = None,
        hub: Hub | None = None,
        warnings: list[str] | None = None,
        planner: Planner | None = None,
        code: bool = False,
    ):
        # About agent files that were skipped, and MCP servers that did not start.
        self.agent_warnings = warnings or []
        self.hub_warnings = hub.warnings() if hub else []
        self.warnings = self.agent_warnings + self.hub_warnings
        self.hub = hub
        self.lost = ""  # about an agent that can no longer be used
        self.planner = planner or Planner(cfg, skills, hub)
        self.editor = Editor(self)
        self.skill_editor = SkillEditor(self)
        self.sharer = Sharer(self)
        self.tester = Tester(self)
        self.evaluator = Evaluator(self)
        self.settings = Settings(self)
        self.folders = Folders(self)
        self.trial: Toolbox | None = None  # of the agent being tested
        self.cfg = cfg
        self.skills = skills
        self.options = options
        self.client = Client(replace(cfg))  # loads certificates once; asks for a key password if needed
        self.speech = self.client.for_audio()
        self.active: Client | None = None
        self.crew = crew or {}
        self.allow = allow
        self.agent: agents.Agent | None = None
        self.coding = code  # Code mode, which is used without an agent
        self.changes = coding.Changes(Path.cwd())  # by the model in Code mode
        self.changes_elsewhere = {self.changes.root: self.changes}  # by folder, for when the user comes back
        self.boxes = self._boxes()
        self.box = self.boxes[CODE if code else None]
        self.model = cfg.model
        self.image_model = cfg.image_model
        self.audio_model = cfg.audio_model
        self.use_tools = cfg.use_tools
        self.saved = store.Chat()
        self.saving = cfg.history
        self.gauge = context.Gauge()
        self.busy = threading.Lock()
        self.stopping = threading.Event()
        self.send: Callable[[dict], None] = lambda event: None
        self.question: dict | None = None
        self.answered = threading.Event()
        if start_agent:
            self._choose(start_agent)
            self.model = start_model or self.model

    @property
    def messages(self) -> list[dict]:
        return self.saved.messages

    @property
    def log(self) -> list[dict]:
        """What the page shows."""
        return self.saved.log

    def state(self) -> dict:
        return {
            "version": __version__,
            "server": self.cfg.base_url,
            "folder": str(self.box.root),
            "own_folder": bool(self.agent and self.agent.folder),
            "model": self.model,
            "use_tools": self.use_tools,
            "mode": self.mode,
            "tools": [{"name": t.name, "about": t.description} for t in self.box.tools.values()],
            "agent": self.agent.name if self.agent else None,
            "warnings": self.warnings + ([self.code_warning] if self.coding and self.code_warning else []),
            "project_notes": project.read(self.box.root).about(),
            "test_command": self.cfg.test_command(self.changes.root) or "",
            "tests_off": coding.RUN_TESTS in self.cfg.disabled_tools,
            "code_agents": list(self.boxes[CODE].crew) if "run_agent" in self.boxes[CODE].tools else [],
            "agents": [
                {"name": a.name, "about": a.description, "source": a.source}
                for a in self.crew.values()
            ],
            "skills": [
                {"name": s.name, "about": s.description, "source": s.source}
                for s in self.skills.values()
            ],
            "busy": self.busy.locked(),
            "log": list(self.log),
        }

    def models(self) -> dict:
        names = self.client.fresh().choices()
        if not self.model and len(names) == 1:
            self.model = names[0]
        return {
            "models": names,
            "model": self.model,
            "image_model": self.image_model,
            "audio_model": self.audio_model,
        }

    def check(self) -> dict:
        lines = list(doctor.settings(self.cfg))
        error = None
        try:
            for line in doctor.connection(self.client.fresh()):
                lines.append(line)
        except LlmcError as e:
            error = {"text": str(e), "hint": e.hint}
        return {"lines": lines, "error": error}

    def activity(self) -> dict:
        """The latest tool calls, newest first."""
        found = activity.entries(30)[-200:]
        return {"on": self.cfg.records_activity, "entries": [activity.readable(e) for e in reversed(found)]}

    def _boxes(self) -> dict[str | None, Toolbox]:
        plain = tuple(t for t in self.allow if t not in ("propose_plan", coding.RUN_TESTS))
        helpers, absent = coding.helpers(self.cfg.code_agents, self.crew)
        self.code_warning = coding.missing(absent)
        usable = {t for t in coding.TOOLS if t != "run_agent"}
        if not self.cfg.test_command(self.changes.root):
            usable.discard(coding.RUN_TESTS)
        if "run_agent" not in self.cfg.disabled_tools:
            usable |= {t for a in helpers.values() for t in a.tools if t != "run_agent"}
        code = tuple(t for t in self.allow if t in usable and t not in self.cfg.disabled_tools)
        return {
            None: Toolbox(self.cfg, self.skills, plain, ask=self._ask, crew=self.crew, hub=self.hub),
            CODE: Toolbox(self.cfg, self.skills, code, ask=self._ask, changes=self.changes, crew=helpers, hub=self.hub),
        }

    @property
    def mode(self) -> str:
        return "code" if self.coding else "agent" if self.agent or self.use_tools else "chat"

    @property
    def toolbox(self) -> Toolbox | None:
        """The tools of the current mode."""
        return None if self.mode == "chat" else self.box

    @contextlib.contextmanager
    def idle(self) -> Iterator[None]:
        """No reply may be written meanwhile, or begin."""
        if not self.busy.acquire(blocking=False):
            raise LlmcError("a reply is being written", "Stop it first, or wait until it is done.")
        try:
            yield
        finally:
            self.busy.release()

    def refresh(self) -> bool:
        """Read the agent and skill files again. Return whether something changed.

        Tools approved for the whole session then ask again: an agent may have become another one."""
        if not self.busy.acquire(blocking=False):
            return False  # the next time
        try:
            return self._reread()
        finally:
            self.busy.release()

    def use(self, cfg: Config, client: Client) -> None:
        """Go on with other settings. The caller sees to it that no reply is being written."""
        changed = {f.name for f in fields(cfg) if getattr(self.cfg, f.name) != getattr(cfg, f.name)}
        for name in changed:  # in place, because the schedules use the same object
            setattr(self.cfg, name, getattr(cfg, name))
        for name in changed & {"image_model", "audio_model"}:
            setattr(self, name, getattr(cfg, name))
        if changed & {"base_url", "models", "model_names", "model"}:  # what was chosen may not exist there
            self.model = (self.agent and self.agent.model) or cfg.model
        self.client, self.speech = client, client.for_audio()
        self.gauge = context.Gauge()

    def move(self, folder: Path) -> None:
        """Work in another folder. The caller sees to it that no reply is being written.

        It is the current folder of the whole program, as if llmc had been started there."""
        keep_paths(self)
        old = Path.cwd()
        try:
            os.chdir(folder)
            self._changes_here()
            self._reread(always=True)
        except OSError as e:
            raise LlmcError(f"cannot work in {folder}: {e.strerror or e}") from None
        except LlmcError:
            os.chdir(old)
            self._changes_here()
            raise
        self.editor.start = self.tester.start = self.planner.folder = Path.cwd()

    def _changes_here(self) -> None:
        root = Path.cwd().resolve()
        self.changes = self.changes_elsewhere.setdefault(root, coding.Changes(root))

    def connect(self, again: bool) -> None:
        """Use the servers in cfg now. The caller sees to it that no reply is being written."""
        before = set(self.hub.servers) if self.hub else set()
        if not self.hub:
            self.hub = self.planner.hub = Hub(self.cfg)
        self.hub.update(self.cfg, again)
        offered = {name for name, _, _ in self.hub.offered()}
        prefixes = tuple(f"{name}_" for name in before | set(self.hub.servers))
        self.allow = tuple(t for t in self.allow if t in offered or not (prefixes and t.startswith(prefixes)))
        self.warnings = [w for w in self.warnings if w not in self.hub_warnings]
        self.hub_warnings = self.hub.warnings()
        self.warnings += self.hub_warnings
        self._reread(always=True)

    def _reread(self, always: bool = False) -> bool:
        crew, warnings = agents.discover()
        found = skill_files.discover()[0]
        if not always and (crew, warnings, found) == (self.crew, self.agent_warnings, self.skills):
            return False
        old, model, before = self.agent, self.model, (self.crew, self.skills)
        self.crew, self.skills = crew, found
        try:
            self.boxes = self._boxes()
        except LlmcError:  # such as --allow for a tool that only a removed agent had
            self.crew, self.skills = before
            raise
        self.warnings = warnings + [w for w in self.warnings if w not in self.agent_warnings and w != self.lost]
        self.agent_warnings = warnings
        self.planner.skills = found
        try:
            self._choose(old.name if old and old.name in crew else None)
        except LlmcError as e:  # it no longer works, for example without its folder
            self._choose(None)
            self.lost = f"The agent {old.name} cannot be used: {e}"
            self.warnings = [*self.warnings, self.lost]
        if old and self.agent and self.agent.model == old.model:
            self.model = model  # keep what the user chose since
        return True

    def _choose(self, name: str | None) -> None:
        """Switch agent. Each has its own toolbox, so "always allow" is not shared."""
        chosen = agents.get(self.crew, str(name)) if name else None
        key = chosen.name if chosen else None
        if key not in self.boxes:
            others = {name: a for name, a in self.crew.items() if name != key}
            usable = set(chosen.tools)
            if "run_agent" in usable:
                usable |= {t for a in others.values() for t in a.tools}
            self.boxes[key] = Toolbox(
                self.cfg,
                self.skills,
                tuple(t for t in self.allow if t in usable),
                ask=self._ask,
                only=chosen.tools,
                crew=others,
                hub=self.hub,
                folder=chosen.folder,
                owner=key,
            )
        self.coding = self.coding and not chosen
        self.agent, self.box = chosen, self.boxes[CODE if self.coding else key]
        if chosen and chosen.model:
            self.model = chosen.model

    def change(self, body: dict) -> dict:
        if "agent" in body:
            if not self.busy.acquire(blocking=False):
                raise BadRequest("stop the current reply first")
            try:
                self._choose(body["agent"])
            finally:
                self.busy.release()
        if "mode" in body:
            if body["mode"] not in coding.MODES:
                raise BadRequest(f"the mode must be one of: {', '.join(coding.MODES)}")
            if not self.busy.acquire(blocking=False):
                raise BadRequest("stop the current reply first")
            try:
                self._switch(body["mode"])
            finally:
                self.busy.release()
        if "use_tools" in body:
            self.use_tools = bool(body["use_tools"])
        if model := body.get("model"):
            self.model = str(model)
        if model := body.get("image_model"):
            self.image_model = str(model)
        if model := body.get("audio_model"):
            self.audio_model = str(model)
        return {}

    def _switch(self, mode: str) -> None:
        self.coding = mode == "code"
        self.use_tools = mode == "agent"
        self._choose(self.agent.name if self.agent and mode == "agent" else None)

    def changed(self) -> dict:
        """What the model changed in Code mode, for the user to review."""
        return {"files": self.changes.show(), "folder": str(self.changes.root), "tests": self._tests()}

    def _tests(self) -> str:
        """Whether the tests passed: "passed", "failed", "not run", or nothing if they are not set."""
        return self.changes.tests() if coding.RUN_TESTS in self.boxes[CODE].tools else ""

    def project_notes(self, body: dict) -> dict:
        """Show or save LLMC.md of the working folder."""
        root = self.box.root
        if body.get("action") == "show":
            data = project.raw(root)
            if data is not None and (notes := project.read(root)).problem and not notes.text:
                raise LlmcError(notes.problem)
            text = project.read(root).text
            return {"text": text, "stamp": stamp(data or b""), "path": str(root / project.NAME), "limit": project.LIMIT}
        text = body.get("text")
        if body.get("action") != "save" or not isinstance(text, str):
            raise BadRequest("wrong format")
        with self.idle():
            if stamp(project.raw(root) or b"") != body.get("stamp") or body.get("path") != str(root / project.NAME):
                raise LlmcError("the notes were changed meanwhile", "Copy your text, close this window and open it again.")
            project.save(root, text)
        return {}

    def set_tests(self, body: dict) -> dict:
        """Set the command that runs the tests of the working folder."""
        with self.idle():
            self.settings.test_command(self.changes.root, body.get("command"))
        return {}

    def review(self, body: dict) -> dict:
        """Keep or undo changes. files: names, or none for all of them."""
        names = body.get("files")
        if names is not None and not (isinstance(names, list) and all(isinstance(n, str) for n in names)):
            raise BadRequest("wrong list of files")
        with self.idle():
            if body.get("action") == "keep":
                self.changes.keep(names)
            elif body.get("action") == "undo":
                others = self.changes.conflicts(names)
                if others and not body.get("force"):
                    return self.changed() | {"others": others}  # the page asks first
                self.changes.undo(names)
            else:
                raise BadRequest("the action must be keep or undo")
        return self.changed()

    def clear(self, _: dict) -> dict:
        if not self.busy.acquire(blocking=False):
            raise BadRequest("stop the current reply first")
        try:
            self.saved = store.Chat()
            self.saving = self.cfg.history
        finally:
            self.busy.release()
        return {}

    def fullness(self) -> dict | None:
        """How many tokens the chat takes, about, and how many the model can take in."""
        if not self.messages:
            return None
        box = self.toolbox
        messages = agent.system_messages(self.cfg, box, self.agent) + self.messages
        used, limit = self.gauge.tokens(messages, box and box.schemas()), self.client.known_size(self.model or "")
        return {"used": used, "limit": limit, "full": bool(limit and used > context.WARN_AT * limit)}

    def library(self) -> dict:
        """The saved chats and prompts."""
        return {
            "history": self.cfg.history,
            "current": self.saved.info.id,
            "context": self.fullness(),
            "changed": len(self.changes.pending()),
            "tests": self._tests(),
            "chats": [vars(info) for info in store.recent()],
            "prompts": [{"name": n, "text": t} for n, t in store.prompts().items()],
            "closed": store.closed_regions(),
        }

    def search(self, body: dict) -> dict:
        """The saved chats that contain some words."""
        text = body.get("text")
        if not isinstance(text, str):
            raise BadRequest("wrong format")
        found = store.search(text[:200])
        return {"chats": [vars(info) | {"place": place} for info, place in found], "words": store.wanted(text[:200]), "most": store.SHOWN}

    def open(self, body: dict) -> dict:
        """Continue a saved chat, with the agent it used."""
        if not self.busy.acquire(blocking=False):
            raise BadRequest("stop the current reply first")
        try:
            chat = store.load(str(body.get("id") or "-"))
            notes, place = [], ""
            if chat.messages and chat.info.server != self.cfg.base_url:
                notes.append(
                    f"This chat was held with {chat.info.server}. "
                    f"Your next message sends all of it to {self.cfg.base_url}."
                )
            if chat.info.agent and chat.info.agent not in self.crew:
                notes.append(f"The agent {chat.info.agent} of this chat no longer exists.")
                self._choose(None)
            else:
                self.coding = chat.mode == "code"
                self._choose(chat.info.agent)
            self.saved, self.saving = chat, self.cfg.history
            if chat.folder and not (self.agent and self.agent.folder) and Path(chat.folder) != Path.cwd():
                place = chat.folder
        finally:
            self.busy.release()
        return {"notes": notes, "folder": place}

    def forget(self, body: dict) -> dict:
        chat_id = str(body.get("id") or "-")
        if chat_id == self.saved.info.id:
            self.clear({})
        store.delete(chat_id)
        return {}

    def save_prompt(self, body: dict) -> dict:
        store.save_prompt(str(body.get("name") or ""), str(body.get("text") or ""))
        return {}

    def delete_prompt(self, body: dict) -> dict:
        store.delete_prompt(str(body.get("name") or ""))
        return {}

    def regions(self, body: dict) -> dict:
        """Remember which parts of the side panel are folded. The browser forgets: the port changes."""
        store.save_closed_regions(body.get("closed"))
        return {}

    def theme(self, body: dict) -> dict:
        store.save_theme(body.get("theme"))
        return {}

    def export(self, body: dict) -> dict:
        """A reply as a Word or Excel file, for the page to save."""
        kind = str(body.get("kind"))
        if kind not in ("docx", "xlsx"):
            raise BadRequest("the kind must be docx or xlsx")
        return {"data": base64.b64encode(office.write(str(body.get("text") or ""), f"answer.{kind}")).decode()}

    def _save(self) -> None:
        if not self.saving:
            return
        self.saved.mode = "code" if self.coding else ""
        try:
            self.saved.save(self.cfg.base_url, self.model, self.agent.name if self.agent else None)
        except OSError as e:
            self.saving = False
            self._show({"type": "error", "text": f"This chat is not being saved: {e}", "hint": None})

    def stop(self, _: dict | None = None) -> dict:
        if self.busy.locked():
            self.stopping.set()
            self.answered.set()
            for box in filter(None, (self.box, self.trial)):
                box.cancel()
            if self.active:
                self.active.abort()
        return {}

    def answer(self, body: dict) -> dict:
        question = self.question
        if not question or body.get("id") != question["id"]:
            raise BadRequest("this question is no longer open")
        if body.get("answer") not in ("yes", "no", "always"):
            raise BadRequest("the answer must be yes, no or always")
        question["answer"] = body["answer"]
        self.answered.set()
        return {}

    def _ask(self, name: str, details: str, repeatable: bool) -> str:
        question = {
            "type": "approval",
            "id": secrets.token_hex(8),
            "tool": name,
            "details": details,
            "repeatable": repeatable,
            "answer": None,
        }
        self.answered.clear()
        self.question = question
        self._show(question)
        while not self.stopping.is_set() and not self.answered.wait(1):
            self.emit({"type": "ping"})  # notices when the page has been closed
        self.question = None
        if self.stopping.is_set() or not question["answer"]:
            question["answer"] = "no"
        return question["answer"]

    def begin(self, send: Callable[[dict], None], trial: Toolbox | None = None) -> None:
        """Get ready for work that can be stopped, passing events to send."""
        self.send, self.trial = send, trial
        self.stopping.clear()
        for box in filter(None, (self.box, trial)):
            box.reset()

    def tick(self) -> None:
        """Ends work that was stopped, or whose page has been closed."""
        self.emit({"type": "ping"})
        if self.stopping.is_set():
            raise LlmcError("stopped")

    def emit(self, event: dict) -> None:
        try:
            self.send(event)
        except OSError:  # the page is gone: end the turn
            self.stop()

    def _show(self, event: dict) -> None:
        self.saved.add(event)
        self.emit(event)

    def chat(self, body: dict, send: Callable[[dict], None]) -> None:
        """Run one turn, passing events to send. The caller holds the busy lock."""
        self.begin(send)
        self.active = client = self.client.fresh()
        if body.get("compact"):
            self._compact(client)
            return
        before = len(self.messages)
        box = self.toolbox
        if body.get("continue"):
            if not (box and box.tools):
                raise BadRequest("choose Agent or Code first, because this work needs tools")
        elif box:
            box.new_task()
        picture = bool(body.get("picture"))
        if picture and (body.get("files") or body.get("skill") or body.get("audio")):
            raise BadRequest("a picture is made from text only")
        recordings = self._recordings(body)
        meeting = bool(body.get("notes"))
        if meeting and (picture or body.get("skill") or not (recordings or body.get("files"))):
            raise BadRequest("meeting notes are written from recordings or transcripts only")
        files = body.get("files") or []
        tools = bool(box and box.tools and files)
        if recordings and isinstance(files, list):  # their text comes later
            body = body | {"files": files + [{"name": name, "text": ""} for name, _ in recordings]}
        text, shown = self._request_text(body, tools)
        if picture:
            shown["picture"] = self.image_model
        self._show({"type": "user", **shown})
        self._save()  # now, so the prompt is kept even if the reply never comes
        try:
            if picture:
                self._picture(client, text)
                return
            if recordings:
                self.active = self.speech.fresh()
                heard = self._transcribe(self.active, recordings)
                self.active = client
                if not meeting and not files and not body.get("skill") and not body.get("text", "").strip():
                    # Nothing was asked, so the text is the answer. It can be discussed next.
                    request = f"Transcribe {', '.join(shown['files'])}."
                    self.messages.append({"role": "user", "content": request})
                    answer = "\n\n".join(f["text"] for f in heard)
                    self.messages.append({"role": "assistant", "content": answer})
                    return
                text, _ = self._request_text(body | {"files": files + heard}, tools)
            if not self.model:
                raise LlmcError("no model selected", "Choose a model first.")
            if meeting:
                self._meeting(client, [*(heard if recordings else []), *files], body.get("text") or "", shown["files"])
                return
            system = agent.system_messages(self.cfg, box, self.agent)
            told = self.changes.told()
            messages = system + self.messages + [
                {"role": "user", "content": text + (self.changes.news() if self.coding else "")}
            ]
            answered, paused = False, 0
            total = usage.Total()
            events = agent.turn(client, self.model, messages, box, self.gauge, pause=True, **self.options)
            for kind, value in symbols.readable(events):
                if self.stopping.is_set():
                    raise Stopped
                if kind == "waiting":
                    answered = False
                    self.emit({"type": "waiting"})
                elif kind == "idle":
                    self.emit({"type": "ping"})  # notices when the page has been closed
                elif kind in ("text", "thinking"):
                    answered = answered or kind == "text"
                    self._show({"type": kind, "text": value})
                elif kind == "truncated":
                    self._show({"type": "note", "text": "The reply was cut off at the token limit."})
                elif kind == "usage":
                    total.add(value)
                    usage.record(self.cfg, value, self.agent and self.agent.name)
                elif kind == "trimmed":
                    text = f"Shortened {value} old tool result{'s' if value > 1 else ''} to save space."
                    self._show({"type": "note", "text": text})
                elif kind == "paused":
                    paused = value
                elif kind == "tests":
                    answered = True  # the changes are made, even if the model says nothing about them
                    self._show({"type": "note", "text": value})
                elif kind == "checklist":
                    self._show({"type": kind, "steps": value})
                elif kind == "unticked":
                    self._show({"type": "note", "text": value})
                elif kind in ("tool", "tool_done"):
                    self._show_tool(kind, value)
                elif kind == "helper":
                    name, inner, detail = value
                    self._show_tool(inner, detail, name)
            if self.stopping.is_set():
                raise Stopped
            if answered or paused:
                self.saved.messages = messages[len(system) :]
                if self.coding:
                    self.changes.heard(told)
            else:
                self._show({"type": "note", "text": "The model returned no text."})
            if total:
                self._show({"type": "usage", "text": str(total)})
            if paused:  # last, because the page puts a button to go on under it
                self._show({"type": "paused", "text": f"Paused after {paused} steps. The work may not be finished."})
        except (Stopped, LlmcError) as e:
            del self.messages[before:]
            if self.stopping.is_set():
                note = "Stopped." if picture else (
                    "Stopped. The model will not remember this turn. Finished actions stay done."
                )
                self._show({"type": "note", "text": note})
            else:
                self._show({"type": "error", "text": str(e), "hint": getattr(e, "hint", None)})
        finally:
            self.active = None
            self._save()

    def _meeting(self, client: Client, sources: list[dict], about: str, names: list[str]) -> None:
        """Notes from recordings and transcripts, which can be discussed next."""
        text = notes.join([(f["name"], f["text"]) for f in sources if f["text"] != SILENCE])
        options = {"max_tokens": self.options.get("max_tokens"), "temperature": self.options.get("temperature")}
        self.emit({"type": "waiting"})
        for kind, value in notes.write(client, self.model, text, about, **options):
            if self.stopping.is_set():
                raise Stopped
            if kind == "usage":
                usage.record(self.cfg, value, None)
            elif kind == "notes":
                self._show({"type": "text", "text": value})
                request = f"Write notes of the meeting in {', '.join(names)}."
                self.messages.extend(notes.memory(client, self.model, request, text, value))
            else:
                self.emit({"type": "ping"})  # notices when the page has been closed

    def _compact(self, client: Client) -> None:
        """Replace what the model remembers by a summary. The page still shows everything."""
        if not self.messages:
            raise BadRequest("there is nothing to summarize yet")
        if not self.model:
            raise LlmcError("no model selected", "Choose a model first.")
        self.emit({"type": "waiting"})
        options = {"temperature": self.options.get("temperature")}
        try:
            for kind, value in context.compact(client, self.model, self.messages, self.gauge, **options):
                if self.stopping.is_set():
                    raise Stopped
                if kind == "usage":
                    usage.record(self.cfg, value, self.agent and self.agent.name)
                elif kind == "summary":
                    text, self.saved.messages = value
                    self._show({"type": "summary", "text": text})
                else:
                    self.emit({"type": "ping"})  # notices when the page has been closed
        except (Stopped, LlmcError) as e:
            if self.stopping.is_set():
                self._show({"type": "note", "text": "Stopped. The chat was not changed."})
            else:
                self._show({"type": "error", "text": str(e), "hint": getattr(e, "hint", None)})
        finally:
            self.active = None
            self._save()

    @staticmethod
    def _recordings(body: dict) -> list[tuple[str, bytes]]:
        try:
            found = [
                (str(item["name"]), base64.b64decode(item["data"], validate=True))
                for item in body.get("audio") or []
            ]
        except (TypeError, KeyError, ValueError, binascii.Error):
            raise BadRequest("wrong audio format") from None
        if not all(data for _, data in found):
            raise BadRequest("the recording is empty")
        return found

    def dictate(self, body: dict) -> dict:
        """The text of something spoken, for the message box. Nothing is saved."""
        [(name, data)] = self._recordings({"audio": [body]})
        if not self.audio_model:
            raise LlmcError("no speech model selected", "Choose a speech model first.")
        pieces = self.speech.fresh().transcribe(self.audio_model, name, data)
        return {"text": "".join(value for kind, value in pieces if kind == "text")}

    def document(self, body: dict) -> dict:
        """The text of a Word, Excel or PDF file that is being attached."""
        try:
            name, data = str(body["name"]), base64.b64decode(body["data"], validate=True)
        except (TypeError, KeyError, ValueError, binascii.Error):
            raise BadRequest("wrong file format") from None
        return {"text": documents.read(data, name)}

    def _transcribe(self, client: Client, recordings: list[tuple[str, bytes]]) -> list[dict]:
        """The text of each recording, in the form of attached files."""
        if not self.audio_model:
            raise LlmcError("no speech model selected", "Choose a speech model first.")
        heard = []
        for name, data in recordings:
            for kind, value in notes.hear(client, self.audio_model, name, data):
                if self.stopping.is_set():
                    raise Stopped
                if kind == "text":
                    text = value or SILENCE
                    self._show({"type": "transcript", "name": name, "text": text})
                    heard.append({"name": f"{name} (transcript)", "text": text})
                else:
                    self.emit({"type": "ping"})  # notices when the page has been closed
        self._save()  # now, in case the chat model fails
        return heard

    def _picture(self, client: Client, prompt: str) -> None:
        """Pictures are kept in the log only: the chat model does not get them."""
        if not self.image_model:
            raise LlmcError("no picture model selected", "Choose a picture model first.")
        for kind, value in client.images(self.image_model, prompt):
            if self.stopping.is_set():
                raise Stopped
            if kind == "image":
                form, data = value
                encoded = base64.b64encode(data).decode()
                self._show({"type": "image", "kind": form, "data": encoded, "about": prompt})
            else:
                self.emit({"type": "ping"})  # notices when the page has been closed

    def _show_tool(self, kind: str, value, helper: str | None = None) -> None:
        self._show(store.tool_event(kind, value, helper))
        if kind == "tool_done" and self.hub:
            for form, data in self.hub.pictures():
                self._show({"type": "image", "kind": form, "data": data, "about": f"Picture from {value[0]['name']}"})

    def _request_text(self, body: dict, tools: bool) -> tuple[str, dict]:
        text = body.get("text") or ""
        files = body.get("files") or []
        if not isinstance(text, str) or not isinstance(files, list):
            raise BadRequest("wrong message format")
        sections = [text] if text.strip() else []
        names = []
        for f in files:
            if not isinstance(f, dict) or not all(isinstance(f.get(k), str) for k in ("name", "text")):
                raise BadRequest("wrong file format")
            names.append(f["name"])
            sections.append(f"File {f['name']}:\n\n{f['text']}")
        if names and tools:
            sections.append(ATTACHED)
        full = "\n\n".join(sections)
        skill = body.get("skill")
        if skill:
            full = get(self.skills, str(skill)).prompt(full)
        if not full:
            raise BadRequest("the message is empty")
        return full, {"text": text, "files": names, "skill": skill}


class Server(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows, address reuse would let another program take over the port.
    allow_reuse_address = sys.platform != "win32"

    def __init__(self, session: Session, port: int = 0):
        super().__init__(("127.0.0.1", port), Handler)
        self.session = session
        self.token = secrets.token_urlsafe(32)
        self.hosts = {f"{h}:{self.server_port}" for h in ("127.0.0.1", "localhost")}

    @property
    def address(self) -> str:
        # After "#", so the browser never sends the token in a request line.
        return f"http://127.0.0.1:{self.server_port}/#{self.token}"

    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], ConnectionError):  # closed pages are normal
            super().handle_error(request, client_address)


class Handler(BaseHTTPRequestHandler):
    server: Server
    server_version = "llmc"
    sys_version = ""

    def log_message(self, *args) -> None:
        pass

    def _headers(self, status: int, kind: str, length: int | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        if length is not None:
            self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.end_headers()

    def _json(self, value: dict, status: int = 200) -> None:
        data = json.dumps(value).encode()
        self._headers(status, "application/json", len(data))
        self.wfile.write(data)

    def _allowed(self, api: bool) -> bool:
        if self.headers.get("Host") not in self.server.hosts:  # DNS rebinding
            self._json({"error": "wrong host"}, 403)
            return False
        token = (self.headers.get("X-Llmc-Token") or "").encode("latin-1", "replace")
        if api and not hmac.compare_digest(token, self.server.token.encode()):
            self._json({"error": "Open the address that llmc printed in the terminal."}, 401)
            return False
        return True

    def _run(self, action: Callable[[], dict]) -> None:
        try:
            self._json(action())
        except BadRequest as e:
            self._json({"error": str(e)}, 400)
        except LlmcError as e:
            self._json({"error": str(e), "hint": e.hint}, 502)

    def do_GET(self) -> None:
        if not self._allowed(api=self.path not in PAGES):
            return
        session = self.server.session
        if self.path in PAGES:
            name, kind = PAGES[self.path]
            data = (WEB / name).read_bytes()
            if name == "index.html" and (theme := store.theme()):  # here, so that no other colors flash up first
                data = data.replace(b"<html", f'<html data-theme="{theme}"'.encode(), 1)
            self._headers(200, kind, len(data))
            self.wfile.write(data)
        elif self.path == "/api/state":
            self._run(session.state)
        elif self.path == "/api/models":
            self._run(session.models)
        elif self.path == "/api/library":
            self._run(session.library)
        elif self.path == "/api/changes":
            self._run(session.changed)
        elif self.path == "/api/activity":
            self._run(session.activity)
        elif self.path == "/api/schedules":
            self._run(session.planner.show)
        elif self.path == "/api/agents":
            self._run(session.editor.show)
        elif self.path == "/api/check":
            self._run(session.check)
        else:
            self._json({"error": "not found"}, 404)

    def do_POST(self) -> None:
        if not self._allowed(api=True):
            return
        session = self.server.session
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if not 0 <= length <= MAX_BODY:
                self._json({"error": "The message is too large."}, 413)
                return
            body = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            self._json({"error": "bad request"}, 400)
            return
        actions = {
            "/api/settings": session.change,
            "/api/clear": session.clear,
            "/api/stop": session.stop,
            "/api/answer": session.answer,
            "/api/dictate": session.dictate,
            "/api/document": session.document,
            "/api/open": session.open,
            "/api/search": session.search,
            "/api/review": session.review,
            "/api/test-command": session.set_tests,
            "/api/project-notes": session.project_notes,
            "/api/export": session.export,
            "/api/regions": session.regions,
            "/api/theme": session.theme,
            "/api/manual": manual.page,
            "/api/forget": session.forget,
            "/api/agent": session.editor.act,
            "/api/skill": session.skill_editor.act,
            "/api/share": session.sharer.act,
            "/api/tests": session.tester.act,
            "/api/evals": session.evaluator.act,
            "/api/connections": session.settings.act,
            "/api/folder": session.folders.act,
            "/api/schedule": session.planner.act,
            "/api/schedule-tools": session.planner.tools,
            "/api/save-prompt": session.save_prompt,
            "/api/delete-prompt": session.delete_prompt,
        }
        if self.path == "/api/chat":
            self._stream(lambda send: session.chat(body, send))
        elif self.path == "/api/run-tests":
            self._stream(lambda send: session.tester.run(body, send))
        elif self.path == "/api/run-evals":
            self._stream(lambda send: session.evaluator.run(body, send))
        elif action := actions.get(self.path):
            self._run(lambda: action(body))
        else:
            self._json({"error": "not found"}, 404)

    def _stream(self, action: Callable[[Callable[[dict], None]], None]) -> None:
        session = self.server.session
        if not session.busy.acquire(blocking=False):
            self._json({"error": "A reply is still being written."}, 409)
            return
        started = False

        def send(event: dict) -> None:
            nonlocal started
            if not started:
                started = True
                self._headers(200, "application/x-ndjson")
            self.wfile.write(json.dumps(event).encode() + b"\n")
            self.wfile.flush()

        try:
            action(send)
        except (BadRequest, LlmcError) as e:  # raised before anything was sent
            self._json({"error": str(e), "hint": getattr(e, "hint", None)}, 400)
        finally:
            session.busy.release()


def serve(
    cfg: Config,
    skills: dict[str, Skill],
    allow: tuple[str, ...],
    port: int,
    browser: bool,
    options: dict,
    crew: dict[str, agents.Agent],
    start_agent: str | None,
    start_model: str | None,
    hub: Hub | None,
    warnings: list[str],
    app: bool = False,
    resume: str | None = None,
    planner: Planner | None = None,
    code: bool = False,
) -> int:
    session = Session(cfg, skills, allow, options, crew, start_agent, start_model, hub, warnings, planner, code)
    if resume:
        session.warnings = session.warnings + session.open({"id": resume})["notes"]
    own = None
    try:
        if app:
            try:
                server = Server(session, port or window.PORT)
                own = window.Window(first=True)
            except OSError:  # another window is open
                server = Server(session, port)
                own = window.Window(first=False)
        else:
            server = Server(session, port)
    except OSError as e:
        raise LlmcError(f"cannot use port {port}: {e.strerror or e}") from None
    store.remember_folder(str(Path.cwd()))
    print(f"llmc is running at {server.address}", flush=True)
    print("Keep this address private. Press Ctrl+C here to quit.", flush=True)
    try:
        if own:
            own.open(server.address)
            threading.Thread(target=lambda: (own.wait(), server.shutdown()), daemon=True).start()
        elif browser:
            webbrowser.open(server.address)
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.session.stop()
        server.session.planner.close()
        if server.session.hub:  # it can be another one than at the start
            server.session.hub.close()
        server.server_close()
        crashed = own and own.proc and own.proc.poll()  # None if it still runs, as after Ctrl+C
        if own:
            own.close()
    if crashed:
        raise LlmcError(f"the browser window ended unexpectedly (code {crashed})")
    return 0
