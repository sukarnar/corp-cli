"""The page of the GUI for connections (websites, repositories, Outlook, databases) and the server.

They stay sections of the configuration file, which can also be changed by hand. A change
is made in two steps: "check" tries it and shows the lines that would differ, and "save"
writes exactly that. The page can add no other programs, and it cannot turn off the
read-only mode of a database or allow sending emails: that takes an editor.
"""

from __future__ import annotations

import copy
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from difflib import unified_diff
from pathlib import Path
from typing import TYPE_CHECKING

from . import coding, config, installer, store
from .editor import change, free, stamp
from .errors import LlmcError
from .mcp import Server, plain
from .process import environment
from .server_settings import GROUPS, ServerSettings

if TYPE_CHECKING:
    from .gui import Session


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    form: str  # "lines", "text" or "tick"
    about: str = ""
    example: str = ""
    option: str = ""  # of the program; empty: a setting of the section
    add: bool = True  # False: it can be turned off here, but not on


@dataclass(frozen=True)
class Kind:
    name: str  # of a new section
    title: str
    about: str
    fields: tuple[Field, ...]
    others: tuple[str, ...] = ()  # options that are kept, but not shown


KINDS = {
    "web": Kind("web", "Websites", "Sites that agents may open in a browser. All others are blocked.", (
        Field("sites", "Sites", "lines", "One per line, without https://. *.example.com means all sites below example.com. Sign-in pages are often on another site.", "servicenow.example.com", "--allow"),
        Field("look", "Only look: follow links, open menus and search, but fill in and send nothing", "tick", option="--read-only"),
        Field("hidden", "Do not show the browser window", "tick", option="--headless"),
        Field("pictures", "Save a screenshot after every step", "tick", option="--every-step"),
    ), ("--may-use", "--never-use", "--pictures", "--browser")),
    "git": Kind("git", "Git repositories", "Folders whose history and changes agents may see. Agents ask before they commit, pull or push.", (
        Field("folders", "Folders", "lines", "One per line. A folder can be a repository, or hold several.", r"C:\work\app", "--repo"),
    )),
    "outlook": Kind("outlook", "Outlook", "Emails and calendars that agents may read. This needs the classic Outlook for Windows.", (
        Field("folders", "Mail folders", "lines", "One per line. Folders below them are not included.", "Inbox", "--folder"),
        Field("calendars", "Calendars", "lines", "One per line.", "Calendar", "--calendar"),
        Field("drafts", "May save drafts, after you allow each one", "tick", option="--drafts"),
        Field("book", "May add entries to the first calendar, after you allow each one", "tick", option="--book"),
        Field("send", "May send its own drafts, after you allow each one", "tick", option="--send", add=False),
    )),
    "oracle": Kind("oracle", "Oracle databases", "Connections that you saved in SQLcl. The password stays in SQLcl.", (
        Field("program", "Path of SQLcl", "text", example=r"C:\sqlcl\bin\sql.exe"),
        Field("connections", "Connections", "lines", "One per line: the names under which you saved them in SQLcl, with conn -save NAME.", "reporting_ro"),
        Field("plans", "May look at execution plans, which writes to the plan table", "tick"),
    )),
}  # fmt: skip
SCRIPTS = {kind: installer.SCRIPTS[f"mcp.{kind}"] for kind in KINDS if f"mcp.{kind}" in installer.SCRIPTS}


# --- the text of the file -----------------------------------------------------------


def toml(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, list):
        return f"[{', '.join(map(toml, value))}]"
    if isinstance(value, dict):
        return "{ " + ", ".join(f"{_key(key)} = {toml(item)}" for key, item in value.items()) + " }"
    if isinstance(value, str):
        simple = "\\" in value and "'" not in value and value.isprintable()
        return f"'{value}'" if simple else json.dumps(value, ensure_ascii=False)
    raise ValueError


