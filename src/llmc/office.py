"""Makes Word and Excel files from Markdown, the format in which models answer.

Only the standard library is used. Cells are never written as formulas, so text from a
database or an email cannot become one.
"""

from __future__ import annotations

import io
import re
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path, PurePath
from xml.sax.saxutils import escape, quoteattr

from .errors import LlmcError
from .text import clean

KINDS = {".docx": "Word", ".xlsx": "Excel"}
MAX_CELL = 32_767  # characters, and more are not allowed by Excel
MAX_ROWS = 1_048_576
MAX_COLUMNS = 16_384

HEAD = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
TYPES = "http://schemas.openxmlformats.org/package/2006/content-types"
LINKS = "http://schemas.openxmlformats.org/package/2006/relationships"
OFFICE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
SHEET = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
WORD = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


@dataclass
class Block:
    kind: str  # "heading", "text", "item", "quote", "code", "table" or "line"
    text: str = ""
    level: int = 0  # of a heading from 1, of a list item from 0
    number: str = ""  # of an item in a numbered list
    rows: list[list[str]] = field(default_factory=list)


def is_office(name: str) -> bool:
    return PurePath(name).suffix.lower() in KINDS


def write(text: str, name: str) -> bytes:
    """The content of a new file with this name."""
    kind = KINDS.get(PurePath(name).suffix.lower())
    if not kind:
        raise LlmcError(f"{name} must end with .docx or .xlsx")
    # XML cannot hold these, not even escaped.
    text = re.sub("[\ud800-\udfff\ufffe\uffff]", "\ufffd", clean(text.replace("\r\n", "\n")))
    blocks = list(parse(text))
    return _word(blocks) if kind == "Word" else _excel(sheets(blocks))


def create(path: Path, text: str) -> str:
    """Make a new file. Returns what is in it. An existing file is never replaced: it may hold much more."""
    data = write(text, path.name)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as f:
            f.write(data)
    except FileExistsError:
        raise LlmcError(f"{path.name} exists already", "Choose another name.") from None
    except OSError as e:
        raise LlmcError(f"cannot write {path}: {e.strerror or e}") from None
    return about(text, path.name)


def about(text: str, name: str) -> str:
    if PurePath(name).suffix.lower() != ".xlsx":
        return "a Word document"
    found = [f"{title} ({len(rows) - 1} rows)" for title, rows in sheets(list(parse(clean(text.replace("\r\n", "\n")))))]
    return f"an Excel file with {len(found)} sheet{'s' if len(found) > 1 else ''}: {', '.join(found)}"


# --- Markdown ---------------------------------------------------------------

FENCE = re.compile(r"\s*(`{3,}|~{3,})\s*(\w*)")
ITEM = re.compile(r"(\s*)(?:[-*+]|(\d+)[.)])\s+(.*)")
RULER = re.compile(r"\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*")


