"""Checks that a SQL text is one plain Oracle query.

This is a second line of defence. The first must be a database account that can
only read: a query can call a stored function, and no check of the text can tell
what that function does.
"""

from __future__ import annotations

import hashlib
import re

# Reserved words that a plain query never contains outside quotes.
WRITES = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|GRANT|REVOKE|LOCK|INTO|BEGIN|DECLARE)\b"
)
# Oracle's own packages can write files, call web addresses or run any statement.
PACKAGES = re.compile(r"\b(?:DBMS|UTL|OWA|HTP|APEX|CTX|SDO|ORDS)_\w+|\b(?:HTTPURITYPE|URIFACTORY)\b")
HARMLESS = re.compile(
    r"\bDBMS_LOB\s*\.\s*(?:SUBSTR|GETLENGTH|INSTR)\b|\bDBMS_METADATA\s*\.\s*GET_DDL\b"
    r"|\bDBMS_XPLAN\s*\.\s*DISPLAY_CURSOR\b"  # not DISPLAY, which takes a piece of SQL
)
# The SQLcl commands that read_only allows, each with one plain object name. No
# further words: "DDL t SAVE file" would write a file.
COMMAND = re.compile(
    r"\s*(DESC|DESCRIBE|INFO|DDL)[ \t]+((?:[A-Z][A-Z0-9_$#]*\.)?[A-Z][A-Z0-9_$#]*)\s*;?\s*",
    re.I | re.A,
)
# INFO is turned off by SQLcl's own limits (-R 4), so llmc asks the same as a query.
INFO = """
select kind, name, detail from (
select 1 grp, c.column_id pos, 'column' kind, c.column_name name,
c.data_type || case when c.char_length > 0 then '(' || c.char_length || ')'
when c.data_precision is not null then '(' || c.data_precision || ',' || c.data_scale || ')' end
|| case when c.nullable = 'N' then ' not null' end detail
from all_tab_columns c where c.owner = {owner} and c.table_name = {name}
union all
select 2, 0, case k.constraint_type when 'P' then 'primary key' when 'U' then 'unique key'
else 'foreign key' end, k.constraint_name,
listagg(kc.column_name, ', ') within group (order by kc.position)
|| case when r.table_name is not null then ' -> ' || r.owner || '.' || r.table_name end
from all_constraints k
join all_cons_columns kc on kc.owner = k.owner and kc.constraint_name = k.constraint_name
left join all_constraints r on r.owner = k.r_owner and r.constraint_name = k.r_constraint_name
where k.owner = {owner} and k.table_name = {name} and k.constraint_type in ('P', 'U', 'R')
group by k.constraint_type, k.constraint_name, r.owner, r.table_name
union all
select 3, 0, 'index', i.index_name,
listagg(ic.column_name, ', ') within group (order by ic.column_position)
|| case when i.uniqueness = 'UNIQUE' then ' (unique)' end
from all_indexes i
join all_ind_columns ic on ic.index_owner = i.owner and ic.index_name = i.index_name
where i.table_owner = {owner} and i.table_name = {name}
group by i.owner, i.index_name, i.uniqueness
) order by grp, pos, name
"""
PLAN = re.compile(r"\s*PLAN\s+(.*)", re.I | re.A | re.S)
EXPLAIN = "EXPLAIN PLAN SET STATEMENT_ID = '{id}' FOR "
CLOSERS = {"[": "]", "{": "}", "(": ")", "<": ">"}


class NotReadOnly(ValueError):
    pass