def _key(name: str) -> str:
    return name if re.fullmatch(r"[A-Za-z0-9_-]+", name) else toml(name)


def _table(line: str) -> tuple[str, ...] | None:
    """The table that a line such as [mcp.web] begins, or None for other lines."""
    if not re.match(r"[ \t]*\[", line):
        return None
    try:
        found, path = tomllib.loads(line), []
    except tomllib.TOMLDecodeError:
        return None  # the end or a part of a list
    while found:
        if isinstance(found, list):  # [[name]]
            found = found[0]
            continue
        [(key, found)] = found.items()
        path.append(key)
    return tuple(path)


def _sections(lines: list[str], table: tuple[str, ...]) -> list[tuple[int, int]]:
    """Where this table and those below it begin and end, with their [line]. () is the start of the file."""
    heads = [(i, path) for i, line in enumerate(lines) if (path := _table(line)) is not None]
    ends = [i for i, _ in heads[1:]] + [len(lines)] * bool(heads)
    found = [] if table else [(-1, heads[0][0] if heads else len(lines))]
    if table:
        found = [(i, end) for (i, path), end in zip(heads, ends, strict=True) if path[: len(table)] == table]
    out = []
    for begin, end in found:
        while begin + 1 < end < len(lines) and lines[end - 1].startswith("#"):
            end -= 1  # a note right above the next table belongs to that one
        out.append((begin, end))
    return out


def rewrite(text: str, name: str, old: dict | None, new: dict | None) -> str:
    """The file with this connection changed, added (old is None) or removed (new is None).
    Raises ValueError if the result would not say exactly that."""
    table = ("mcp", name)
    if old is not None and new is not None:
        return edit(text, [(table, key, new.get(key)) for key in {**old, **new} if old.get(key) != new.get(key)])
    wanted = tomllib.loads(text)
    if new is not None:
        out = _append(text, table, new)
        wanted.setdefault("mcp", {})[name] = new
    else:
        lines = text.splitlines(True)
        for begin, end in reversed(_sections(lines, table)):
            del lines[begin:end]
        out = "".join(lines)
        wanted["mcp"].pop(name)
    return _same(out, wanted)


def edit(text: str, changes: list[tuple[tuple[str, ...], str, object]]) -> str:
    """The file with (table, setting, value) changed; None takes a setting out.
    Raises ValueError if the result would not say exactly that."""
    wanted = tomllib.loads(text)
    for table, key, value in changes:
        place = wanted
        for part in table:
            place = place.setdefault(part, {})
        old = place.get(key)
        place.pop(key, None)
        if value is not None:
            place[key] = value
        lines = text.splitlines(True)
        own = [s for s in _sections(lines, (*table, key)) if _table(lines[s[0]]) == (*table, key)]
        if own and isinstance(old, dict) and isinstance(value, dict):  # such as [models]: keep the lines that stay
            for item in {**old, **value}:
                if old.get(item) != value.get(item):
                    _set(lines, (*table, key), item, value.get(item))
            if list(_at("".join(lines), (*table, key))) != list(value):
                begin, end = _sections(lines, (*table, key))[0]  # another order matters: the first is the default
                lines[begin + 1 : end] = [f"{_key(k)} = {toml(v)}\n" for k, v in value.items()] + (["\n"] if end < len(lines) else [])
            text = "".join(lines)
            continue
        for begin, end in reversed(own):
            del lines[begin:end]
        if table and not any(_table(lines[s[0]]) == table for s in _sections(lines, table)):
            text = "".join(lines)
            if value is not None:
                text = _append(text, table, {key: value})
            continue
        _set(lines, table, key, value)
        text = "".join(lines)
    return _same(text, wanted)


def _at(text: str, table: tuple[str, ...]) -> dict:
    found = tomllib.loads(text)
    for part in table:
        found = found[part]
    return found


