"""Checks that a SQL text is one plain Oracle query.

This is a second line of defence. The first must be a database account that can
only read: a query can call a stored function, and no check of the text can tell
what that function does.
"""

from __future__ import annotations

import re

# Reserved words that a plain query never contains outside quotes.
WRITES = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|GRANT|REVOKE|LOCK|INTO|BEGIN|DECLARE)\b"
)
# Oracle's own packages can write files, call web addresses or run any statement.
PACKAGES = re.compile(r"\b(?:DBMS|UTL|OWA|HTP|APEX|CTX|SDO|ORDS)_\w+|\b(?:HTTPURITYPE|URIFACTORY)\b")
HARMLESS = re.compile(
    r"\bDBMS_LOB\s*\.\s*(?:SUBSTR|GETLENGTH|INSTR)\b|\bDBMS_METADATA\s*\.\s*GET_DDL\b"
)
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
