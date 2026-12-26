"""The text of Word, Excel and PDF files.

Word and Excel files are ZIP archives of XML, which Python can read by itself. PDF needs pypdf.
The files are untrusted: sizes are limited, and nothing in them is run or looked up.
"""

from __future__ import annotations

import io
import logging
import posixpath
import re
import sys
import time
import zipfile
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import PurePath
from xml.etree import ElementTree as ET

from .errors import LlmcError
from .text import clean, read_text

MAX_BYTES = 50_000_000
MAX_PART = 100_000_000  # of one unpacked XML file; a small archive can hold a huge one
MAX_TEXT = 2_000_000  # characters
MAX_SECONDS = 60  # for one PDF
NEW = {".docx": "Word", ".docm": "Word", ".xlsx": "Excel", ".xlsm": "Excel", ".pdf": "PDF"}
OLD = {".doc": ".docx", ".dot": ".docx", ".rtf": ".docx", ".xls": ".xlsx", ".xlsb": ".xlsx"}
OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"  # old Office files, and new ones with protection
CUT = "\n[the rest of this document was left out]"


def is_document(name: str) -> bool:
    return PurePath(name).suffix.lower() in NEW.keys() | OLD.keys()


def read(data: bytes, name: str) -> str:
    """The text of any file llmc can read."""
    suffix = PurePath(name).suffix.lower()
    if new := OLD.get(suffix):
        raise LlmcError(f"{name} has an older format that llmc cannot read. Save it as {new} first")
    if suffix not in NEW:
        return read_text(data, name)
    if len(data) > MAX_BYTES:
        raise LlmcError(f"{name} is larger than {MAX_BYTES // 1_000_000} MB")
    kind = NEW[suffix]
    if data.startswith(OLE):
        raise LlmcError(f"{name} is protected with a password or a company label, so llmc cannot read it")
    try:
        text = {"Word": _word, "Excel": _excel, "PDF": _pdf}[kind](data)
    except LlmcError as e:
        raise LlmcError(f"{name} {e}") from None
    except Exception as e:  # damaged files fail in many ways, also inside pypdf
        raise LlmcError(f"{name} is damaged or not a real {kind} file: {type(e).__name__}: {e}") from None
    text = clean(text.encode("utf-16", "surrogatepass").decode("utf-16", "replace")).strip()
    if not text:
        raise LlmcError(f"{name} contains no text")
    return text if len(text) <= MAX_TEXT else text[:MAX_TEXT] + CUT


# --- Office files -----------------------------------------------------------


def _local(name: str) -> str:
    """Without the namespace, which differs between the two variants of the format."""
    return name.rpartition("}")[2]


def _get(element: ET.Element, name: str) -> str | None:
    return next((v for k, v in element.attrib.items() if _local(k) == name), None)


def _child(element: ET.Element | None, *names: str) -> ET.Element | None:
    for name in names:
        element = next((c for c in element if _local(c.tag) == name), None) if element is not None else None
    return element


def _on(element: ET.Element | None) -> bool:
    """Whether a switch such as <w:vanish/> is there and not turned off."""
    return element is not None and _get(element, "val") not in ("0", "false", "off")


class _Package:
    def __init__(self, data: bytes):
        self.zip = zipfile.ZipFile(io.BytesIO(data))
        found = [path for kind, path in self.related("").values() if kind == "officeDocument"]
        if not found:
            raise LlmcError("is not a Word or Excel file")
        self.main = found[0]
        self.parts = self.related(self.main)

    def open(self, path: str):
        if self.zip.getinfo(path).file_size > MAX_PART:  # zipfile never unpacks more than this
            raise LlmcError("is too large when unpacked")
        return self.zip.open(path)

    def xml(self, path: str) -> ET.Element:
        with self.open(path) as f:
            return ET.parse(f).getroot()

    def related(self, path: str) -> dict[str, tuple[str, str]]:
        """What a part refers to: the kind and path for each id."""
        folder, name = posixpath.split(path)
        try:
            root = self.xml(posixpath.join(folder, "_rels", f"{name}.rels"))
        except KeyError:
            return {}
        return {
            r.get("Id", ""): (
                r.get("Type", "").rpartition("/")[2],
                posixpath.normpath(posixpath.join("/", folder, r.get("Target", ""))).lstrip("/"),
            )
            for r in root
            if r.get("TargetMode") != "External"
        }

    def part(self, kind: str) -> ET.Element | None:
        """The part of a kind that there is only one of, such as the styles."""
        path = next((p for k, p in self.parts.values() if k == kind), None)
        return self.xml(path) if path in self.zip.namelist() else None