def _append(text: str, table: tuple[str, ...], items: dict) -> str:
    block = "".join(f"{_key(key)} = {toml(value)}\n" for key, value in items.items())
    return (text.rstrip() + "\n\n" if text.strip() else "") + f"[{'.'.join(map(_key, table))}]\n{block}"


def _same(text: str, wanted: dict) -> str:
    """The text, if it says what is wanted. A table without settings makes no difference."""

    def full(value: object) -> object:
        if not isinstance(value, dict):
            return value
        return {k: v for k, item in value.items() if (v := full(item)) != {}}

    if full(tomllib.loads(text)) != full(wanted):
        raise ValueError
    return text


def _set(lines: list[str], table: tuple[str, ...], key: str, value: object) -> None:
    begin, end = next(s for s in _sections(lines, table) if s[0] < 0 or _table(lines[s[0]]) == table)
    new = [] if value is None else [f"{_key(key)} = {toml(value)}\n"]
    name = f"(?:{re.escape(key)}|{re.escape(json.dumps(key, ensure_ascii=False))}|'{re.escape(key)}')"
    for i in range(begin + 1, end):
        if re.match(rf"[ \t]*{name}[ \t]*=", lines[i]):
            for j in range(i + 1, end + 1):  # a list can go over several lines
                try:
                    tomllib.loads("".join(lines[i:j]))
                except tomllib.TOMLDecodeError:
                    continue
                lines[i:j] = new
                return
            raise ValueError
    if not new:
        return
    # Where the commented example is, else after the last setting, else at the top.
    at = begin + 1
    for i in range(begin + 1, end):
        if re.match(rf"#[ \t]*{name}[ \t]*=", lines[i]):
            at = i + 1
            break
        if lines[i].strip() and not lines[i].startswith("#"):
            at = i + 1
    if at and not lines[at - 1].endswith("\n"):
        lines[at - 1] += "\n"
    lines[at:at] = new


# --- the command of a program ---------------------------------------------------------


def _file(part: str) -> str:
    return re.split(r"[\\/]", part)[-1].lower()


def kind_of(spec: dict) -> str | None:
    command = spec.get("command")
    if not isinstance(command, list) or not all(isinstance(part, str) for part in command):
        return None
    for kind, script in SCRIPTS.items():
        if any(_file(part) == _file(script) for part in command):
            return kind
    return "oracle" if "-mcp" in command else None


def _options(kind: str, command: list[str]) -> tuple[list[str], dict[str, list[str]]]:
    """The program with its script, and its options. Raises ValueError for what the form cannot show."""
    at = next(i for i, part in enumerate(command) if _file(part) == _file(SCRIPTS[kind])) + 1
    known = {f.option for f in KINDS[kind].fields} | set(KINDS[kind].others)
    options: dict[str, list[str]] = {}
    for part in command[at:]:
        if part.startswith("-"):
            if part not in known or part in options:
                raise ValueError
            options[part] = []
        elif not options:
            raise ValueError
        else:
            options[list(options)[-1]].append(part)
    return command[:at], options


def values(kind: str, spec: dict) -> dict:
    """What the form shows. Raises ValueError if it cannot show everything."""
    if kind == "oracle":
        return {
            "program": spec["command"][0], "connections": list(spec.get("connections") or []), "plans": bool(spec.get("plans")),
        }  # fmt: skip
    options = _options(kind, spec["command"])[1]
    return {f.key: options.get(f.option, []) if f.form == "lines" else f.option in options for f in KINDS[kind].fields}


