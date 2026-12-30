"""Compiles PL/SQL source files and runs the tests, as the test command of llmc's Code mode.

    python plsql_check.py SQLCL CONNECTION SOURCE...

CONNECTION is the name of a connection saved in SQLcl, with its password. A SOURCE is a file,
a pattern such as src/*.pkb, or a folder; of a folder, all files with a usual PL/SQL ending count.
The tests are the files tests/test_*.sql, written as the skill plsql-tests says.

It ends with exit code 0 only if everything compiled and every test passed.

Compiling replaces the code in the database for everybody who uses that schema, and a rollback
does not bring the old one back. Use a development schema of your own.
"""

import re
import secrets
import sys
from pathlib import Path

try:
    from plsql_test_tool import CONNECTION, run_test, session
except ImportError:
    sys.exit("plsql_test_tool.py in the same folder is missing or too old. Run: llmc add plsql-tester")

ENDINGS = {".pks", ".pkb", ".pkg", ".pck", ".pls", ".plb", ".prc", ".fnc", ".trg", ".tps", ".tpb", ".typ"}
NAME = r'(?:"[\w$#]+"|[a-z][\w$#]*)'
UNIT = re.compile(
    r"CREATE\s+OR\s+REPLACE\s+(?:(?:NON)?EDITIONABLE\s+)?"
    r"(?P<kind>PACKAGE\s+BODY|TYPE\s+BODY|PACKAGE|TYPE|PROCEDURE|FUNCTION|TRIGGER)\s+"
    rf"(?:(?P<owner>{NAME})\s*\.\s*)?(?P<name>{NAME})(?![\w$#.])",
    re.I | re.A,
)
# What stands between units in many files, and is not needed here.
BETWEEN = re.compile(r"\s+|--[^\n]*|/\*.*?\*/|(?:SHOW?\s+ERR|SET\s|PROMPT\b|REM(?:ARK)?\b)[^\n]*", re.S | re.I)
ORDER = ("TYPE", "PACKAGE", "FUNCTION", "PROCEDURE", "TYPE BODY", "PACKAGE BODY", "TRIGGER")
SHOWN = 20  # errors of one unit

# Each unit travels as text, and only that one statement is run. So nothing else in a file can.
CREATE = """declare
  c clob;
  procedure l(p varchar2) is
  begin
    dbms_lob.writeappend(c, length(p), p);
  end;
begin
  dbms_lob.createtemporary(c, true);
{lines}
  execute immediate c;
exception
  when others then
    if sqlcode != -24344 then -- that one says: created, with compilation errors
      dbms_output.put_line('{token}|{number}|0|' || replace(sqlerrm, chr(10), ' '));
    end if;
end;
"""
REPORT = """declare
  procedure again(p_owner varchar2, p_name varchar2, p_type varchar2, p_alter varchar2) is
    l_count pls_integer;
  begin
    select count(*) into l_count from all_objects
     where owner = p_owner and object_name = p_name and object_type = p_type and status = 'INVALID';
    if l_count > 0 then
      execute immediate p_alter;
    end if;
  exception
    when others then null; -- report() says what is wrong
  end;
  procedure report(p_number pls_integer, p_owner varchar2, p_name varchar2, p_type varchar2) is
    l_status varchar2(20);
    l_count pls_integer := 0;
  begin
    select max(status) into l_status from all_objects
     where owner = p_owner and object_name = p_name and object_type = p_type;
    if l_status = 'VALID' then
      return;
    end if;
    for e in (select line, text from all_errors
               where owner = p_owner and name = p_name and type = p_type and attribute = 'ERROR'
               order by sequence) loop
      l_count := l_count + 1;
      if l_count <= {shown} then
        dbms_output.put_line('{token}|' || p_number || '|' || e.line || '|' || replace(e.text, chr(10), ' '));
      end if;
    end loop;
    if l_count = 0 then
      dbms_output.put_line('{token}|' || p_number || '|0|' || nvl(l_status, 'it does not exist after compiling'));
    end if;
  end;
begin
{calls}
end;
"""


class Unit:
    def __init__(self, file: str, first: int, text: str, head: re.Match):
        self.file, self.first, self.text = file, first, text
        self.kind = " ".join(head["kind"].upper().split())
        self.owner, self.name = self._stored(head["owner"]), self._stored(head["name"])
        # Oracle counts lines from the word that names the kind.
        self.offset = text[: head.start("kind")].count("\n")

    @staticmethod
    def _stored(name: str | None) -> str | None:
        return name and (name[1:-1] if name.startswith('"') else name.upper())

    def __str__(self) -> str:
        return f"{self.kind.lower()} {self.owner + '.' if self.owner else ''}{self.name}"

    def error(self, line: int, text: str) -> str:
        if not line:
            return f"COMPILE ERROR: {self.file}, {self}: {text}"
        lines = self.text.split("\n")
        at = line - 1 + self.offset
        source = f"\n    {lines[at].strip()}" if at < len(lines) else ""
        return f"COMPILE ERROR: {self.file} line {self.first + at}, {self}: {text}{source}"


