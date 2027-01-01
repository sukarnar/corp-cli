"""Agents and skills in one file, to give to a colleague.

The file is a .zip with a note of its format, agents/NAME.md, tests/NAME.toml and the folders
skills/NAME. Settings, connections and own tools are never in it. Nothing in such a file is
trusted: every name is checked before anything is written, only whole agents and skills that
the user chose are installed, and an agent never brings the folder it works in.
"""

from __future__ import annotations

import base64
import binascii
import fnmatch
import hashlib
import io
import json
import re
import unicodedata
import zipfile
import zlib
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from . import agents, checks, config, installer, schedule, skills, store
from .editor import _set, _split, free
from .errors import LlmcError
from .text import read_text
from .tools import SECRET_FILES, Toolbox

if TYPE_CHECKING:
    from .gui import Session

MARK = "llmc.json"
VERSION = 1
MAX_BYTES = 20_000_000  # of the file, and of everything in it
MAX_FILES = 500
SHOWN = 200_000  # characters of one file

PART = re.compile(r'[^<>:"/\\|?*\x00-\x1f\x7f]{1,120}')
RESERVED = re.compile(r"(?:con|prn|aux|nul|com\d|lpt\d)(?:\..*)?", re.IGNORECASE)
PROGRAM = re.compile(r"\.(?:py|pyw|ps1|psm1|bat|cmd|sh|js|mjs|vbs|wsf|hta|exe|com|dll|msi|jar|scr|lnk|sql)$", re.IGNORECASE)

# Only a help: nobody can find every secret like this, and the user is told so.
SECRET = re.compile(
    r"""\b(?:pass(?:word|wd|phrase)?|pwd|secret|(?:access|auth|api)?[_-]?token|api[_-]?key|credentials?)["']?\s*[:=]\s*["']?(?![<${%"'\[(])[^\s"']{4,}"""
    r"""|-----BEGIN [A-Z ]*PRIVATE KEY|\b(?:sk-|ghp_|github_pat_|xox[abp]-|AKIA)[\w-]{10,}|\bBearer\s+[\w.~+/-]{16,}"""
    r"""|://[^\s/:@]+:[^\s/@]+@|\b[\w$#]+/[^\s/@]+@[\w/]""",
    re.IGNORECASE,
)
PERSONAL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]*\w|[a-z]:[\\/]+users[\\/]+[^\\/\s]+|/(?:home|Users)/\w+", re.IGNORECASE)


@dataclass
class Item:
    kind: str  # "agent" or "skill"
    name: str
    files: dict[str, bytes]  # by their names in the shared file
    about: str = ""
    body: str = ""
    tools: tuple[str, ...] = ()
    model: str = ""
    left_out: list[str] = field(default_factory=list)

    @property
    def main(self) -> str:
        return f"agents/{self.name}.md" if self.kind == "agent" else f"skills/{self.name}/SKILL.md"

    def programs(self) -> list[str]:
        return [name for name in self.files if PROGRAM.search(name)]


def _text(data: bytes) -> str | None:
    try:
        text = read_text(data, "")
    except LlmcError:
        return None
    return None if "\0" in text else text.replace("\r\n", "\n")


def _without_folder(data: bytes, name: str) -> tuple[bytes, bool]:
    """An agent without the folder it works in: that is a path of one computer, and not for others to choose."""
    text = read_text(data, name).replace("\r\n", "\n")
    fields, _ = skills.parse(text)
    if "folder" not in fields:
        return data, False
    header, rest = _split(text)
    while "folder" in skills.parse("\n".join(["---", *header, "---"]))[0]:
        header = _set(header, "folder", None)
    return "\n".join(["---", *header, "---", rest]).encode(), True


# --- making a file ----------------------------------------------------------------


def offered() -> tuple[dict[str, agents.Agent], dict[str, skills.Skill]]:
    """What the user can share. Not what comes from IT, who decide who gets it."""
    crew, found = agents.discover()[0], skills.discover()[0]
    return ({n: a for n, a in crew.items() if a.source != "managed"}, {n: s for n, s in found.items() if s.source != "managed"})