# --- Word -------------------------------------------------------------------

# Deleted text is still in the file, and the older copy of a text box is a duplicate.
GONE = {"del", "moveFrom", "Fallback", "pPr", "rPr", "tblPr", "trPr", "tcPr", "sdtPr"}


class _Word:
    def __init__(self, data: bytes):
        self.package = _Package(data)
        self.hidden = False
        self.levels: dict[str | None, int] = {}  # heading styles
        styles = self.package.part("styles")
        for style in styles if styles is not None else ():
            name = _child(style, "name")
            title = (_get(name, "val") or "").lower() if name is not None else ""
            if m := re.fullmatch(r"heading ([1-9])", title):
                self.levels[_get(style, "styleId")] = int(m[1])
            elif title == "title":
                self.levels[_get(style, "styleId")] = 1

    def read(self) -> str:
        body = _child(self.package.xml(self.package.main), "body")
        out = list(self.blocks(body)) if body is not None else []
        for kind, title in (("footnotes", "Footnotes"), ("endnotes", "Endnotes"), ("comments", "Comments")):
            root = self.package.part(kind)
            notes = []
            for note in root if root is not None else ():
                text = " ".join(self.blocks(note)).strip()
                who = _get(note, "author") if kind == "comments" else f"[{_get(note, 'id')}]"
                if text:  # the lines between text and notes are stored as empty notes
                    notes.append(f"{who}: {text}" if kind == "comments" else f"{who} {text}")
            if notes:
                out += [f"## {title}", *notes]
        if self.hidden:
            out.append("[This document also has hidden text, which was left out.]")
        return "\n".join(out)

    def blocks(self, parent: ET.Element) -> Iterator[str]:
        """The paragraphs and tables, as lines."""
        for e in parent:
            tag = _local(e.tag)
            if tag == "p":
                if text := self.text(e).strip():
                    yield self.mark(e) + text
            elif tag == "tbl":
                yield from self.rows(e)
            elif tag not in GONE:
                yield from self.blocks(e)

    def mark(self, paragraph: ET.Element) -> str:
        style = _child(paragraph, "pPr", "pStyle")
        if style is not None and (level := self.levels.get(_get(style, "val"))):
            return "#" * level + " "
        return "- " if _child(paragraph, "pPr", "numPr") is not None else ""

    def rows(self, parent: ET.Element) -> Iterator[str]:
        for e in parent:
            tag = _local(e.tag)
            if tag == "tr":
                if _child(e, "trPr", "del") is None:
                    yield "| " + " | ".join(self.cells(e)) + " |"
            elif tag not in GONE:
                yield from self.rows(e)

    def cells(self, parent: ET.Element) -> Iterator[str]:
        for e in parent:
            tag = _local(e.tag)
            if tag == "tc":
                yield " ".join(" ".join(self.blocks(e)).split())
            elif tag not in GONE:
                yield from self.cells(e)

    def text(self, parent: ET.Element) -> str:
        out = []
        for e in parent:
            tag = _local(e.tag)
            if tag == "t":
                out.append(e.text or "")
            elif tag == "tab":
                out.append("\t")
            elif tag in ("br", "cr"):
                out.append("\n")
            elif tag == "noBreakHyphen":
                out.append("-")
            elif tag in ("footnoteReference", "endnoteReference"):
                out.append(f"[{_get(e, 'id')}]")
            elif tag == "r" and _on(_child(e, "rPr", "vanish")):
                self.hidden = True  # a reader does not see it, so it may be meant to mislead a model
            elif tag not in GONE:
                inner = self.text(e)
                out.append(f"\n{inner}\n" if tag == "p" else inner)  # a paragraph here is in a text box
        return "".join(out)


