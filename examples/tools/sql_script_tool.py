"""Lets llmc run a SQL script that creates tables, exactly as it is in the file, with SQLcl.

The arguments of this script are the SQLcl program and the name of a connection
saved in SQLcl. The AI chooses only the file. It cannot choose the connection, and it
does not pass any SQL. Use a development database.

The whole script is checked first, and nothing runs if one statement is not allowed.
It creates things and never drops or changes data. Oracle commits each statement at once,
so what ran before an error stays.
"""

import json
import re
import secrets
import sys
from pathlib import Path

try:
    from plsql_check import literal
    from plsql_test_tool import CONNECTION, QUOTED, session
except ImportError:
    sys.exit("plsql_check.py or plsql_test_tool.py in the same folder is missing or too old. Run: llmc add table-maker")

ALLOWED = re.compile(
    r"CREATE\s+(?:(?:GLOBAL|PRIVATE)\s+TEMPORARY\s+)?TABLE\b"
    r"|CREATE\s+(?:UNIQUE\s+|BITMAP\s+)?INDEX\b"
    r"|CREATE\s+(?:SEQUENCE|VIEW)\b"
    r"|COMMENT\s+ON\b"
    r"|ALTER\s+TABLE\s+[\w$#.\s]+?\s+ADD\b",
    re.I,
)
# Parts of allowed statements that do more than create something in this database.
REFUSED = re.compile(r"\bEXTERNAL\b|@|&", re.I)
REFUSED_ALTER = re.compile(r"\b(?:DROP|MODIFY|RENAME|TRUNCATE|MOVE|EXCHANGE|SHRINK|SPLIT|MERGE)\b|\bSET\s+UNUSED\b", re.I)
# Lines for SQLcl that change nothing in the database. They are left out.
LEFT_OUT = re.compile(
    r"(?:SET\s+(?!ROLE\b|TRANSACTION\b|CONSTRAINTS?\b)|PROMPT\b|REM(?:ARK)?\b|SHOW?\s+ERR|WHENEVER\s)[^\n]*", re.I
)
SPACE = re.compile(r"\s+|--[^\n]*|/\*.*?\*/|/[ \t]*$", re.S | re.M)
END = re.compile(r";|^[ \t]*/[ \t]*$", re.M)

# One block, so that it stops at the first error. Each statement travels as text, and Oracle
# accepts only one in each text. So nothing in the file can become a command of SQLcl.
RUN = """declare
  c clob;
  n pls_integer := 0;
  procedure l(p varchar2) is
  begin
    dbms_lob.writeappend(c, length(p), p);
  end;
begin
{calls}
exception
  when others then
    dbms_output.put_line('{token}|' || n || '|' || sqlerrm);
end;
"""


def statements(text: str) -> tuple[list[tuple[int, str]], list[str]]:
    """The statements with their line numbers, and the lines that were left out. Stops if one is not allowed."""
    for number, line in enumerate(text.split("\n"), 1):
        if any(not (c == "\t" or c.isprintable()) for c in line):
            sys.exit(f"line {number}: has an invisible character")
    found, left_out, at = [], [], 0
    while True:
        while space := SPACE.match(text, at):
            at = space.end()
        if at >= len(text):
            break
        line = text.count("\n", 0, at) + 1
        if command := LEFT_OUT.match(text, at):
            left_out.append(command[0].strip())
            at = command.end()
            continue
        start, bare = at, ""
        while True:
            end, quoted = END.search(text, at), QUOTED.search(text, at)
            if not quoted or end and end.start() < quoted.start():
                break
            # A comment separates words; what a name or a text says does not matter.
            bare += text[at : quoted.start()] + (" " if quoted[0].startswith(("--", "/*")) else "_")
            at = quoted.end()
        if not end:
            sys.exit(f"line {line}: a semicolon, a quote or the end of a comment is missing: {_first(text[start:])}")
        bare += text[at : end.start()]
        at = end.end()
        _check(line, text[start:], bare)
        found.append((line, text[start : end.start()].rstrip()))
    if not found:
        sys.exit("the file has no statements")
    return found, left_out