def _changed(kind: str, spec: dict, given: dict, new: bool) -> dict:
    """The section with the settings of the form."""
    spec, form = copy.deepcopy(spec), {}
    for field in KINDS[kind].fields:
        value = given.get(field.key)
        if field.form == "tick":
            form[field.key] = bool(value)
            continue
        lines = [line.strip().strip('"').strip() for line in str(value or "").splitlines()]
        lines = list(dict.fromkeys(line for line in lines if line))
        for line in lines:
            if line.startswith("-"):  # it would become another option of the program
                raise LlmcError(f"{field.label}: {line!r} cannot begin with a hyphen")
        form[field.key] = lines
    if kind == "oracle":
        if len(form["program"]) != 1:
            raise LlmcError("Give the path of SQLcl.")
        [program] = form["program"]
        if new or program != spec["command"][0]:
            if not Path(os.path.expandvars(program)).is_absolute() or not shutil.which(os.path.expandvars(program)):
                raise LlmcError(f"there is no program {program}", r"Give the full path, such as C:\sqlcl\bin\sql.exe.")
        spec["command"][0] = program
        if form["connections"]:
            spec["connections"] = form["connections"]
        elif new or spec.get("connections") is not None:  # without the setting, all could be used
            raise LlmcError("Name at least one connection.")
        if form["plans"] != bool(spec.get("plans")):
            spec["plans"] = form["plans"]
        return spec
    start, options = _options(kind, spec["command"])
    for field in KINDS[kind].fields:
        value = form[field.key]
        if value and not field.add and field.option not in options:
            raise LlmcError(f"This cannot be turned on here: {field.label}", f"Add {field.option} to the configuration file by hand.")
        if not value:
            options.pop(field.option, None)
        else:
            options[field.option] = value if field.form == "lines" else []
    if not any(options.get(f.option) for f in KINDS[kind].fields if f.form == "lines"):
        raise LlmcError(f"{KINDS[kind].fields[0].label}: give at least one.")
    spec["command"] = start + [part for option, parts in options.items() for part in (option, *parts)]
    return spec


# --- the page -------------------------------------------------------------------------