def collect(agent_names: Iterable[str], skill_names: Iterable[str]) -> list[Item]:
    crew, found = offered()
    paths = {name: path for _, path, name, item in agents.everything(Path.cwd()) if isinstance(item, agents.Agent)}
    items = []
    for name in dict.fromkeys(agent_names):
        agent = agents.get(crew, name)
        items.append(_agent(agent, paths[name]))
    for name in dict.fromkeys(skill_names):
        items.append(_skill(skills.get(found, name)))
    if not items:
        raise LlmcError("choose at least one agent or skill")
    if sum(len(i.files) for i in items) > MAX_FILES or sum(len(d) for i in items for d in i.files.values()) > MAX_BYTES:
        raise LlmcError(f"this is too much for one file: at most {MAX_FILES} files and {MAX_BYTES // 1_000_000} MB")
    return items


def _agent(agent: agents.Agent, path: Path) -> Item:
    try:
        data, had = _without_folder(path.read_bytes(), str(path))
        item = Item("agent", agent.name, {f"agents/{agent.name}.md": data}, agent.description, agent.body, agent.tools, agent.model or "")
        if had:
            item.left_out.append("the folder it works in")
        if tests := checks._files().get(agent.name):
            item.files[f"tests/{agent.name}.toml"] = tests.read_bytes()
        return item
    except OSError as e:
        raise LlmcError(f"cannot read {path}: {e.strerror or e}") from None


def _skill(skill: skills.Skill) -> Item:
    item = Item("skill", skill.name, {}, skill.description, skill.body)
    root = skill.folder.resolve()
    try:
        for path in sorted(root.rglob("*")):
            name = path.relative_to(root)
            if any(p.startswith(".") or p == "__pycache__" for p in name.parts) or re.search(r"\.old\d*$", path.name):
                if path.is_file() and path.name.startswith(".") and "__pycache__" not in name.parts:
                    item.left_out.append(name.as_posix())
                continue
            if not path.is_file():
                continue
            secret = any(fnmatch.fnmatch(path.name.lower(), pattern) for pattern in SECRET_FILES)
            if secret or path.is_symlink() or not path.resolve().is_relative_to(root) or not _safe(name.as_posix()):
                item.left_out.append(name.as_posix())
                continue
            if path.stat().st_size > MAX_BYTES or len(item.files) > MAX_FILES:
                raise LlmcError(f"the skill {skill.name!r} is too large to share")
            item.files[f"skills/{skill.name}/{name.as_posix()}"] = path.read_bytes()
    except OSError as e:
        raise LlmcError(f"cannot read {root}: {e.strerror or e}") from None
    return item


def pack(items: list[Item]) -> bytes:
    return zipped("llmc_share", VERSION, {name: data for item in items for name, data in item.files.items()})


