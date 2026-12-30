"""Lets llmc run a PL/SQL test script with SQLcl, and rolls back what it changed.

The arguments of this script are the SQLcl program and the name of a connection
saved in SQLcl. The AI cannot choose the connection. Use a development database.

The checks below stop mistakes. They cannot tell what the tested code does: if it
commits, that stays. Only the rights of the database account limit it.
"""

import json
import re
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path

# Comments, texts and names in double quotes, in the order Oracle reads them.
QUOTED = re.compile(
    r"--[^\n]*|/\*.*?\*/"
    r"|(?<![\w$#])n?q'(?:\[.*?\]|\(.*?\)|\{.*?\}|<.*?>|([^\s\[({<]).*?\1)'"
    r"|'(?:[^']|'')*'"
    r'|"(?P<name>[^"\n]*)"',
    re.S | re.I,
)
# What a rollback cannot undo, or what reaches outside the database.
REFUSED = re.compile(
    r"\bCOMMIT\b|\bEXECUTE\s+IMMEDIATE\b|\bAUTONOMOUS_TRANSACTION\b"
    r"|\bDBMS_(?!(?:OUTPUT|UTILITY|LOB|RANDOM|ASSERT)\b)\w+"
    r"|\bUTL_(?:FILE|HTTP|SMTP|MAIL|TCP|INADDR|URL|DBWS|RECOMP)\b"
)
RESULT = re.compile(r"^(?:SQL>\s*)*(PASS|FAIL|ERROR): (\S.*)$", re.M)

CONNECTION = re.compile(r"[\w.-]+")


def block(text: str) -> str:
    """Return the one PL/SQL block in a script, or stop with the reason."""
    for number, line in enumerate(text.split("\n"), 1):
        if any(not (c == "\t" or " " <= c <= "~") for c in line):
            sys.exit(f"line {number}: use only ASCII characters; write others with unistr")
    text = text.strip()
    if text.endswith("\n/"):
        text = text[:-2].rstrip()
    for line in text.split("\n"):
        # SQLcl would read these as its own commands, even inside a block.
        if line.strip() in ("/", ".") or line.lstrip().startswith(("@", "!", "$", "#")):
            sys.exit(f"only one PL/SQL block is allowed, without SQLcl commands: {line.strip()!r}")
    bare = QUOTED.sub(
        lambda m: " " if m[0].startswith(("--", "/*")) else f" {m['name'] or 0} ", text
    )
    if "'" in bare or '"' in bare or "/*" in bare:
        sys.exit("a quoted text or a comment is not closed")
    bare = bare.strip().upper()
    if not re.fullmatch(r"(?:DECLARE|BEGIN)\b.*\bEND(?:\s+[\w$#]+)?\s*;", bare, re.S):
        sys.exit("the file must hold one anonymous block: DECLARE ... BEGIN ... END;")
    if found := REFUSED.search(bare):
        sys.exit(f"{' '.join(found[0].split())} is not allowed in a test script")
    # Leave out comments before the block, where SQLcl still expects commands.
    while found := re.match(r"\s*(?:--[^\n]*\n|/\*.*?\*/)\s*", text, re.S):
        text = text[found.end() :]
    return text


def session(sqlcl: list[str], connection: str, script: str) -> tuple[bool, str]:
    """Run a script and roll back. Returns whether it came to its end, and what SQLcl printed."""
    end = f"END-{secrets.token_hex(8)}"  # printed only if nothing stopped before
    commands = f"""whenever sqlerror exit failure rollback
connect -name {connection}
set define off
set autocommit off
set serveroutput on size unlimited
{script}
/
rollback;
begin dbms_output.put_line('{end}'); end;
/
exit
"""
    # -R 3 turns off commands that run programs or read and write files.
    # SQLcl runs a login.sql it finds in its folder. Start it in an empty one, because
    # the AI may be able to write to the folder with the tests.
    with tempfile.TemporaryDirectory() as empty:
        try:
            done = subprocess.run(
                [*sqlcl, "-R", "3", "-S", "/nolog"],
                input=commands.encode(),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                cwd=empty,
            )
        except OSError as e:
            sys.exit(f"cannot start SQLcl: {e}")
    output = done.stdout.decode("utf-8", "replace").replace("\r\n", "\n").strip()
    return bool(re.search(rf"^(?:SQL>\s*)*{end}\s*$", output, re.M)), output


def run_test(sqlcl: list[str], connection: str, path: Path) -> tuple[bool, str]:
    """Run a test script. Returns whether every test passed, and the report."""
    script = block(path.read_text(encoding="utf-8-sig", errors="replace"))
    finished, output = session(sqlcl, connection, script)
    found = RESULT.findall(output)
    count = {kind: sum(k == kind for k, _ in found) for kind in ("PASS", "FAIL", "ERROR")}
    if not finished:
        return False, f"NOT FINISHED. The script stopped or did not start. SQLcl said:\n{output or '(nothing)'}"
    if not found:
        return False, "NO TESTS: the script ran but reported no PASS, FAIL or ERROR line."
    # The result first: a long output is cut off at its end.
    lines = [f"RESULT: {count['PASS']} passed, {count['FAIL']} failed, {count['ERROR']} errors"]
    lines += [f"{kind}: {text}" for kind, text in sorted(found, key=lambda f: f[0] == "PASS")]
    return count["PASS"] == len(found), "\n".join(lines)


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    if len(sys.argv) < 3 or not CONNECTION.fullmatch(sys.argv[-1]):
        sys.exit("the last part of the command must be the name of a saved SQLcl connection")
    *sqlcl, connection = sys.argv[1:]
    args = json.loads(sys.stdin.buffer.read())
    root = Path.cwd().resolve()  # llmc starts the tool in the agent's folder
    # The AI chooses the file, so keep it inside the agent's folder.
    path = (root / args["file"]).resolve()
    if not path.is_relative_to(root):
        sys.exit(f"the file must be inside {root}")
    if path.suffix.lower() != ".sql" or not path.is_file():
        sys.exit(f"{args['file']} is not a .sql file")
    print(run_test(sqlcl, connection, path)[1])


if __name__ == "__main__":
    main()
