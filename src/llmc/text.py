"""Decoding files and making untrusted text safe to show in a terminal."""

from __future__ import annotations

import re

from .errors import LlmcError

# Control characters could drive the terminal, so they are dropped from output.
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def clean(text: str) -> str:
    return CONTROL.sub("", text)


def visible(text: str) -> str:
    """Escape anything invisible, so an approval prompt shows exactly what will run."""
    return "".join(
        c if c.isprintable() or c in "\n\t" else c.encode("unicode_escape").decode()
        for c in text.replace("\r\n", "\n")
    )


def read_text(data: bytes, name: str) -> str:
    # PowerShell's ">" writes UTF-16 with a byte order mark.
    encoding = "utf-16" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig"
    try:
        return data.decode(encoding)
    except UnicodeDecodeError:
        raise LlmcError(f"{name} is not a UTF-8 or UTF-16 text file") from None
