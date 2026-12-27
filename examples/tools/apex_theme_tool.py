"""Lets llmc audit an APEX SQL export before a move to Universal Theme, and compare two exports.
It can also write a script that creates a navigation menu from old tabs. It never runs it.

It needs no database. It only writes reports, in the folder theme-audit of the working
folder. The work is done by apex_audit.py, which comes with the skill.
"""

import contextlib
import importlib.util
import io
import json
import sys
from pathlib import Path

AUDIT = Path(__file__).resolve().parent.parent / "skills/apex-universal-theme-migration/scripts/apex_audit.py"
OUTPUT = "theme-audit"
SHOWN = 60  # lines of each report that go to the model


def inside(root: Path, name: str) -> Path:
    # The AI chooses the files, so keep them inside the agent's folder.
    path = (root / name).resolve()
    if not path.is_relative_to(root):
        sys.exit(f"{name} is outside {root}")
    return path


def export(root: Path, name: str) -> str:
    path = inside(root, name)
    if not path.exists():
        sys.exit(f"{name} was not found")
    if path.is_file() and path.suffix.lower() not in (".sql", ".zip"):
        sys.exit(f"{name} is not a .sql file, a .zip file or a folder")
    return str(path)


def show(path: Path) -> None:
    lines = path.read_text(encoding="utf-8").splitlines()
    print(f"\n--- {OUTPUT}/{path.name}")
    print("\n".join(lines[:SHOWN]))
    if len(lines) > SHOWN:
        print(f"[{len(lines) - SHOWN} more lines in the file]")


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    args = json.loads(sys.stdin.buffer.read())
    if not AUDIT.is_file():
        sys.exit(f"the skill is not installed: {AUDIT} is missing. Run: llmc add apex-theme")
    spec = importlib.util.spec_from_file_location("apex_audit", AUDIT)
    audit = importlib.util.module_from_spec(spec)
    sys.dont_write_bytecode = True
    spec.loader.exec_module(audit)

    root = Path.cwd().resolve()  # llmc starts the tool in the agent's folder
    if not args["export"].strip():
        sys.exit("name the export")
    before, other = export(root, args["export"]), args["compare_with"].strip()
    out = inside(root, OUTPUT)
    copy = args["menu_for_app"].strip()
    if copy and other:
        sys.exit("use compare_with or menu_for_app, not both")
    if copy:
        audit.menu(before, copy, str(out))
        print(f"\nWritten: {OUTPUT}/navigation.csv and {OUTPUT}/create_navigation_menu.sql")
    elif other:
        audit.compare(before, export(root, other), str(out))
        show(out / "compare.csv")
    else:
        with contextlib.redirect_stdout(io.StringIO()):  # the summary is shown below
            audit.audit(before, str(out))
        for name in ("summary.md", "mapping.csv"):
            show(out / name)
        print(f"\nThe risks are in {OUTPUT}/risks.csv")


main()