def _word(data: bytes) -> str:
    return _Word(data).read()


# --- Excel ------------------------------------------------------------------

DATES = {14, 15, 16, 17, 22, *range(27, 32), 36, *range(50, 59)}  # built-in number formats
TIMES = {18, 19, 20, 21, 22, 32, 33, 34, 35, 45, 46, 47}


def _format(number: int, code: str) -> str:
    """What a number format shows: "date", "time", "date time", "percent", zeros to fill up, or nothing."""
    if number in DATES | TIMES:
        return " ".join(["date"] * (number in DATES) + ["time"] * (number in TIMES))
    if number in (9, 10):
        return "percent"
    code = re.sub(r'"[^"]*"|\\.|[_*].|\[(?!h+\]|m+\]|s+\])[^\]]*\]', "", code.lower()).split(";")[0]
    if "general" in code:
        return ""
    clock = bool(re.search("[hs]", code))
    day = bool(re.search("[yd]", code)) or ("m" in code and not clock)
    if clock or day:
        return " ".join(["date"] * day + ["time"] * clock)
    return "percent" if "%" in code else code if re.fullmatch("0{2,}", code) else ""


def _number(text: str, style: str, base: datetime) -> str:
    value = float(text)
    if style == "percent":
        return f"{value * 100:.15g}%"
    if style.startswith("0"):
        return text.zfill(len(style)) if text.isdigit() else text
    if style == "time" and value >= 1:  # a duration, such as 30:15:00
        seconds = round(value * 86400)
        return f"{seconds // 3600}:{seconds // 60 % 60:02}:{seconds % 60:02}"
    if style:
        if style != "time" and value < 60 and base.year == 1899:
            value += 1  # Excel believes that 1900 had a 29 February
        when = base + timedelta(seconds=round(value * 86400))
        if style == "time":
            return f"{when:%H:%M:%S}"
        return f"{when:%Y-%m-%d}" if when.time() == datetime.min.time() else f"{when:%Y-%m-%d %H:%M:%S}"
    return text if text.lstrip("-").isdigit() else f"{value:.15g}"


def _letters(column: int) -> str:
    out = ""
    while column:
        column, rest = divmod(column - 1, 26)
        out = chr(65 + rest) + out
    return out


def _column(ref: str) -> int:
    number = 0
    for c in re.match("[A-Z]*", ref)[0]:
        number = number * 26 + ord(c) - 64
    return number


def _string(element: ET.Element) -> str:
    """The text of a string, without the hints for reading Japanese."""
    out = []
    for e in element:
        if _local(e.tag) == "t":
            out.append(e.text or "")
        elif _local(e.tag) != "rPh":
            out.append(_string(e))
    return "".join(out)


