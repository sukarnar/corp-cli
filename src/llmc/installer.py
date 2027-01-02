"""Installs the example agents with everything they need and the prompt templates, and updates them later.

The text as it was installed is kept in .installed, next to the configuration file. An
update compares with it, so it can tell the user's changes from ours and keep both.
The configuration file is never changed; what is missing there is only shown.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import sys
import tomllib
from collections.abc import Iterator
from dataclasses import dataclass
from difflib import SequenceMatcher
from fnmatch import fnmatchcase
from pathlib import Path

from . import config, skills
from .errors import LlmcError
from .store import _write

WEB, GIT, OUTLOOK = "mcp/browser_server.py", "mcp/git_server.py", "mcp/outlook_server.py"
PLSQL_EVALS = tuple(
    f"skills/plsql-tests/evals/{name}" for name in ("evals.json", "files/shipping_api.sql", "files/audit_api.sql")
)
PDR_EVALS = tuple(f"skills/pdr/evals/{name}" for name in ("evals.json", "files/goals.md", "files/notes.md"))

# What each agent needs besides its own file.
AGENTS: dict[str, tuple[str, ...]] = {
    "apex": ("tools/apex_validate_tool.py",),
    "apex-theme": (
        "skills/apex-universal-theme-migration/SKILL.md",
        "skills/apex-universal-theme-migration/README.md",
        "skills/apex-universal-theme-migration/references/mapping.md",
        "skills/apex-universal-theme-migration/references/cleanup.md",
        "skills/apex-universal-theme-migration/scripts/apex_audit.py",
        "skills/apex-universal-theme-migration/scripts/apexlang_remap.py",
        "tools/apex_theme_tool.py",
    ),
    "briefing": (OUTLOOK, "briefing/briefing.py"),
    "browser": (WEB,),
    "database": ("skills/database/SKILL.md",),
    "documents": (),
    "email-checker": (),
    "email-compare": ("tools/compare_emails.py", "tools/compare_emails_tool.py"),
    "email-reader": ("agents/email-checker.md",),
    "fixer": (),
    "flexdeploy": ("skills/flexdeploy/SKILL.md", WEB),
    "git": (GIT,),
    "outlook": (OUTLOOK,),
    "outlook-calendar": (OUTLOOK,),
    "outlook-sender": (OUTLOOK,),
    "outlook-writer": (OUTLOOK,),
    "pdr": ("skills/pdr/SKILL.md", *PDR_EVALS),
    "plsql-tester": ("skills/plsql-tests/SKILL.md", *PLSQL_EVALS, "tools/plsql_test_tool.py", "tools/plsql_check.py"),
    "release": ("skills/release/SKILL.md", "skills/flexdeploy/SKILL.md", GIT, WEB),
    "reviewer": (),
    "servicenow": ("skills/servicenow/SKILL.md", WEB),
    "table-maker": ("tools/sql_script_tool.py", "tools/plsql_check.py", "tools/plsql_test_tool.py"),
    "travel": ("skills/travel/SKILL.md", WEB),
}

# The sections they need in the configuration file. CAPITALS are for the user to replace.
SECTIONS = {
    "mcp.web": """[mcp.web]
command = [{python}, {file}, "--allow", "SITE.example.com"]
""",
    "mcp.git": """[mcp.git]
command = [{python}, {file}, "--repo", 'C:\\PATH\\TO\\REPOSITORY']
trust = ["status", "diff", "log", "show", "branches"]
""",
    "mcp.outlook": """[mcp.outlook]
command = [{python}, {file}, "--folder", "Inbox", "Sent Items", "--calendar", "Calendar"{more}]
trust = ["folders", "search", "calendar"]
""",
    "mcp.oracle": """[mcp.oracle]
command = ['C:\\PATH\\TO\\sqlcl\\bin\\sql.exe', "-R", "4", "-mcp"]
read_only = true
connections = ["CONNECTION"]
trust = ["list-connections", "connect"]
""",
    "tools.apex_validate": """[tools.apex_validate]
description = "Check an APEXlang application with SQLcl. Returns 'Validation successful' or the errors."
command = [{python}, {file}, 'C:\\PATH\\TO\\sqlcl\\bin\\sql.exe']
ask = false

[tools.apex_validate.parameters]
folder = "Folder that holds application.apx, relative to the working folder, such as ."
""",
    "tools.apex_theme": """[tools.apex_theme]