def _cells(line: str) -> list[str]:
    line = re.sub(r"^\||(?<!\\)\|$", "", line.strip())
    return [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", line)]


def parse(text: str) -> Iterator[Block]:
    lines = text.split("\n")
    at = 0
    indents: list[int] = []

    def table(i: int) -> bool:
        return "|" in lines[i] and i + 1 < len(lines) and "|" in lines[i + 1] and bool(RULER.fullmatch(lines[i + 1]))

    while at < len(lines):
        line = lines[at]
        item = ITEM.fullmatch(line)
        if not item and line.strip() and not line[0].isspace():
            indents = []
        if fence := FENCE.match(line):
            start = at = at + 1
            while at < len(lines) and not lines[at].strip().startswith(fence[1]):
                at += 1
            yield Block("code", "\n".join(lines[start:at]), number=fence[2].lower())
            at += 1
        elif heading := re.match(r"(#{1,6})\s+(.*?)\s*#*$", line):
            yield Block("heading", heading[2], len(heading[1]))
            at += 1
        elif re.fullmatch(r"\s*([-*_])(\s*\1){2,}\s*", line):
            yield Block("line")
            at += 1
        elif table(at):
            rows = [_cells(line)]
            at += 2
            while at < len(lines) and "|" in lines[at]:
                rows.append(_cells(lines[at]))
                at += 1
            yield Block("table", rows=rows)
        elif line.startswith(">"):
            yield Block("quote", line.lstrip("> "))
            at += 1
        elif item:
            indent = len(item[1].expandtabs(4))
            while indents and indent < indents[-1]:
                indents.pop()
            if not indents or indent > indents[-1]:
                indents.append(indent)
            text = item[3]
            at += 1
            while at < len(lines) and lines[at][:1].isspace() and lines[at].strip() and not ITEM.fullmatch(lines[at]) and not FENCE.match(lines[at]):
                text += f"\n{lines[at].strip()}"
                at += 1
            yield Block("item", text, min(len(indents), 9) - 1, item[2] or "")
        elif line.strip():
            text = [line.strip()]
            at += 1
            while at < len(lines) and lines[at].strip() and not table(at) and not re.match(r"#{1,6}\s|>|\s*(```|~~~)", lines[at]) and not ITEM.fullmatch(lines[at]):
                text.append(lines[at].strip())
                at += 1
            yield Block("text", "\n".join(text))
        else:
            at += 1


INLINE = re.compile(
    r"(`+)(?P<code>.+?)\1|\*\*(?P<bold>.+?)\*\*|(?<![\w*])\*(?P<italic>[^\s*](?:[^*\n]*[^\s*])?)\*(?!\w)"
    r"|\[(?P<label>[^\]\n]+)\]\((?P<url>https?://[^\s)]+)\)|(?P<br><br\s*/?>)|\\(?P<sign>[\\`*_{}\[\]()#+.!|<>-])",
    re.S | re.I,
)


def runs(text: str, style: str = "") -> Iterator[tuple[str, str]]:
    """(text, style): the style has b for bold, i for italic, c for code."""
    at = 0
    for m in INLINE.finditer(text):
        if m.start() > at:
            yield text[at : m.start()], style
        at = m.end()
        if m["code"]:
            yield m["code"], style + "c"
        elif m["bold"]:
            yield from runs(m["bold"], style + "b")
        elif m["italic"]:
            yield from runs(m["italic"], style + "i")
        elif m["url"]:
            yield (m["url"] if m["label"] == m["url"] else f"{m['label']} ({m['url']})"), style
        else:
            yield "\n" if m["br"] else m["sign"], style
    if at < len(text):
        yield text[at:], style


def plain(text: str) -> str:
    return "".join(part for part, _ in runs(text))


# --- the package ------------------------------------------------------------


def _package(main: str, parts: dict[str, tuple[str, str]], extra: str = "") -> bytes:
    """parts: path -> (content type, XML). The first is the main part, the others belong to it."""
    folder, _, name = main.partition("/")
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        kinds = "".join(f'<Override PartName="/{path}" ContentType="{kind}"/>' for path, (kind, _) in parts.items())
        z.writestr("[Content_Types].xml", f'{HEAD}<Types xmlns="{TYPES}"><Default Extension="rels" '
                   f'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>{kinds}</Types>')  # fmt: skip
        z.writestr("_rels/.rels", f'{HEAD}<Relationships xmlns="{LINKS}"><Relationship Id="rId1" '
                   f'Type="{OFFICE}/officeDocument" Target="{main}"/></Relationships>')  # fmt: skip
        z.writestr(f"{folder}/_rels/{name}.rels", f'{HEAD}<Relationships xmlns="{LINKS}">{extra}</Relationships>')
        for path, (_, xml) in parts.items():
            z.writestr(path, HEAD + xml)
    return out.getvalue()


def _link(number: int, kind: str, target: str) -> str:
    return f'<Relationship Id="rId{number}" Type="{OFFICE}/{kind}" Target="{target}"/>'


# --- Excel ------------------------------------------------------------------

# The styles, by their place in STYLES below.
PLAIN, HEADER, WRAP, GROUPED, GROUPED2, PERCENT, PERCENT2, DATE, STAMP, DOLLAR, EURO, POUND = range(12)
FORMATS = {164: "yyyy-mm-dd", 165: "yyyy-mm-dd hh:mm:ss", 166: '"$"#,##0.00', 167: '"\u20ac"#,##0.00', 168: '"\u00a3"#,##0.00'}
MONEY = {"$": DOLLAR, "\u20ac": EURO, "\u00a3": POUND}
STYLES = (
    f'<styleSheet xmlns="{SHEET}"><numFmts count="{len(FORMATS)}">'
    + "".join(f"<numFmt numFmtId=\"{n}\" formatCode={quoteattr(code)}/>" for n, code in FORMATS.items())
    + '</numFmts><fonts count="2"><font><sz val="11"/><name val="Calibri"/></font>'
    '<font><b/><sz val="11"/><name val="Calibri"/></font></fonts><fills count="3"><fill><patternFill patternType="none"/></fill>'
    '<fill><patternFill patternType="gray125"/></fill><fill><patternFill patternType="solid"><fgColor rgb="FFE8EEF1"/></patternFill></fill></fills>'
    '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
    '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs><cellXfs count="12">'
    '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
    '<xf numFmtId="0" fontId="1" fillId="2" borderId="0" xfId="0" applyFont="1" applyFill="1"/>'
    '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0" applyAlignment="1"><alignment vertical="top" wrapText="1"/></xf>'
    + "".join(
        f'<xf numFmtId="{n}" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
        for n in (3, 4, 9, 10, 164, 165, 166, 167, 168)
    )
    + '</cellXfs><cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>'
)
NUMBER = re.compile(r"(-?)([$\u20ac\u00a3]?)(-?)(0|[1-9]\d*|[1-9]\d{0,2}(?:,\d{3})+)(\.\d+)?(%?)")


def sheets(blocks: list[Block]) -> list[tuple[str, list[list[str]]]]:
    """(name, rows) of every table, named by the heading above it."""
    found: list[tuple[str, list[list[str]]]] = []
    title, used = "", {"history"}  # Excel keeps this name for itself
    for block in blocks:
        if block.kind == "heading":
            title = plain(block.text)
        if block.kind != "table":
            continue
        base = re.sub(r"\s+", " ", re.sub(r"[\[\]:*?/\\]", " ", title)).strip("' ")[:31].strip("' ") or "Table"
        name, number = base, 1
        while name.lower() in used:
            number += 1
            name = f"{base[: 30 - len(str(number))]} {number}"
        used.add(name.lower())
        found.append((name, [[plain(c) for c in row] for row in block.rows]))
    if not found:
        raise LlmcError("there is no table to put into Excel", "Ask for the result as a table first.")
    return found


def _value(text: str) -> tuple[str, int] | None:
    """(number, style) for a cell that Excel can calculate with, or None for text."""
    if m := NUMBER.fullmatch(text):
        sign, money, inner, whole, rest, percent = m.groups()
        digits = whole.replace(",", "")
        rest = rest or ""
        # Excel keeps 15 digits, so a longer number, such as a card or account, must stay text.
        if len(digits) + len(rest) > 15 or (sign and inner) or (money and percent) or (inner and not money):
            return None
        minus = "-" if sign or inner else ""
        if percent:
            return repr(round(float(f"{minus}{digits}{rest}") / 100, 15)), PERCENT2 if rest else PERCENT
        style = MONEY[money] if money else PLAIN if "," not in whole else GROUPED2 if rest else GROUPED
        return f"{minus}{digits}{rest}", style
    if re.fullmatch(r"\d{4}-\d\d-\d\d(?:[ T]\d\d:\d\d(?::\d\d)?)?", text):
        try:
            when = datetime.fromisoformat(text)
        except ValueError:
            return None
        if when >= datetime(1900, 3, 1):  # Excel counts earlier days wrongly
            gone = when - datetime(1899, 12, 30)
            return (str(gone.days), DATE) if len(text) == 10 else (f"{gone.days + gone.seconds / 86400:.10f}", STAMP)
    return None


def _letters(column: int) -> str:
    out = ""
    while column:
        column, rest = divmod(column - 1, 26)
        out = chr(65 + rest) + out
    return out


def _sheet(rows: list[list[str]], first: bool) -> str:
    width = max(map(len, rows))
    if len(rows) > MAX_ROWS or width > MAX_COLUMNS:
        raise LlmcError("the table is too large for Excel")
    sizes = [max((len(line) for row in rows if c < len(row) for line in row[c].split("\n")), default=0) for c in range(width)]
    columns = "".join(
        f'<col min="{c}" max="{c}" width="{min(max(size + 3, 9), 60)}" customWidth="1"/>' for c, size in enumerate(sizes, 1)
    )
    out = []
    for r, row in enumerate(rows, 1):
        cells = []
        for c, text in enumerate(row, 1):
            ref = f"{_letters(c)}{r}"
            if not text:
                continue
            if r > 1 and (value := _value(text)):
                cells.append(f'<c r="{ref}" s="{value[1]}"><v>{value[0]}</v></c>')
                continue
            if len(text) > MAX_CELL:
                raise LlmcError(f"the text for cell {ref} is too long for Excel")
            style = HEADER if r == 1 else WRAP if "\n" in text or len(text) > 60 else PLAIN
            cells.append(f'<c r="{ref}" s="{style}" t="inlineStr"><is><t xml:space="preserve">{escape(text)}</t></is></c>')
        out.append(f'<row r="{r}">{"".join(cells)}</row>')
    end = f"{_letters(width)}{len(rows)}"
    return (
        f'<worksheet xmlns="{SHEET}"><dimension ref="A1:{end}"/><sheetViews><sheetView tabSelected="{int(first)}" workbookViewId="0">'
        '<pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>'
        f'<cols>{columns}</cols><sheetData>{"".join(out)}</sheetData><autoFilter ref="A1:{end}"/></worksheet>'
    )


def _excel(found: list[tuple[str, list[list[str]]]]) -> bytes:
    kind = "application/vnd.openxmlformats-officedocument.spreadsheetml"
    listed = "".join(f'<sheet name={quoteattr(name)} sheetId="{i}" r:id="rId{i}"/>' for i, (name, _) in enumerate(found, 1))
    parts = {
        "xl/workbook.xml": (
            f"{kind}.sheet.main+xml",
            f'<workbook xmlns="{SHEET}" xmlns:r="{OFFICE}"><sheets>{listed}</sheets></workbook>',
        ),
        "xl/styles.xml": (f"{kind}.styles+xml", STYLES),
    }
    links = _link(len(found) + 1, "styles", "styles.xml")
    for i, (_, rows) in enumerate(found, 1):
        parts[f"xl/worksheets/sheet{i}.xml"] = (f"{kind}.worksheet+xml", _sheet(rows, i == 1))
        links += _link(i, "worksheet", f"worksheets/sheet{i}.xml")
    return _package("xl/workbook.xml", parts, links)


# --- Word -------------------------------------------------------------------


def _runs(text: str, style: str = "") -> str:
    out = []
    for part, marks in runs(text, style):
        props = '<w:rFonts w:ascii="Consolas" w:hAnsi="Consolas" w:cs="Consolas"/>' * ("c" in marks)
        props += "<w:b/>" * ("b" in marks) + "<w:i/>" * ("i" in marks)
        out.append(_run(part, props))
    return "".join(out)


def _run(text: str, props: str = "") -> str:
    body = "<w:br/>".join(
        "<w:tab/>".join(f'<w:t xml:space="preserve">{escape(t)}</w:t>' if t else "" for t in line.split("\t"))
        for line in text.split("\n")
    )
    return f"<w:r>{f'<w:rPr>{props}</w:rPr>' if props else ''}{body}</w:r>"


def _paragraph(runs_: str, props: str = "") -> str:
    return f"<w:p>{f'<w:pPr>{props}</w:pPr>' if props else ''}{runs_}</w:p>"


def _grid(rows: list[list[str]]) -> str:
    width = max(map(len, rows))
    # Wide columns for long text, but not so narrow that a date is split.
    weights = [min(max([11, *(len(row[c]) for row in rows if c < len(row))]), 45) for c in range(width)]
    each = [9360 * w // sum(weights) for w in weights]
    fill = '<w:shd w:val="clear" w:color="auto" w:fill="E8EEF1"/>'
    out = []
    for r, row in enumerate(rows):
        cells = "".join(
            f'<w:tc><w:tcPr><w:tcW w:w="{each[c]}" w:type="dxa"/>{fill if r == 0 else ""}</w:tcPr>'
            + _paragraph(_runs(text, "b" if r == 0 else ""), '<w:spacing w:before="40" w:after="40"/>')
            + "</w:tc>"
            for c, text in enumerate(row + [""] * (width - len(row)))
        )
        out.append(f"<w:tr>{'<w:trPr><w:cantSplit/><w:tblHeader/></w:trPr>' if r == 0 else ''}{cells}</w:tr>")
    return (
        '<w:tbl><w:tblPr><w:tblStyle w:val="TableGrid"/><w:tblW w:w="0" w:type="auto"/></w:tblPr><w:tblGrid>'
        + "".join(f'<w:gridCol w:w="{w}"/>' for w in each)
        + f"</w:tblGrid>{''.join(out)}</w:tbl>"
        + _paragraph("", '<w:spacing w:after="80"/>')  # Word needs a paragraph after a table
    )


def _word_styles() -> str:
    headings = "".join(
        f'<w:style w:type="paragraph" w:styleId="Heading{n}"><w:name w:val="heading {n}"/><w:basedOn w:val="Normal"/>'
        f'<w:next w:val="Normal"/><w:qFormat/><w:pPr><w:keepNext/><w:spacing w:before="{before}" w:after="80"/>'
        f'<w:outlineLvl w:val="{n - 1}"/></w:pPr><w:rPr><w:b/><w:color w:val="0B5F73"/><w:sz w:val="{size}"/></w:rPr></w:style>'
        for n, size, before in ((1, 34, 320), (2, 28, 260), (3, 25, 220), (4, 23, 200), (5, 22, 180), (6, 22, 180))
    )
    edges = "".join(f'<w:{e} w:val="single" w:sz="4" w:space="0" w:color="A6B1B7"/>' for e in ("top", "left", "bottom", "right", "insideH", "insideV"))
    return (
        f'<w:styles xmlns:w="{WORD}"><w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" '
        'w:eastAsia="Calibri" w:cs="Calibri"/><w:sz w:val="22"/></w:rPr></w:rPrDefault><w:pPrDefault><w:pPr>'
        '<w:spacing w:after="120" w:line="264" w:lineRule="auto"/></w:pPr></w:pPrDefault></w:docDefaults>'
        '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/><w:qFormat/></w:style>'
        '<w:style w:type="table" w:default="1" w:styleId="TableNormal"><w:name w:val="Normal Table"/><w:tblPr><w:tblInd w:w="0" w:type="dxa"/>'
        '<w:tblCellMar><w:left w:w="108" w:type="dxa"/><w:right w:w="108" w:type="dxa"/></w:tblCellMar></w:tblPr></w:style>'
        f'{headings}<w:style w:type="table" w:styleId="TableGrid"><w:name w:val="Table Grid"/><w:basedOn w:val="TableNormal"/>'
        f"<w:tblPr><w:tblBorders>{edges}</w:tblBorders></w:tblPr></w:style></w:styles>"
    )


def _word(blocks: list[Block]) -> bytes:
    body: list[str] = []
    lists = 1  # list 1 has the bullets; every numbered list needs one of its own to start again
    starts: list[int] = []
    inside: dict[int, int] = {}  # the list of each level that is being continued
    for block in blocks:
        if block.kind == "item":
            inside = {k: v for k, v in inside.items() if k <= block.level}
            if not block.number:
                number = 1
                inside.pop(block.level, None)
            elif block.level in inside:
                number = inside[block.level]
            else:
                lists += 1
                starts.append(int(block.number[:6]))
                number = inside[block.level] = lists
            props = f'<w:numPr><w:ilvl w:val="{block.level}"/><w:numId w:val="{number}"/></w:numPr><w:spacing w:after="40"/>'
            body.append(_paragraph(_runs(block.text), props))
            continue
        if block.kind != "code":  # code between two steps does not end their list
            inside = {}
        if block.kind == "heading":
            body.append(_paragraph(_runs(block.text), f'<w:pStyle w:val="Heading{block.level}"/>'))
        elif block.kind == "text":
            body.append(_paragraph(_runs(block.text)))
        elif block.kind == "quote":
            body.append(_paragraph(_runs(block.text, "i"), '<w:ind w:left="567"/>'))
        elif block.kind == "code":
            font = '<w:rFonts w:ascii="Consolas" w:hAnsi="Consolas" w:cs="Consolas"/><w:sz w:val="19"/>'
            body.append(_paragraph(_run(block.text, font), '<w:shd w:val="clear" w:color="auto" w:fill="F3F5F6"/><w:spacing w:line="240" w:lineRule="auto"/>'))
        elif block.kind == "line":
            body.append(_paragraph("", '<w:pBdr><w:bottom w:val="single" w:sz="4" w:space="1" w:color="A6B1B7"/></w:pBdr>'))
        else:
            body.append(_grid(block.rows))
    if not body:
        raise LlmcError("there is no text to put into Word")

    def levels(ordered: bool) -> str:
        marks = [f"%{n + 1}." if ordered else "\u2022" for n in range(9)]
        return "".join(
            f'<w:lvl w:ilvl="{n}"><w:start w:val="1"/><w:numFmt w:val="{"decimal" if ordered else "bullet"}"/>'
            f'<w:lvlText w:val="{marks[n]}"/><w:lvlJc w:val="left"/>'
            f'<w:pPr><w:ind w:left="{(n + 1) * 425}" w:hanging="425"/></w:pPr></w:lvl>'
            for n in range(9)
        )

    numbering = (
        f'<w:numbering xmlns:w="{WORD}"><w:abstractNum w:abstractNumId="0"><w:multiLevelType w:val="hybridMultilevel"/>{levels(False)}</w:abstractNum>'
        f'<w:abstractNum w:abstractNumId="1"><w:multiLevelType w:val="hybridMultilevel"/>{levels(True)}</w:abstractNum>'
        '<w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num>'
        + "".join(
            f'<w:num w:numId="{i}"><w:abstractNumId w:val="1"/>'
            + "".join(f'<w:lvlOverride w:ilvl="{n}"><w:startOverride w:val="{start}"/></w:lvlOverride>' for n in range(9))
            + "</w:num>"
            for i, start in enumerate(starts, 2)
        )
        + "</w:numbering>"
    )
    kind = "application/vnd.openxmlformats-officedocument.wordprocessingml"
    page = '<w:sectPr><w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" w:header="708" w:footer="708" w:gutter="0"/></w:sectPr>'
    parts = {
        "word/document.xml": (f"{kind}.document.main+xml", f'<w:document xmlns:w="{WORD}"><w:body>{"".join(body)}{page}</w:body></w:document>'),
        "word/styles.xml": (f"{kind}.styles+xml", _word_styles()),
        "word/numbering.xml": (f"{kind}.numbering+xml", numbering),
    }
    return _package("word/document.xml", parts, _link(1, "styles", "styles.xml") + _link(2, "numbering", "numbering.xml"))