class Settings:
    def __init__(self, session: Session):
        self.session = session
        self.server = ServerSettings(session)
        self.checked: dict | None = None  # what "save" would write

    def act(self, body: dict) -> dict:
        action = body.get("action")
        if action == "show":
            return self._show()
        if action == "check":
            return self._check_server(body) if body.get("kind") in GROUPS else self._check(body)
        if action == "models":
            return {"text": self.server.models()}
        if action == "outlook-folders":
            return {"text": self._outlook_folders(body)}
        with self.session.idle():
            if action == "save":
                checked, self.checked = self.checked, None
                if not checked or body.get("id") != checked["id"]:
                    raise LlmcError("check the change first")
                self._store(checked["old"], checked["new"], checked["server"])
            elif action == "remove":
                self._remove(body)
            elif action == "restart":
                self._apply(again=True, server=True)
            else:
                raise LlmcError("unknown action")
        return {}

    # --- reading ---

    @staticmethod
    def _read() -> tuple[str, dict]:
        path = config.user_path()
        try:
            text = path.read_bytes().decode("utf-8-sig").replace("\r\n", "\n")
        except FileNotFoundError:
            return "", {}
        except (OSError, UnicodeDecodeError) as e:
            raise LlmcError(f"cannot read {path}: {e}") from None
        try:
            servers = tomllib.loads(text).get("mcp", {})
        except tomllib.TOMLDecodeError as e:
            raise LlmcError(f"{path}: {e}", "Correct the file by hand.") from None
        config._mcp_servers(servers, path)
        return text, servers

    def _effective(self, name: str, spec: dict) -> dict:
        """The section with its defaults and what IT demands."""
        full = config._mcp_servers({name: spec}, config.user_path())[name]
        return full | {"read_only": True, "plans": False} if self.session.cfg.mcp_read_only else full

    def _locked(self) -> str:
        policy = self.session.cfg.mcp
        return f'Your organization does not allow you to add connections ([policy] mcp = "{policy}").' if policy else ""

    def _show(self) -> dict:
        shown = {"path": str(config.user_path()), "stamp": "", "problem": "", "locked": self._locked(), "servers": []}
        try:
            text, own = self._read()
            shown["stamp"] = stamp(text.encode())
        except LlmcError as e:
            text, own = "", {}
            shown["problem"] = f"{e}" + (f" {e.hint}" if e.hint else "")
        hub, active = self.session.hub, self.session.cfg.mcp_servers
        for name in {**own, **active}:
            spec, used = own.get(name), active.get(name)
            mine = not self._from_it(name)
            if not mine and not used:
                continue  # turned off by IT
            now = self._effective(name, spec) if mine and spec else None
            seen = spec if mine and spec else used
            server = hub.servers.get(name) if hub and used else None
            failed = hub.failed.get(name) if server else None
            entry = {
                "name": name, "from_it": not mine, "kind": kind_of(seen), "values": None, "read_only": False,
                "failed": (f"{failed}" + (f" ({failed.hint})" if failed.hint else "")) if failed else "",
                "running": bool(server and not failed and server.tools),
                "stale": mine and not shown["locked"] and not shown["problem"] and used != now, "tools": [], "trust": [],
            }  # fmt: skip
            if entry["running"]:
                entry["tools"] = [plain(t["name"]) for t in server.offered()]
                entry["trust"] = [plain(t["name"]) for t in server.offered() if server.trusts(t)]
            entry["read_only"] = bool((now or used)["read_only"])
            entry["all_connections"] = entry["kind"] == "oracle" and (now or used)["connections"] is None
            if entry["kind"]:
                try:
                    entry["values"] = values(entry["kind"], seen)
                except ValueError:
                    pass
            entry["editable"] = mine and spec is not None and not shown["locked"] and not shown["problem"]
            shown["servers"].append(entry)
        shown["groups"] = self.server.show(bool(shown["problem"]))
        if problem := shown["groups"][0]["problem"]:
            shown |= {"problem": problem, "groups": []}
            for entry in shown["servers"]:
                entry["editable"] = False
        shown["kinds"] = [
            {
                "kind": key, "title": kind.title, "about": kind.about, "fields": [vars(f) for f in kind.fields],
                "start": self._first(key), "usable": key == "oracle" or not self.session.cfg.mcp_read_only,
            }
            for key, kind in KINDS.items()
        ]  # fmt: skip
        return shown

    @staticmethod
    def _from_it(name: str) -> bool:
        try:
            return name in config._read(config.managed_path()).get("mcp", {})
        except LlmcError:
            return False

    @staticmethod
    def _template(kind: str) -> dict:
        """A new section, as "llmc add" prints it."""
        script = str(installer.home() / installer.target(SCRIPTS[kind])) if kind in SCRIPTS else ""
        text = installer.SECTIONS[f"mcp.{kind}"].format(python=json.dumps(sys.executable), file=json.dumps(script), more="")
        return tomllib.loads(text)["mcp"][kind]

    def _first(self, kind: str) -> dict:
        """What the form of a new connection shows."""
        if kind == "outlook":
            return values(kind, self._template(kind))
        if kind == "oracle":
            return {"program": shutil.which("sql") or "", "connections": [], "plans": False}
        return {}

    # --- changing ---

    def _open(self, body: dict, server: bool = False) -> tuple[str, dict]:
        """The file as the page showed it."""
        if not server and (locked := self._locked()):
            raise LlmcError(locked)
        text, own = self._read()
        if stamp(text.encode()) != body.get("stamp"):
            raise LlmcError("the configuration file was changed meanwhile", "Close this page and open it again.")
        return text, own

    def _check(self, body: dict) -> dict:
        self.checked = None
        text, own = self._open(body)
        given = body.get("values")
        if not isinstance(given, dict):
            raise LlmcError("wrong format")
        name = body.get("name")
        if name:
            old = own.get(str(name))
            kind = kind_of(old) if old else None
            if not kind:
                raise LlmcError("this connection cannot be changed here")
        else:
            kind, old = str(body.get("kind")), None
            if kind not in KINDS:
                raise LlmcError("wrong format")
            name = KINDS[kind].name
            if name in own or name in self.session.cfg.mcp_servers:
                raise LlmcError(f"there is already a connection {name!r}", "Change that one.")
            if kind in SCRIPTS:
                installer.part(SCRIPTS[kind])
        try:
            new = _changed(kind, old or self._template(kind), given, old is None)
        except ValueError:
            raise LlmcError("this connection has settings that the form does not know", f"Change it by hand in {config.user_path()}") from None
        problem, notes = self._try(name, kind, new)
        try:
            changed = rewrite(text, name, old, new) if new != old else text
        except ValueError:
            raise LlmcError("llmc cannot make this change", f"Change it by hand in {config.user_path()}") from None
        works = [] if problem else notes[:1]
        return self._review(text, changed, False) | {"problem": problem, "works": works, "notes": notes[1:], "lines": []}

    def _review(self, old: str, new: str, server: bool) -> dict:
        """Keep a change for "save", and show which lines differ."""
        self.checked = {"id": secrets.token_hex(8), "old": old, "new": new, "server": server}
        diff = [line for line in unified_diff(old.splitlines(), new.splitlines(), n=0, lineterm="")][2:]
        return {"id": self.checked["id"], "path": str(config.user_path()), "diff": [line for line in diff if not line.startswith("@@")]}

    def _check_server(self, body: dict) -> dict:
        self.checked = None
        text, _ = self._open(body, server=True)
        given = body.get("values")
        if not isinstance(given, dict):
            raise LlmcError("wrong format")
        changes, wanted = self.server.changes(str(body["kind"]), given, tomllib.loads(text))
        try:
            changed = edit(text, changes)
        except (ValueError, AttributeError, StopIteration):
            raise LlmcError("llmc cannot make this change", f"Change it by hand in {config.user_path()}") from None
        found = self.server.attempt(changed, wanted)
        works = [] if found["problem"] else ["The connection works."]
        return self._review(text, changed, True) | found | {"works": works}

    def _try(self, name: str, kind: str, spec: dict) -> tuple[str, list[str]]:
        """Start the program once with these settings. Takes tools it does not have off the lists."""
        server = Server(name, self._effective(name, spec | {"trust": []}) | {"tools": None}, self.session.cfg.key_names)
        try:
            server.start()
            have = {plain(t["name"]) for t in server.tools}
            for key in ("trust", "tools"):  # or the server would be refused
                if key in spec and (lost := [t for t in spec[key] if plain(t) not in have]):
                    spec[key] = [t for t in spec[key] if t not in lost]
            offered = server.offered()
            notes = [f"It works, and offers {len(offered)} tools."]
            if kind == "oracle":
                notes += self._unknown(server, spec.get("connections") or [])
            return "", notes
        except LlmcError as e:
            return f"{e}" + (f" ({e.hint})" if e.hint else ""), []
        finally:
            server.stop()

    @staticmethod
    def _unknown(server: Server, wanted: list[str]) -> list[str]:
        """Names that SQLcl does not list. Only a hint: how it writes the list depends on the version."""
        tool = next((t for t in server.tools if plain(t["name"]) == "list-connections"), None)
        if not tool:
            return []
        try:
            listed = server.call(tool, server.prepare(tool, {}, ""))
        except LlmcError:
            return []
        lost = [c for c in wanted if c.casefold() not in listed.casefold()]
        return [f"SQLcl does not list {', '.join(lost)}. Check the spelling, or save it first with conn -save."] if lost else []

    def _remove(self, body: dict) -> None:
        text, own = self._open(body)
        name = str(body.get("name"))
        if name not in own:
            raise LlmcError("this connection no longer exists")
        try:
            changed = rewrite(text, name, own[name], None)
        except ValueError:
            raise LlmcError("llmc cannot make this change", f"Remove [mcp.{name}] by hand from {config.user_path()}") from None
        self._store(text, changed)

    def _store(self, old: str, new: str, server: bool = False) -> None:
        if not server and (locked := self._locked()):
            raise LlmcError(locked)
        self._replace(old, new, lambda: self._apply(server=server))

    def test_command(self, folder: Path, command: object) -> None:
        """Set what runs the tests of a folder; an empty text turns it off."""
        session = self.session
        if coding.RUN_TESTS in session.cfg.disabled_tools:
            raise LlmcError("Your organization does not allow a test command.")
        if not isinstance(command, str) or not command.strip().isprintable():
            raise LlmcError("the command must be one line of text")
        command, path = command.strip(), config.user_path()
        text = self._read()[0]
        own = config._test_commands(tomllib.loads(text).get("test_commands", {}), path)
        name = config.Config(test_commands=own).test_folder(folder) or str(folder)
        if not command and name not in own:
            if session.cfg.test_command(folder):
                raise LlmcError("Your organization set this command, so it cannot be removed here.")
            return
        try:
            changed = edit(text, [(("test_commands",), name, command or None)])
        except (ValueError, AttributeError, StopIteration):
            raise LlmcError("llmc cannot make this change", f"Change it by hand in {path}") from None

        def apply() -> None:
            session.cfg.test_commands = config.load(session.cfg.given, session.cfg.profile).test_commands
            session._reread(always=True)

        self._replace(text, changed, apply)

    def _replace(self, old: str, new: str, apply: Callable[[], None]) -> None:
        """Write the file and use it, or bring the old one back."""
        path = config.user_path()
        if self._read()[0] != old:
            raise LlmcError("the configuration file was changed meanwhile", "Close this page and open it again.")
        raw = path.read_bytes() if path.exists() else None
        if raw is not None and new != old:
            backup = path.parent / "config-backups" / f"{datetime.now():%Y-%m-%d_%H%M%S}.toml"
            change(lambda: store._write(free(backup) if backup.exists() else backup, raw.decode("utf-8-sig")), path)
        if new != old:
            text = new.replace("\n", "\r\n") if raw and b"\r\n" in raw else new
            change(lambda: store._write(path, text), path)
        try:
            apply()
        except LlmcError:
            if new != old:  # back to what worked
                if raw is None:
                    change(path.unlink, path)
                else:
                    change(lambda: store._write(path, raw.decode("utf-8-sig")), path)
                apply()
            raise

    def _apply(self, again: bool = False, server: bool = False) -> None:
        """Use the connections and own tools that the file has now, and with server: everything else."""
        s = self.session
        found = self.server.load()
        if server:
            s.use(found, self.server.client(found))
        s.cfg.mcp_servers, s.cfg.custom_tools = found.mcp_servers, found.custom_tools
        s.connect(again)

    def _outlook_folders(self, body: dict) -> str:
        """The names of all folders and calendars, from the user's own Outlook."""
        spec = self._read()[1].get(str(body.get("name"))) or self._template("outlook")
        if kind_of(spec) != "outlook":
            raise LlmcError("wrong format")
        if not body.get("name"):
            installer.part(SCRIPTS["outlook"])
        command = [os.path.expandvars(part) for part in _options("outlook", spec["command"])[0]]
        try:
            done = subprocess.run(
                [shutil.which(command[0]) or command[0], *command[1:], "--list"], cwd=Path.home(), stdin=subprocess.DEVNULL,
                capture_output=True, timeout=90, env=environment(self.session.cfg.key_names) | {"PYTHONIOENCODING": "utf-8"},
            )  # fmt: skip
        except (OSError, subprocess.TimeoutExpired) as e:
            raise LlmcError(f"cannot ask Outlook: {e}") from None
        if done.returncode:
            raise LlmcError(done.stderr.decode("utf-8", "replace").strip()[-500:] or "Outlook did not answer")
        return done.stdout.decode("utf-8", "replace").replace("\r\n", "\n").strip()