def _split(sql: str) -> tuple[str, str]:
    """Return (the SQL on one line without comments, the same with literals blanked).

    On one line, nothing in it can be read as a second statement or as a
    client command such as "@script" or "!command".
    """
    clean: list[str] = []
    bare: list[str] = []
    i = 0
    while i < len(sql):
        c = sql[i]
        if sql.startswith("--", i):
            end = sql.find("\n", i)
            i = len(sql) if end < 0 else end
            continue
        if sql.startswith("/*", i):
            end = sql.find("*/", i + 2)
            if end < 0:
                raise NotReadOnly("a comment is not closed")
            clean.append(" ")
            bare.append(" ")
            i = end + 2
            continue
        quote = re.compile(r"[nN]?[qQ]'(.)", re.S).match(sql, i)
        if quote and not (i and re.match(r"[\w$#]", sql[i - 1])):
            mark = quote[1]
            end = sql.find(CLOSERS.get(mark, mark) + "'", quote.end())
            end = end + 2 if end >= 0 else -1
        elif c == "'" or c == '"':
            end = i + 1
            while True:
                end = sql.find(c, end)
                if end < 0:
                    break
                if sql.startswith(c * 2, end):
                    end += 2
                    continue
                end += 1
                break
        else:
            if c in " \t\r\n":
                c = " "
            elif not (c.isalnum() or c in "_$#.,()*/+-=<>!^|:;%@&?[]{}~"):
                raise NotReadOnly(f"unexpected character {c!r}")
            clean.append(c)
            bare.append(c)
            i += 1
            continue
        if end < 0:
            raise NotReadOnly("a quoted text is not closed")
        text = sql[i:end]
        if any(ord(ch) < 32 for ch in text):
            raise NotReadOnly("a quoted text contains a line break or control character")
        clean.append(text)
        # Names in double quotes still count as names: "DBMS_LOCK" is DBMS_LOCK.
        bare.append(f" {text[1:-1]} " if c == '"' and PACKAGES.search(text.upper()) else " '' ")
        i = end
    return "".join(clean).strip(), "".join(bare).strip()


def explain(query: str) -> tuple[str, str]:
    """The statement that makes the plan of a checked query, without running it, and the query that shows it.

    The first one writes rows to the plan table, which normally are temporary and private to the session.
    """
    name = "llmc_" + hashlib.sha256(query.encode()).hexdigest()[:16]
    shown = f"select plan_table_output from table(dbms_xplan.display(null, '{name}', 'TYPICAL'))"
    return EXPLAIN.format(id=name) + query, shown


def read_only_command(text: str, plans: bool = False) -> tuple[str, str]:
    """Return ("sqlcl", command), or ("sql" or "plan", query) to send, or raise NotReadOnly."""
    if plans and (found := PLAN.fullmatch(text)):
        return "plan", read_only(found[1])
    found = COMMAND.fullmatch(text)
    if not found:
        more = ", and PLAN with one query" if plans else ""
        raise NotReadOnly(f"only DESC, INFO and DDL are allowed, with one object name{more}")
    word, name = found[1].upper(), found[2].upper()
    if word != "INFO":
        return "sqlcl", f"{'DDL' if word == 'DDL' else 'DESC'} {name}"
    owner, _, table = name.rpartition(".")
    owner = f"'{owner}'" if owner else "sys_context('USERENV', 'CURRENT_SCHEMA')"
    return "sql", read_only(INFO.format(owner=owner, name=f"'{table}'"))


def read_only(sql: str) -> str:
    """Return the query to send, or raise NotReadOnly."""
    clean, bare = _split(sql)
    if clean.endswith(";"):
        clean, bare = clean[:-1].rstrip(), bare[:-1].rstrip()
    upper = " ".join(bare.upper().split())
    if ";" in upper:
        raise NotReadOnly("only one statement is allowed")
    if not re.match(r"[( ]*(SELECT|WITH)\b", upper):
        raise NotReadOnly("only SELECT and WITH queries are allowed")
    if re.search(r"\bWITH (FUNCTION|PROCEDURE)\b", upper):
        raise NotReadOnly("functions defined inside a query are not allowed")
    if found := WRITES.search(upper):
        raise NotReadOnly(f"{found[1]} is not allowed")
    if re.search(r"\bNEXTVAL\b", upper):
        raise NotReadOnly("NEXTVAL changes a sequence")
    if found := PACKAGES.search(HARMLESS.sub("", upper)):
        raise NotReadOnly(f"{found[0]} is not allowed")
    return clean
