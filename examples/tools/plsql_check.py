"""Compiles PL/SQL source files and runs the tests, as the test command of llmc's Code mode.

    python plsql_check.py SQLCL CONNECTION SOURCE...
    python plsql_check.py --copies CONNECTION
    python plsql_check.py --restore SQLCL CONNECTION COPY
    python plsql_check.py --accept SQLCL CONNECTION SOURCE...

CONNECTION is the name of a connection saved in SQLcl, with its password. A SOURCE is a file,
a pattern such as src/*.pkb, or a folder; of a folder, all files with a usual PL/SQL ending count.
The tests are the files tests/test_*.sql, written as the skill plsql-tests says.

It ends with exit code 0 only if everything compiled and every test passed.

Compiling replaces the code in the database for everybody who uses that schema, and a rollback
does not bring the old one back. Use a development schema of your own.

So before it compiles, it saves the code that it is about to replace in ~/.llmc/plsql-copies.
--copies lists these copies, and --restore compiles one again. If the code in the database is not
what this script left there the last time, somebody else changed it: then it stops. --accept
says that this change may be replaced; it compiles nothing.
"""

import hashlib
import json
import re
import secrets
import sys
import time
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
SUFFIX = dict(zip(ORDER, (".tps", ".pks", ".fnc", ".prc", ".tpb", ".pkb", ".trg"), strict=True))
SHOWN = 20  # errors of one unit
USAGE = "\n".join(re.findall(r"^    python .*$", __doc__, re.M))
COPIES = Path.home() / ".llmc" / "plsql-copies"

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
# Prints the source in the database. Everything that SQLcl could change on the way, such as spaces
# where it breaks a long line, travels as a code. The length shows whether all of it arrived.
READ = """declare
  procedure part(p_key varchar2, p_text varchar2) is
  begin
    dbms_output.put_line('{token}|' || p_key || '|' || p_text || '|');
  end;
  function safe(p varchar2) return varchar2 is
  begin
    return replace(replace(replace(replace(replace(replace(replace(
      asciistr(replace(p, '\\', chr(1))), '\\0001', '\\005C'), chr(1), '\\005C'), ' ', '\\0020'), chr(9), '\\0009'), chr(10), '\\000A'), chr(13), '\\000D'), '|', '\\007C');
  end;
  procedure source(p_number pls_integer, p_owner varchar2, p_name varchar2, p_type varchar2) is
    l_text varchar2(32767);
    l_length pls_integer := 0;
    l_count pls_integer;
    procedure flush is
    begin
      if l_text is not null then
        part(p_number, l_text);
        l_length := l_length + length(l_text);
        l_text := null;
      end if;
    end;
  begin
    for s in (select text from all_source
               where owner = p_owner and name = p_name and type = p_type order by line) loop
      for i in 0 .. trunc((nvl(length(s.text), 0) - 1) / 500) loop
        l_text := l_text || safe(substr(s.text, i * 500 + 1, 500));
        if length(l_text) > 2000 then
          flush;
        end if;
      end loop;
    end loop;
    flush;
    if l_length = 0 then
      select count(*) into l_count from all_objects
       where owner = p_owner and object_name = p_name and object_type = p_type;
      if l_count > 0 then
        l_length := -1; -- it is there, but this account may not read it
      end if;
    end if;
    part('length' || p_number, l_length);
  end;
begin
  part('schema', safe(sys_context('USERENV', 'CURRENT_SCHEMA')));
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
    if text.isascii() and "\r" not in text:
        return f"'{quoted}'"
    codes = quoted.replace("\\", "\\005C").encode("utf-16-be", "surrogatepass")
    pairs = [int.from_bytes(codes[i : i + 2], "big") for i in range(0, len(codes), 2)]
    return "unistr('" + "".join(chr(p) if p < 128 and p != 13 else f"\\{p:04X}" for p in pairs) + "')"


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


def read(found: list[Unit], token: str) -> str:
    calls = []
    for number, unit in enumerate(found):
        owner = literal(unit.owner) if unit.owner else "sys_context('USERENV', 'CURRENT_SCHEMA')"
        calls.append(f"  source({number}, {owner}, {literal(unit.name)}, {literal(unit.kind)});")
    return READ.format(calls="\n".join(calls), token=token)


def stored(output: str, token: str, found: list[Unit]) -> tuple[str, list[str]]:
    """The current schema, and the source of each unit in the database, or "" if it is not there."""
    parts: dict[str, str] = {}
    for key, text in re.findall(rf"{token}\|(\w+)\|([^|]*)\|", output):
        parts[key] = parts.get(key, "") + re.sub(r"\s", "", text)
    texts = []
    for number, unit in enumerate(found):
        text, length = parts.get(str(number), ""), parts.get(f"length{number}")
        if length == "-1":
            sys.exit(f"STOPPED, nothing was compiled: this account may not read {unit}, so there can be no safety copy of it")
        if length != str(len(text)) or "schema" not in parts:
            sys.exit(f"STOPPED: the code of {unit} did not arrive completely from the database")
        texts.append(plain(text))
    return plain(parts["schema"]), texts


def plain(text: str) -> str:
    """Undoes asciistr."""
    codes = re.compile(r"(?:\\[0-9A-F]{4})+")
    return codes.sub(lambda m: bytes.fromhex(m[0].replace("\\", "")).decode("utf-16-be", "surrogatepass"), text)


def mark(text: str) -> str:
    """Tells versions apart by what follows the name, without spaces at the ends of lines."""
    head = UNIT.match(text) or UNIT.match(f"create or replace {text}")
    rest = head.string[head.end() :] if head else text
    lines = "\n".join(line.rstrip() for line in rest.rstrip().split("\n"))
    return hashlib.sha256(lines.encode("utf-8", "surrogatepass")).hexdigest()


class Copies:
    """The safety copies of a connection, and what this script left in the database."""

    def __init__(self, connection: str):
        self.folder = COPIES / f"db-{connection}"
        self.file = self.folder / "known.json"
        try:
            self.known = json.loads(self.file.read_text("utf-8"))
        except (OSError, ValueError):
            self.known = {}

    @staticmethod
    def key(unit: Unit, schema: str) -> str:
        return f"{unit.kind} {unit.owner or schema}.{unit.name}"

    def remember(self, versions: dict[str, list[str]]) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        self.known.update({key: [mark(text) for text in texts] for key, texts in versions.items()})
        new = self.file.with_suffix(".new")
        new.write_text(json.dumps(self.known, indent=1), "utf-8")
        new.replace(self.file)

    def all(self) -> list[Path]:
        return sorted(p for p in self.folder.glob("2*") if p.is_dir())

    def save(self, schema: str, replaced: list[tuple[Unit, str]]) -> str:
        """Returns the name of the copy."""
        files: dict[str, bytes] = {}
        for unit, text in replaced:
            head = UNIT.match(f"create or replace {text}")
            if not head:
                sys.exit(f"STOPPED, nothing was compiled: cannot make a copy of {unit}, which starts with {text[:60]!r}")
            text = head.string
            if unit.owner and not head["owner"]:
                text = f'{text[: head.start("name")]}"{unit.owner}".{text[head.start("name") :]}'
            name = f"{unit.owner or schema}.{unit.name}"
            while any(name.lower() + SUFFIX[unit.kind] == other.lower() for other in files):
                name += "_"  # "abc" and ABC are two names in Oracle, but one file in Windows
            files[name + SUFFIX[unit.kind]] = f"{text.rstrip()}\n/\n".encode("utf-8", "surrogatepass")
        if (last := self.all()[-1:]) and {p.name: p.read_bytes() for p in last[0].iterdir()} == files:
            return last[0].name
        name = now = time.strftime("%Y-%m-%d_%H%M%S")
        number = 1
        while (self.folder / name).exists():
            number += 1
            name = f"{now}-{number}"
        part = self.folder / f"new-{name}"  # so that a copy with a usual name is complete
        part.mkdir(parents=True)
        for file, data in files.items():
            (part / file).write_bytes(data)
        part.rename(self.folder / name)
        return name

    def shown(self, name: str) -> str:
        return f"~/.llmc/plsql-copies/{self.folder.name}/{name}"


def look(sqlcl: list[str], connection: str, found: list[Unit]) -> tuple[str, list[str]]:
    token = f"COPY-{secrets.token_hex(8)}"
    finished, output = session(sqlcl, connection, read(found, token).rstrip())
    if not finished:
        sys.exit(f"NOT FINISHED. Nothing was compiled, because SQLcl could not read the current code. It said:\n{output[-3000:] or '(nothing)'}")
    return stored(output, token, found)


def compile_all(sqlcl: list[str], connection: str, found: list[Unit], check_changes: bool = True) -> list[str]:
    """Saves what it replaces, then compiles. Returns the errors."""
    copies = Copies(connection)
    schema, before = look(sqlcl, connection, found)
    keys = [copies.key(unit, schema) for unit in found]
    differ = [i for i, unit in enumerate(found) if before[i] and mark(before[i]) != mark(unit.text)]
    changed = [i for i in differ if keys[i] in copies.known and mark(before[i]) not in copies.known[keys[i]]]
    if changed and check_changes:
        name = copies.save(schema, [(found[i], before[i]) for i in changed])
        sys.exit(
            f"STOPPED, nothing was compiled: {', '.join(str(found[i]) for i in changed)} in the database is not what "
            "this command left there the last time. Somebody else changed it, or you did in another program.\n"
            f"That version is saved in {copies.shown(name)}. Compare it with your file, and take over what is missing.\n"
            "Only the user decides whether it may be replaced. If so, they run the same command once in a terminal, "
            "with --accept before the path of SQLcl."
        )
    if differ:
        name = copies.save(schema, [(found[i], before[i]) for i in differ])
        print(f"Saved what this replaces in the database: {', '.join(str(found[i]) for i in differ)}, in {copies.shown(name)}")
        if first := [str(found[i]) for i in differ if keys[i] not in copies.known]:
            print(f"NOTE: {', '.join(first)} was never compiled from here before. Check that your file lacks nothing of that copy.")
    hidden = [str(u) for i, u in enumerate(found) if not before[i] and u.owner and u.owner != schema]
    if hidden:
        print(f"NOTE: no copy of {', '.join(hidden)}: new, or this account may not see it")
    # Written first: if SQLcl is stopped while it compiles, either version can be there.
    copies.remember({key: [old, unit.text] for key, old, unit in zip(keys, before, found, strict=True)})

    token, after = f"UNIT-{secrets.token_hex(8)}", f"COPY-{secrets.token_hex(8)}"
    blocks = [create(unit, number, token) for number, unit in enumerate(found)]
    blocks += [report(found, token), read(found, after)]
    finished, output = session(sqlcl, connection, "/\n".join(blocks).rstrip())
    problems = re.findall(rf"^(?:SQL>\s*)*{token}\|(\d+)\|(\d+)\|(.*)$", output, re.M)
    errors = list(dict.fromkeys(found[int(n)].error(int(line), text.strip()) for n, line, text in problems))
    if finished:
        texts = stored(output, after, found)[1]
        copies.remember({key: [new, unit.text] for key, new, unit in zip(keys, texts, found, strict=True)})
        odd = [str(unit) for new, unit in zip(texts, found, strict=True) if mark(new) != mark(unit.text)]
        if odd and not errors:
            print(
                f"NOTE: {', '.join(odd)} reads back from the database differently from what was sent. "
                "So safety copies of it may not be exact. Check them before you rely on them."
            )
    else:
        errors.append(f"NOT FINISHED. SQLcl stopped while compiling. It said:\n{output[-3000:] or '(nothing)'}")
    return errors


def accept(sqlcl: list[str], connection: str, found: list[Unit]) -> None:
    copies = Copies(connection)
    schema, now = look(sqlcl, connection, found)
    copies.remember({copies.key(unit, schema): [text] for unit, text in zip(found, now, strict=True)})
    print("Accepted. The next run may replace what is in the database now, and saves a copy of it first.")
    print("Nothing was compiled or tested.")


def list_copies(connection: str) -> None:
    copies = Copies(connection)
    if not copies.all():
        print(f"There are no copies for {connection}.")
    for folder in copies.all():
        print(f"{folder.name}  {', '.join(sorted(p.name for p in folder.iterdir()))}")


def restore(sqlcl: list[str], connection: str, name: str) -> bool:
    """Compiles a copy again, or one file of it."""
    copies = Copies(connection)
    folder, _, file = name.replace("\\", "/").strip("/").partition("/")
    if folder not in [p.name for p in copies.all()]:
        sys.exit(f"there is no copy {folder!r}. See: python plsql_check.py --copies {connection}")
    paths = [p for p in sorted((copies.folder / folder).iterdir()) if not file or p.name == file]
    if not paths:
        sys.exit(f"there is no file {file!r} in the copy {folder}")
    found = []
    for path in paths:
        text = path.read_bytes().decode("utf-8", "surrogatepass").rstrip().removesuffix("/").rstrip()
        head = UNIT.match(text)
        if not head:
            sys.exit(f"{path.name} is not a copy that this script made")
        found.append(Unit(path.name, 1, text, head))
    found.sort(key=lambda unit: ORDER.index(unit.kind))
    errors = compile_all(sqlcl, connection, found, check_changes=False)
    if errors:
        print("The copy does not compile, as it is now in the database:\n" + "\n".join(errors))
        return False
    print(f"Restored in the database: {', '.join(map(str, found))}. The files of your project did not change.")
    return True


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


def load(names: list[str], root: Path) -> list[Unit]:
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
    return sorted(found, key=lambda unit: ORDER.index(unit.kind))


def check(sqlcl: list[str], connection: str, names: list[str], root: Path) -> bool:
    found = load(names, root)
    scripts = sorted((root / "tests").glob("test_*.sql"))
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
    try:
        run()
    except OSError as e:
        sys.exit(f"STOPPED, because the safety copy or a file could not be read or written: {e}")


def run() -> None:
    option, args = "", sys.argv[1:]
    if args and args[0].startswith("--"):
        option, *args = args
    if option == "--copies":
        args = ["", *args]
    count = {"": 3, "--accept": 3, "--restore": 3, "--copies": 2}.get(option, 99)
    exact = option in ("--restore", "--copies")
    if len(args) < count or (exact and len(args) > count) or not CONNECTION.fullmatch(args[1]):
        sys.exit(f"usage:\n{USAGE}\nCONNECTION is the name of a saved SQLcl connection")
    sqlcl, connection, *names = args
    root = Path.cwd().resolve()
    if option == "--copies":
        list_copies(connection)
    elif option == "--accept":
        accept([sqlcl], connection, load(names, root))
        sys.exit(1)  # no test ran, so as a test command it must not count as passed
    elif option == "--restore":
        sys.exit(0 if restore([sqlcl], connection, names[0]) else 1)
    else:
        sys.exit(0 if check([sqlcl], connection, names, root) else 1)


if __name__ == "__main__":
    main()