description = "Audit an APEX SQL export before a move to Universal Theme 42, write a script that creates a menu from its tabs, or compare the exports from before and after. Writes reports to the folder theme-audit."
command = [{python}, {file}]

[tools.apex_theme.parameters]
export = "SQL export, relative to the working folder: a .sql file, a .zip file or the folder of a split export, such as before"
compare_with = "Usually empty. To compare, the export made after the switch, such as after"
menu_for_app = "Empty, or the application ID of the copy, to write a script that creates a navigation menu from its tabs"
""",
    "tools.plsql_test": """[tools.plsql_test]
description = "Run a PL/SQL test script in the development database and roll back. Returns the RESULT line and every PASS, FAIL and ERROR."
command = [{python}, {file}, 'C:\\PATH\\TO\\sqlcl\\bin\\sql.exe', 'DEVELOPMENT_CONNECTION']

[tools.plsql_test.parameters]
file = "Test script, relative to the working folder, such as tests/test_order_api.sql"
""",
    "tools.sql_script": """[tools.sql_script]
description = "Run a SQL script that creates tables, exactly as it is in the file, in the development database. Returns the RESULT line and the state of every statement."
command = [{python}, {file}, 'C:\\PATH\\TO\\sqlcl\\bin\\sql.exe', 'DEVELOPMENT_CONNECTION']
show = "file"

[tools.sql_script.parameters]
file = "SQL script, relative to the working folder, such as sql/create_customers.sql"
""",
    "tools.compare_emails": """[tools.compare_emails]
description = "Compare the emails in a source CSV file with a target CSV file. Returns YES or NO for each source email."
command = [{python}, {file}]
ask = false

[tools.compare_emails.parameters]
source = "Source CSV file, such as source.csv"
target = "Target CSV file, such as target.csv"
""",
}  # fmt: skip
SCRIPTS = {"mcp.web": WEB, "mcp.git": GIT, "mcp.outlook": OUTLOOK, "tools.compare_emails": "tools/compare_emails_tool.py",
           "tools.apex_validate": "tools/apex_validate_tool.py", "tools.plsql_test": "tools/plsql_test_tool.py",
           "tools.apex_theme": "tools/apex_theme_tool.py", "tools.sql_script": "tools/sql_script_tool.py"}  # fmt: skip
OPTIONS = {"outlook-writer": ("--drafts",), "outlook-sender": ("--drafts",),
           "outlook-calendar": ("--calendar", "--book"), "briefing": ("--calendar",)}  # fmt: skip
HINTS = {
    "apex": "Copy Oracle's APEXlang skills into {skills}. The README says how.",
    "briefing": 'Try it once, then schedule it: python "{home}briefing/briefing.py" --schedule 08:30 13:00',
    "documents": "Add a line such as  folder: C:\\work\\contracts  below description: in {home}agents/documents.md",
    "pdr": "Add a line such as  folder: C:\\work\\pdr  below description: in {home}agents/pdr.md, for the folder with your notes",
    "outlook-sender": 'It cannot send yet. Only if you want that, add "--send" at the end of command in [mcp.outlook]',
}

SETTINGS = ("Our database", "Our company", "The traveler", "My PDR")  # sections of skills that the user fills in


@dataclass
class Result:
    name: str  # under the folder of the configuration file
    path: Path
    state: str  # "new", "same", "updated", "merged", "replaced", "kept" or "deleted"
    backup: Path | None = None


def source() -> Path:
    here = Path(__file__).resolve().parent
    for folder in (here / "examples", here.parent.parent / "examples"):  # installed; in the repository
        if (folder / "agents").is_dir():
            return folder
    raise LlmcError("the example agents are missing from this installation", "Install llmc again from its folder.")


def home() -> Path:
    return config.user_path().parent


def target(name: str) -> str:
    """Where a file of the examples goes, such as mcp/git_server.py to git/git_server.py."""
    folder, _, rest = name.partition("/")
    return f"{rest.removesuffix('_server.py')}/{rest}" if folder == "mcp" else name


def _read(path: Path) -> str | None:
    try:
        return path.read_bytes().decode("utf-8-sig").replace("\r\n", "\n")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as e:
        raise LlmcError(f"cannot read {path}: {e}") from None


def _merge(base: str, mine: str, new: str) -> str | None:
    """Both sets of changes to the text, or None if they touch the same lines."""
    lines = base.splitlines(True)
    changes = set()
    for other in (mine, new):
        theirs = other.splitlines(True)
        for tag, a, b, c, d in SequenceMatcher(None, lines, theirs, autojunk=False).get_opcodes():
            if tag != "equal":
                changes.add((a, b, "".join(theirs[c:d])))
    out, at, inserted = [], 0, -1
    for start, end, text in sorted(changes):
        if start < at or inserted == start == end:
            return None
        out += [*lines[at:start], text]
        at = end
        inserted = start if start == end else -1
    return "".join(out + lines[at:])


def _bullets(text: str, heading: str) -> tuple[int, int] | None:
    """Where the list in a section of a skill starts and ends."""
    found = re.search(rf"^## {re.escape(heading)}\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    items = list(re.finditer(r"^- .*(?:\n(?:- |[ \t]+\S).*)*\n?", found[1], re.M)) if found else []
    return (found.start(1) + items[0].start(), found.start(1) + items[-1].end()) if items else None


def _carry(mine: str, new: str) -> str:
    """The new text with the user's settings: folder and model of an agent, the first section of a skill."""
    try:
        fields, _ = skills.parse(mine)
        ours, _ = skills.parse(new)
    except ValueError:
        return new
    for key in ("folder", "model"):
        if fields.get(key) and key not in ours:
            new = re.sub(r"^(description:.*\n)", lambda m, k=key: f"{m[1]}{k}: {fields[k]}\n", new, count=1, flags=re.M)
    for heading in SETTINGS:
        old, now = _bullets(mine, heading), _bullets(new, heading)
        if old and now:
            kept = mine[slice(*old)].rstrip("\n") + "\n"
            known = {line.split(":")[0] for line in kept.splitlines()}
            added = [line for line in new[slice(*now)].splitlines(True) if line.startswith("- ") and line.split(":")[0] not in known]
            new = new[: now[0]] + kept + "".join(added) + new[now[1] :]
    return new