class _Excel:
    def __init__(self, data: bytes):
        self.package = _Package(data)
        self.book = self.package.xml(self.package.main)
        settings = _child(self.book, "workbookPr")
        late = settings is not None and _get(settings, "date1904") in ("1", "true")
        self.base = datetime(1904, 1, 1) if late else datetime(1899, 12, 30)
        strings = self.package.part("sharedStrings")
        self.strings = [_string(s) for s in strings] if strings is not None else []
        self.styles: list[str] = []
        styles = self.package.part("styles")
        if styles is not None:
            own = _child(styles, "numFmts")
            codes = {_get(f, "numFmtId"): _get(f, "formatCode") or "" for f in (own if own is not None else ())}
            formats = _child(styles, "cellXfs")
            for x in formats if formats is not None else ():
                number = _get(x, "numFmtId") or "0"
                self.styles.append(_format(int(number), codes.get(number, "")))

    def read(self) -> str:
        out, left = [], MAX_TEXT
        sheets = _child(self.book, "sheets")
        for sheet in sheets if sheets is not None else ():
            kind, path = self.package.parts.get(_get(sheet, "id") or "", ("", ""))
            if kind != "worksheet":  # a chart
                continue
            hidden = " (hidden)" if _get(sheet, "state") in ("hidden", "veryHidden") else ""
            lines, more = self.sheet(path, left)
            out += [f"## Sheet: {_get(sheet, 'name')}{hidden}", *(lines or ["(empty)"]), ""]
            left -= sum(map(len, lines))
            if more:
                out.append(CUT.strip())
                break
        return "\n".join(out)

    def sheet(self, path: str, limit: int) -> tuple[list[str], bool]:
        """The rows as lines, and whether some were left out."""
        rows: list[tuple[int, dict[int, str]]] = []
        size = number = 0
        more = False
        with self.package.open(path) as f:
            for _, e in ET.iterparse(f):
                if _local(e.tag) != "row":
                    continue
                number = int(_get(e, "r") or number + 1)
                cells, column = {}, 0
                for c in e:
                    if _local(c.tag) != "c":
                        continue
                    column = _column(_get(c, "r") or "") or column + 1
                    if text := " ".join(self.cell(c).split()):
                        cells[column] = text
                        size += len(text) + 3
                e.clear()
                if cells:
                    rows.append((number, cells))
                if size > limit:
                    more = True
                    break
        used = sorted({column for _, cells in rows for column in cells})
        lines = ["Row | " + " | ".join(map(_letters, used))] if used else []
        for number, cells in rows:
            shown = [cells.get(column, "") for column in used if column <= max(cells)]
            lines.append(f"{number} | " + " | ".join(shown))
        return lines, more

    def cell(self, c: ET.Element) -> str:
        kind, value = _get(c, "t") or "n", _child(c, "v")
        if kind == "inlineStr":
            inside = _child(c, "is")
            return _string(inside) if inside is not None else ""
        if value is None or not value.text:
            formula = _child(c, "f")  # never calculated, so there is no result
            return "" if formula is None or value is not None else f"={formula.text or '(formula)'}"
        text = value.text
        if kind == "s":
            return self.strings[int(text)]
        if kind == "b":
            return "TRUE" if text == "1" else "FALSE"
        if kind != "n":
            return text
        style = int(_get(c, "s") or 0)
        try:
            return _number(text, self.styles[style] if style < len(self.styles) else "", self.base)
        except (ValueError, OverflowError):
            return text


def _excel(data: bytes) -> str:
    return _Excel(data).read()


# --- PDF --------------------------------------------------------------------


def _pdf(data: bytes) -> str:
    try:
        import pypdf
        from pypdf.errors import DependencyError
    except ImportError:
        raise LlmcError(
            f'cannot be read, because the package pypdf is missing. Install it: "{sys.executable}" -m pip install pypdf'
        ) from None
    logging.getLogger("pypdf").setLevel(logging.CRITICAL)  # it reports every small defect
    end = time.monotonic() + MAX_SECONDS
    try:
        reader = pypdf.PdfReader(io.BytesIO(data))
        # Many files only restrict printing or editing, and open without a password.
        if reader.is_encrypted and not reader.decrypt(""):
            raise LlmcError("is protected with a password, so llmc cannot read it")
        count = len(reader.pages)
        out, empty, size = [], 0, 0
        for number, page in enumerate(reader.pages, 1):
            text = page.extract_text().strip()
            empty += not text
            size += len(text)
            out.append(f"## Page {number} of {count}\n{text or '[no text on this page; it may be a picture]'}")
            if number < count and (size > MAX_TEXT or time.monotonic() > end):
                out.append(CUT.strip())
                break
    except DependencyError:
        raise LlmcError(
            f'is encrypted, and reading it needs one more package: "{sys.executable}" -m pip install cryptography'
        ) from None
    if empty == len(out):
        raise LlmcError("contains no text. It is probably a scan, which llmc cannot read")
    return "\n\n".join(out)