def units(text: str, file: str) -> list[Unit]:
    """The units in a source file, which are separated by lines with only a slash."""
    found, line = [], 1
    for part in re.split(r"^[ \t]*/[ \t]*$", text, flags=re.M):
        rest = part
        while between := BETWEEN.match(rest):
            rest = rest[between.end() :]
        first = line + part[: len(part) - len(rest)].count("\n")
        line += part.count("\n")
        if not rest:
            continue
        head = UNIT.match(rest)
        if not head:
            sys.exit(
                f"{file} line {first}: only CREATE OR REPLACE of a package, type, procedure, function or trigger is "
                f"allowed, each followed by a line with a slash, but not: {rest.splitlines()[0][:80]}"
            )
        found.append(Unit(file, first, rest.rstrip(), head))
    return found


def literal(text: str) -> str:
    """A text as PL/SQL. Other characters than ASCII are written as codes, so that no program on the way changes them."""
    quoted = text.replace("'", "''")
    if text.isascii():
        return f"'{quoted}'"
    codes = quoted.replace("\\", "\\005C").encode("utf-16-be", "surrogatepass")
    pairs = [int.from_bytes(codes[i : i + 2], "big") for i in range(0, len(codes), 2)]
    return "unistr('" + "".join(chr(p) if p < 128 else f"\\{p:04X}" for p in pairs) + "')"


def create(unit: Unit, number: int, token: str) -> str:
    calls = []
    for line in unit.text.split("\n"):
        parts = [line[i : i + 500] for i in range(0, len(line), 500)]
        calls += [f"  l({literal(part)});" for part in parts]
        calls.append("  l(chr(10));")
    return CREATE.format(lines="\n".join(calls), token=token, number=number)


def report(found: list[Unit], token: str) -> str:
    again, calls = [], []
    for number, unit in enumerate(found):
        owner = literal(unit.owner) if unit.owner else "sys_context('USERENV', 'CURRENT_SCHEMA')"
        what = f"{owner}, {literal(unit.name)}, {literal(unit.kind)}"
        kind, _, body = unit.kind.partition(" ")
        part = " body" if body else " specification" if kind in ("PACKAGE", "TYPE") else ""
        place = f'"{unit.owner}".' if unit.owner else ""
        alter = f'alter {kind.lower()} {place}"{unit.name}" compile{part}'
        again.append(f"  again({what}, {literal(alter)});")
        calls.append(f"  report({number}, {what});")
    # Once more for those that were compiled before something they need.
    return REPORT.format(calls="\n".join(again + calls), token=token, shown=SHOWN)


def compile_all(sqlcl: list[str], connection: str, found: list[Unit]) -> list[str]:
    """Returns the errors."""
    token = f"UNIT-{secrets.token_hex(8)}"
    blocks = [create(unit, number, token) for number, unit in enumerate(found)]
    finished, output = session(sqlcl, connection, "/\n".join([*blocks, report(found, token)]).rstrip())
    problems = re.findall(rf"^(?:SQL>\s*)*{token}\|(\d+)\|(\d+)\|(.*)$", output, re.M)
    errors = list(dict.fromkeys(found[int(n)].error(int(line), text.strip()) for n, line, text in problems))
    if not finished:
        errors.append(f"NOT FINISHED. SQLcl stopped while compiling. It said:\n{output[-3000:] or '(nothing)'}")
    return errors


def sources(root: Path, names: list[str]) -> list[Path]:
    tests = root / "tests"
    found: list[Path] = []
    for name in names:
        if Path(name).is_absolute() or ".." in Path(name).parts:
            sys.exit(f"{name}: give the source files relative to the project folder")
        if (root / name).is_dir():
            here = [p for p in sorted((root / name).rglob("*")) if p.suffix.lower() in ENDINGS]
        else:
            here = sorted(root.glob(name))
        here = [p for p in here if p.is_file() and not p.is_relative_to(tests)]
        if not here:
            sys.exit(f"there are no source files: {name}")
        found += here
    return list(dict.fromkeys(found))


def check(sqlcl: list[str], connection: str, names: list[str], root: Path) -> bool:
    found: list[Unit] = []
    for path in sources(root, names):
        file = path.relative_to(root).as_posix()
        try:
            text = path.read_bytes().decode("utf-8-sig")
        except UnicodeDecodeError:
            sys.exit(f"{file} is not saved as UTF-8. Save it as UTF-8, or its special characters would be damaged")
        found += units(text.replace("\r\n", "\n"), file)
    if not found:
        sys.exit("the source files hold nothing to compile")
    scripts = sorted((root / "tests").glob("test_*.sql"))
    found.sort(key=lambda unit: ORDER.index(unit.kind))
    if errors := compile_all(sqlcl, connection, found):
        print("The tests did not run, because the code does not compile.\n" + "\n".join(errors))
        return False
    print(f"Compiled without errors: {', '.join(map(str, found))}", flush=True)
    if not scripts:
        print("NO TESTS: there is no file tests/test_*.sql")
        return False
    good = True
    for path in scripts:
        try:
            passed, text = run_test(sqlcl, connection, path)
        except SystemExit as e:  # the script holds something that is not allowed
            passed, text = False, f"REFUSED: {e}"
        good = good and passed
        if passed:
            text = text.partition("\n")[0]  # what failed must not drown
        print(f"\ntests/{path.name}\n{text}", flush=True)
    return good


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    if len(sys.argv) < 4 or not CONNECTION.fullmatch(sys.argv[2]):
        sys.exit("usage: python plsql_check.py SQLCL CONNECTION SOURCE...\nCONNECTION is the name of a saved SQLcl connection")
    sys.exit(0 if check([sys.argv[1]], sys.argv[2], sys.argv[3:], Path.cwd().resolve()) else 1)


if __name__ == "__main__":
    main()