def _without_settings(text: str) -> str:
    """To see whether a file differs only in the user's settings."""
    text = re.sub(r"^(?:folder|model):.*\n", "", text, flags=re.M)
    for heading in SETTINGS:
        if found := _bullets(text, heading):
            text = text[: found[0]] + text[found[1] :]
    return text


def _plan(name: str, replace: bool) -> tuple[str, str]:
    """(state, text to write) for a file of the examples."""
    new = _read(source() / name)
    path = home() / target(name)
    mine, base = _read(path), _read(home() / ".installed" / target(name))
    if mine is None:
        return "new", new
    if mine == new:
        return "same", new
    markdown = name.endswith(".md")
    if mine == base:
        return "updated", new
    if base == new:
        if not replace:
            return "same", mine  # only the user changed something
    elif markdown and base is not None and (merged := _merge(base, mine, new)) is not None:
        return "merged", merged
    elif markdown and base is None and _without_settings(mine) == _without_settings(new):
        return "same", mine
    if not replace:
        return "kept", mine
    text = _carry(mine, new) if markdown else new
    return ("same" if text == mine else "replaced"), text


def _apply(name: str, replace: bool) -> Result:
    state, text = _plan(name, replace)
    path = home() / target(name)
    backup = None
    try:
        if state == "replaced":
            number = 1
            while (backup := path.with_name(f"{path.name}.old{number if number > 1 else ''}")).exists():
                number += 1
            backup.write_bytes(path.read_bytes())
        if state not in ("same", "kept"):
            crlf = path.exists() and b"\r\n" in path.read_bytes()
            _write(path, text.replace("\n", "\r\n") if crlf else text)
        if state != "kept":
            _write(home() / ".installed" / target(name), _read(source() / name))
    except OSError as e:
        raise LlmcError(f"cannot write {path}: {e.strerror or e}") from None
    return Result(target(name), path, state, backup)


def part(name: str) -> None:
    """Install or update a single file, such as the program of a server."""
    _apply(name, False)


def files(names: list[str]) -> list[str]:
    for name in names:
        if name not in AGENTS:
            raise LlmcError(f"there is no example agent {name!r}", f"Available: {', '.join(AGENTS)}")
    return list(dict.fromkeys(f for name in names for f in (f"agents/{name}.md", *AGENTS[name])))


def install(names: list[str], replace: bool = False) -> list[Result]:
    return [_apply(name, replace) for name in files(names)]