def zipped(kind: str, version: int, files: dict[str, bytes]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(MARK, json.dumps({kind: version}))
        for name, data in files.items():
            z.writestr(name, data)
    return out.getvalue()


def concerns(items: list[Item], cfg: config.Config) -> tuple[list[str], list[str]]:
    """Before sharing: (what looks private, what the colleague will also need)."""
    private, needs = [], []
    chosen = {(i.kind, i.name) for i in items}
    crew, found = offered()
    for item in items:
        for name, data in item.files.items():
            text = _text(data)
            for number, line in enumerate((text or "").split("\n"), 1):
                if SECRET.search(line):
                    private.append(f"{name}, line {number}: this could be a password or key")
                elif PERSONAL.search(line):
                    private.append(f"{name}, line {number}: names an email address or a personal folder")
        private += _own_entries(item)
        if item.left_out:
            needs.append(f"{item.kind} {item.name}: left out: {', '.join(item.left_out)}")
        if item.kind != "agent":
            continue
        word = lambda n, body=item.body: re.search(rf"(?<![\w-]){re.escape(n)}(?![\w-])", body)  # noqa: E731
        names = [("skill", n) for n in found if "load_skill" in item.tools and word(n)]
        names += [("agent", n) for n in crew if "run_agent" in item.tools and n != item.name and word(n)]
        needs += [f"agent {item.name}: it names the {kind} {name}, which you have not chosen" for kind, name in names if (kind, name) not in chosen]
        needs += [f"agent {item.name}: {text}" for text in _own_tools(item, cfg)]
    return private, list(dict.fromkeys(needs))


def _own_entries(item: Item) -> list[str]:
    """Sections of ready-made skills that the user filled in."""
    mine = _text(item.files[item.main]) or ""
    try:
        example = installer._read(installer.source() / item.main) or ""
    except LlmcError:
        return []
    found = []
    for heading in installer.SETTINGS:
        ours, theirs = installer._bullets(mine, heading), installer._bullets(example, heading)
        if ours and not (theirs and mine[slice(*ours)] == example[slice(*theirs)]):
            found.append(f'{item.main}: holds your entries under "{heading}"')
    return found


def _ready() -> dict[str, str]:
    """Which ready-made agent brings a server ("web_") or a tool."""
    found: dict[str, str] = {}
    for name in ("browser", "outlook", *installer.AGENTS):
        for key in installer._sections(name):
            kind, _, short = key.partition(".")
            found.setdefault(f"{short}_" if kind == "mcp" else short, name)
    return found


def _own_tools(item: Item, cfg: config.Config) -> list[str]:
    ready = _ready()
    own = [t for t in item.tools if t in cfg.custom_tools and t not in ready]
    own += [s for s in cfg.mcp_servers if f"{s}_" not in ready and any(t.startswith(f"{s}_") for t in item.tools)]
    return [f"it uses {name}, which you set up yourself. Your colleague needs the program and its section of config.toml too" for name in own]


# --- reading a file -----------------------------------------------------------------


def _safe(name: str) -> bool:
    parts = name.split("/")
    return len(parts) <= 10 and all(
        PART.fullmatch(p) and p[0] not in ". " and p[-1] not in ". " and not RESERVED.fullmatch(p) for p in parts
    )


WRONG = LlmcError("this is not a file with shared agents and skills", "Make one with: llmc share NAME")


def _unpack(data: bytes, kind: str = "llmc_share", known: int = VERSION, wrong: LlmcError = WRONG) -> dict[str, bytes]:
    if len(data) > MAX_BYTES:
        raise LlmcError("this file is too large")
    files: dict[str, bytes] = {}
    size = 0
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            entries = [e for e in z.infolist() if not e.is_dir()]
            if len(entries) > MAX_FILES + 1:
                raise LlmcError("there are too many files in it")
            for entry in entries:
                with z.open(entry) as f:  # the size it claims may be wrong
                    content = f.read(MAX_BYTES - size + 1)
                size += len(content)
                if size > MAX_BYTES:
                    raise LlmcError("its files are too large")
                if entry.filename in files:
                    raise LlmcError(f"it holds {entry.filename!r} twice")
                files[entry.filename] = content
        mark = json.loads(files.pop(MARK))
        version = mark[kind]
    except LlmcError:
        raise
    except (zipfile.BadZipFile, zlib.error, EOFError, OSError, RuntimeError, NotImplementedError, KeyError, TypeError, ValueError):
        raise wrong from None
    if version != known:
        raise LlmcError("this file was made with another version of llmc", "Update llmc and try again.")
    return files


def read(data: bytes) -> list[Item]:
    """The agents and skills in a shared file. Raises LlmcError if anything in it is not as it should be."""
    files = _unpack(data)
    groups: dict[tuple[str, str], dict[str, bytes]] = {}
    seen: set[str] = set()
    for name, content in files.items():
        kind, _, rest = name.partition("/")
        first = rest.partition("/")[0]
        short = first if kind == "skills" else first.removesuffix({"agents": ".md", "tests": ".toml"}.get(kind, "?"))
        place = {"agents": f"agents/{short}.md", "tests": f"tests/{short}.toml"}.get(kind, name)
        if not _safe(name) or kind not in ("agents", "tests", "skills") or name != place or not skills.NAME.fullmatch(short) or rest == first and kind == "skills":
            raise LlmcError(f"it holds {name!r}, which does not belong in a shared file. Nothing was installed")
        if name.lower() in seen:  # Windows does not tell them apart
            raise LlmcError(f"it holds {name!r} twice")
        seen.add(name.lower())
        groups.setdefault(("skill" if kind == "skills" else "agent", short), {})[name] = content
    for name in seen:
        if any(other.startswith(f"{name}/") for other in seen):
            raise LlmcError(f"{name!r} is both a file and a folder in it")
    if not groups:
        raise LlmcError("there are no agents or skills in this file")
    return [_check(Item(kind, name, content)) for (kind, name), content in sorted(groups.items())]


def _check(item: Item) -> Item:
    try:
        if item.main not in item.files:
            raise ValueError(f"{item.main} is missing")
        if item.kind == "agent":
            item.files[item.main], had = _without_folder(item.files[item.main], item.main)
            if had:
                item.left_out.append("the folder it should work in")
            text = read_text(item.files[item.main], item.main)
            agent = agents.read(text, item.name, Path(item.main), "user", Path.cwd())
            item.about, item.body, item.tools, item.model = agent.description, agent.body, agent.tools, agent.model or ""
            tests = f"tests/{item.name}.toml"
            if tests in item.files:
                checks.parse(read_text(item.files[tests], tests))
        else:
            fields, item.body = skills.parse(read_text(item.files[item.main], item.main))
            item.about = fields.get("description", "")
            if not item.about:
                raise ValueError("description is missing")
        if (skills.parse(read_text(item.files[item.main], ""))[0].get("name") or item.name) != item.name:
            raise ValueError("it has another name inside")
        return item
    except (ValueError, LlmcError) as e:
        raise LlmcError(f"the {item.kind} {item.name!r} in it is not valid: {e}. Nothing was installed") from None


# --- installing -----------------------------------------------------------------------


@dataclass
class Place:
    """What installing an item would do here."""

    state: str  # "new", "same", "different", or "managed" if IT has one with this name
    files: dict[Path, bytes]  # what differs, the main file last
    token: str  # of the files that are there now
    notes: list[str]


def _parsed(text: str) -> object:
    try:
        return skills.parse(text)
    except ValueError:
        return text


def look(item: Item, cfg: config.Config) -> Place:
    plural = f"{item.kind}s"
    main = store.folder(plural) / item.main.split("/", 1)[1]
    listed = agents.everything(Path.cwd()) if item.kind == "agent" else skills.everything()
    others = {source: path for source, path, name, _ in listed if name == item.name}
    main = others.get("user", main)
    mark = hashlib.sha256(str(main).encode())
    changed: dict[Path, bytes] = {}
    exists = main.is_file()
    for name in sorted(item.files, key=lambda n: n == item.main):
        data = item.files[name]
        if name == item.main:
            path = main
        elif item.kind == "skill":
            path = main.parent / name.split("/", 2)[2]
        else:
            path = checks._own(item.name)
        try:
            old = path.read_bytes() if path.is_file() else None
        except OSError as e:
            raise LlmcError(f"cannot read {path}: {e.strerror or e}") from None
        mark.update(b"-" if old is None else hashlib.sha256(old).digest())
        if old is not None:
            mine, new = _text(old), _text(data)
            if name == item.main and mine is not None and new is not None:  # the folder, the model and the user's own entries stay
                new = installer._carry(mine, new)
                data = new.encode()
                if _parsed(mine) == _parsed(new):  # the lines of the header may be in another order
                    continue
            if old == data or (mine is not None and mine == new):
                continue
        changed[path] = data
    state = "managed" if "managed" in others else "new" if not exists else "different" if changed else "same"
    return Place(state, changed, mark.hexdigest(), _notes(item, state, others, cfg))


def _notes(item: Item, state: str, others: dict, cfg: config.Config) -> list[str]:
    notes = []
    if state == "managed":
        notes.append("IT already provides one with this name, so this one would not be used.")
    elif "project" in others:
        notes.append("The project folder has one with this name. This one would be used instead of it.")
    if programs := item.programs():
        notes.append(f"It brings programs: {', '.join(n.split('/', 2)[2] for n in programs)}. Look at them before you let the model run one.")
    if item.left_out:
        notes.append(f"Not taken over: {', '.join(item.left_out)}. Until you choose one, it works in the working folder.")
    if item.kind == "agent":
        if state in ("new", "different") and (plans := [p.name for p in schedule.everything() if p.agent == item.name]):
            notes.append(f"The schedule {', '.join(plans)} uses an agent with this name, and would run this one without asking you.")
        if item.model:
            notes.append(f"It asks for the model {item.model}. Your server must have it.")
        notes += lacking(item, cfg)
    for name, data in item.files.items():
        if any(unicodedata.category(c) == "Cf" and c not in "\u200d\ufeff\u00ad" for c in _text(data) or ""):
            notes.append(f"{name} holds invisible characters. Ask who sent it why.")
    return notes


def lacking(item: Item, cfg: config.Config) -> list[str]:
    """Tools of an agent that are not set up here."""
    known = Toolbox(cfg, {}).known
    ready, notes = _ready(), []
    for tool in item.tools:
        if tool in known or any(tool.startswith(f"{s}_") for s in cfg.mcp_servers):
            continue
        came = next((name for key, name in ready.items() if tool == key or key.endswith("_") and tool.startswith(key)), "")
        if came:
            notes.append(f"It needs a connection or tool that comes with llmc but is not set up here. See what to do with: llmc add {came}")
        else:
            notes.append(f"It needs {tool}, which is not set up here. Ask who sent this file for the program and its section of config.toml.")
    return list(dict.fromkeys(notes))


def install(item: Item, token: str, cfg: config.Config) -> list[tuple[Path, Path | None]]:
    """Write one agent or skill. token: of the state that the user saw. Returns (file, copy of the old one)."""
    place = look(item, cfg)
    if place.token != token:
        raise LlmcError(f"your {item.kind} {item.name!r} was changed meanwhile", "Open the shared file again.")
    if place.state == "managed":
        raise LlmcError(f"the {item.kind} {item.name!r} comes from IT and cannot be replaced")
    done: list[tuple[Path, Path | None]] = []
    for path, data in place.files.items():
        try:
            backup = None
            if path.is_file():
                backup = free(path)
                store._write(backup, path.read_bytes())
            store._write(path, data)
        except OSError as e:
            raise LlmcError(f"cannot write {path}: {e.strerror or e}") from None
        done.append((path, backup))
    return done


# --- the GUI ----------------------------------------------------------------------------


class Sharer:
    def __init__(self, session: Session):
        self.session = session

    def act(self, body: dict) -> dict:
        action = body.get("action")
        cfg = self.session.cfg
        if action == "list":
            crew, found = offered()
            return {"agents": [{"name": a.name, "about": a.description} for a in crew.values()],
                    "skills": [{"name": s.name, "about": s.description} for s in found.values()]}  # fmt: skip
        if action in ("check", "pack"):
            items = collect(self._names(body, "agents"), self._names(body, "skills"))
            private, needs = concerns(items, cfg)
            made = {"private": private, "needs": needs}
            if action == "pack":
                made |= {"name": f"llmc-{items[0].name}.zip", "data": base64.b64encode(pack(items)).decode()}
            return made
        try:
            items = read(base64.b64decode(body["data"], validate=True))
        except (KeyError, TypeError, ValueError, binascii.Error):
            raise LlmcError("wrong format") from None
        if action == "read":
            return {"items": [self._show(item) for item in items]}
        if action != "install":
            raise LlmcError("unknown action")
        chosen = body.get("chosen")
        by_key = {f"{i.kind}/{i.name}": i for i in items}
        if not isinstance(chosen, dict) or not chosen or not all(k in by_key and isinstance(t, str) for k, t in chosen.items()):
            raise LlmcError("wrong format")
        files = []
        with self.session.idle():
            for key, token in chosen.items():
                files += [{"path": str(path), "backup": backup.name if backup else ""} for path, backup in install(by_key[key], token, cfg)]
        self.session.refresh()
        return {"files": files}

    @staticmethod
    def _names(body: dict, key: str) -> list[str]:
        names = body.get(key) or []
        if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
            raise LlmcError("wrong format")
        return names

    def _show(self, item: Item) -> dict:
        place = look(item, self.session.cfg)
        asks = {tool["name"]: tool["asks"] for tool in self.session.editor._tools()}
        files = []
        for name, data in item.files.items():
            text = _text(data)
            files.append({"name": name, "text": None if text is None else text[:SHOWN], "cut": len(text or "") > SHOWN, "size": len(data)})
        return {
            "kind": item.kind, "name": item.name, "about": item.about, "state": place.state, "token": place.token, "notes": place.notes,
            "tools": [{"name": t, "asks": asks.get(t, "")} for t in item.tools], "files": files,
        }  # fmt: skip