def _first(text: str) -> str:
    return text.split("\n")[0].strip()[:80]


def _check(line: int, text: str, bare: str) -> None:
    if "'" in bare or '"' in bare or "/*" in bare:
        sys.exit(f"line {line}: a quoted text or a comment is not closed: {_first(text)}")
    if not ALLOWED.match(bare):
        sys.exit(
            f"line {line}: only CREATE TABLE, INDEX, SEQUENCE and VIEW, COMMENT ON, and ALTER TABLE ... ADD are allowed, "
            f"but not: {_first(text)}\nNothing was run."
        )
    wrong = REFUSED.search(bare) or (bare[:5].upper() == "ALTER" and REFUSED_ALTER.search(bare))
    if wrong:
        why = " Replace the variable by its value first." if wrong[0] == "&" else ""
        sys.exit(f"line {line}: {wrong[0]!r} is not allowed here: {_first(text)}{why}\nNothing was run.")


def block(found: list[tuple[int, str]], token: str) -> str:
    calls = []
    for number, (_, text) in enumerate(found, 1):
        calls += [f"  n := {number};", "  dbms_lob.createtemporary(c, true);"]
        for line in text.split("\n"):
            calls += [f"  l({literal(line[i : i + 500])});" for i in range(0, len(line), 500)]
            calls.append("  l(chr(10));")
        calls += ["  execute immediate c;", f"  dbms_output.put_line('{token}|' || n || '|ok');"]
    return RUN.format(calls="\n".join(calls), token=token)


def run(sqlcl: list[str], connection: str, path: Path) -> tuple[bool, str]:
    """Run a script. Returns whether all of it ran, and the report."""
    try:
        text = path.read_bytes().decode("utf-8-sig").replace("\r\n", "\n")
    except UnicodeDecodeError:
        sys.exit(f"{path.name} is not saved as UTF-8")
    found, left_out = statements(text)
    token = f"RUN-{secrets.token_hex(8)}"
    finished, output = session(sqlcl, connection, block(found, token))
    done = {int(n) for n in re.findall(rf"{token}\|(\d+)\|ok\b", output)}
    # SQLcl may break a long line, so the error is all that follows, up to the last line.
    wrong = re.search(rf"{token}\|(\d+)\|(?!ok\b)(.*?)(?=^(?:SQL>\s*)*END-|\Z)", output, re.S | re.M)
    lines = []
    for number, (line, statement) in enumerate(found, 1):
        failed = wrong and int(wrong[1]) == number
        state = "done" if number in done else "FAILED" if failed else "not run" if wrong else "UNKNOWN"
        lines.append(f"{number}. {state}: line {line}, {_first(statement)}")
        if failed:
            lines.append(f"   {' '.join(wrong[2].split())}")
    good = finished and not wrong and len(done) == len(found)
    if good:
        lines.insert(0, f"RESULT: all {len(found)} statements ran")
    elif wrong:
        lines.insert(0, f"RESULT: stopped at statement {wrong[1]} of {len(found)}. What is done stays in the database.")
    else:
        lines = ["NOT FINISHED. Look in the database which tables exist. SQLcl said:", output[-2000:] or "(nothing)", *lines]
    if left_out:
        lines.append(f"Left out, because these lines are only for SQLcl: {'; '.join(left_out)[:500]}")
    return good, "\n".join(lines)


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    if len(sys.argv) < 3 or not CONNECTION.fullmatch(sys.argv[-1]):
        sys.exit("the last part of the command must be the name of a saved SQLcl connection")
    *sqlcl, connection = sys.argv[1:]
    args = json.loads(sys.stdin.buffer.read())
    root = Path.cwd().resolve()  # llmc starts the tool in the agent's folder
    path = (root / args["file"]).resolve()
    if not path.is_relative_to(root):
        sys.exit(f"the file must be inside {root}")
    if path.suffix.lower() != ".sql" or not path.is_file():
        sys.exit(f"{args['file']} is not a .sql file")
    good, text = run(sqlcl, connection, path)
    print(text)
    if not good:
        sys.exit(1)


if __name__ == "__main__":
    main()