def prompts(wanted: list[str], replace: bool = False) -> list[Result]:
    """Install or update the prompt templates, or those with these names or patterns such as db-*.

    A template that the user deleted comes back only if it is named without a pattern.
    """
    known = sorted(p.stem for p in (source() / "prompts").glob("*.md") if p.stem != "README")
    names = []
    for pattern in wanted or ["*"]:
        found = [name for name in known if fnmatchcase(name, pattern)]
        if not found:
            raise LlmcError(f"there is no prompt template {pattern!r}", f"Available: {', '.join(known)}")
        names += found
    results = []
    for name in dict.fromkeys(names):
        part = f"prompts/{name}.md"
        path = home() / part
        if name not in wanted and not path.exists() and (home() / ".installed" / part).exists():
            results.append(Result(part, path, "deleted"))
        else:
            results.append(_apply(part, replace))
    return results


def installed() -> list[str]:
    return [name for name in AGENTS if (home() / "agents" / f"{name}.md").is_file()]


def status() -> Iterator[tuple[str, str, str]]:
    """(name, state, description) of every example agent. The state is "", "installed", "update" or "changed"."""
    have = installed()
    for name in AGENTS:
        text = _read(source() / "agents" / f"{name}.md")
        state = ""
        if name in have:
            states = {_plan(f, False)[0] for f in files([name])}
            state = "changed" if "kept" in states else "installed" if states == {"same"} else "update"
        yield name, state, skills.parse(text)[0]["description"]


def _sections(name: str) -> list[str]:
    tools = skills.parse(_read(source() / "agents" / f"{name}.md"))[0].get("tools", "")
    needed = [key for key in SECTIONS if key.startswith("mcp.") and re.search(rf"\b{key[4:]}_", tools)]
    return needed + [key for key in SECTIONS if key.startswith("tools.") and re.search(rf"\b{key[6:]}\b", tools)]


def missing(names: list[str]) -> tuple[list[str], list[str]]:
    """What is still to do: (sections to add to the configuration file, other steps)."""
    try:
        cfg = config.load()
        known = {"mcp": cfg.mcp_servers, "tools": cfg.custom_tools}
    except LlmcError as e:
        raise LlmcError(f"the files are installed, but the configuration cannot be read: {e}", e.hint) from None
    sections: dict[str, str] = {}
    steps: list[str] = []
    for name in names:
        for key in _sections(name):
            kind, _, short = key.partition(".")
            script = home() / target(SCRIPTS[key]) if key in SCRIPTS else None
            options = OPTIONS.get(name, ()) if key == "mcp.outlook" else ()
            if short in known[kind]:
                command = known[kind][short]["command"]
                if lacking := [o for o in options if o not in command]:
                    steps.append(f"{name}: add {' '.join(json.dumps(o) for o in lacking)} at the end of command in [{key}]")
                used = [Path(part) for part in map(os.path.expandvars, command) if part.endswith(SCRIPTS.get(key, "?").split("/")[-1])]
                if used and script and used[0].expanduser().resolve() != script.resolve():
                    steps.append(f"[{key}] uses {used[0]}, not the file installed here: {script}")
                continue
            more = [o for n in names for o in OPTIONS.get(n, ()) if key == "mcp.outlook" and o != "--calendar"]
            sections[key] = SECTIONS[key].format(
                python=json.dumps(sys.executable, ensure_ascii=False),
                file=json.dumps(str(script), ensure_ascii=False),
                more="".join(f", {json.dumps(o)}" for o in dict.fromkeys(more)),
            )
        for part in AGENTS[name]:
            text = _read(home() / target(part)) if part.startswith("skills/") else None
            ours = _read(source() / part)
            for heading in SETTINGS:
                found = _bullets(ours, heading) if text else None
                if found and ours[slice(*found)] in text:
                    steps.append(f'Fill in the first section, "{heading}", of {home() / target(part)}')
        if name in HINTS:
            steps.append(f"{name}: " + HINTS[name].format(skills=home() / "skills", home=f"{home().as_posix()}/"))
        if WEB in AGENTS[name] and not importlib.util.find_spec("agentbrowser"):
            steps.append(f'Install the browser package: "{sys.executable}" -m pip install pyagentbrowser==0.45.1')
        if name in ("servicenow", "flexdeploy", "travel", "release", "browser"):
            steps.append(f"{name}: in [mcp.web], list the sites it may open after --allow. The README names the usual ones")
    for text in sections.values():
        tomllib.loads(text)
    return list(sections.values()), list(dict.fromkeys(steps))
