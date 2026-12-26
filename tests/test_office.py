"""Making Word and Excel files, read back with the reader of documents.py."""

import base64
import io
import zipfile
from xml.etree import ElementTree as ET

import pytest
from test_gui import start  # noqa: F401
from test_llmc import isolated, pki, run, serve  # noqa: F401 (fixtures)
from test_tools import approve, llm, work  # noqa: F401

from llmc import documents, office, store
from llmc.errors import LlmcError

TABLE = "## Orders\n\n| ID | Sum |\n|---|---:|\n| 007 | 1,234.50 |\n| **b** | =1+1 |\n"


def back(text, name):
    data = office.write(text, name)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        assert z.testzip() is None
        for part in z.namelist():
            ET.fromstring(z.read(part))
    return documents.read(data, name)


def test_excel_values():
    given = ["12", "-5", "0.5", "1,234", "1,234.5", "12.5%", "50%", "$1,234.50", "-$3", "\u20ac5", "2026-03-01", "2026-03-01 14:30"]
    text = ["01234", "1234567890123456", "=1+1", "+1", "1,23", "1.2.3", "12-34", "2026-02-30", "1899-01-01", "$5%", "--5", "TRUE", "1e5", "\u0663"]
    rows = "".join(f"| {v} |\n" for v in given + text)
    data = office.write(f"| V |\n|---|\n{rows}", "x.xlsx")
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        root = ET.fromstring(z.read("xl/worksheets/sheet1.xml"))
        assert b"<f" not in z.read("xl/worksheets/sheet1.xml")
    cells = [c for c in root.iter() if c.tag.endswith("}c")][1:]
    assert ["t" not in c.attrib for c in cells] == [True] * len(given) + [False] * len(text)
    values = [line.split(" | ", 1)[1] for line in documents.read(data, "x.xlsx").splitlines()[3:]]
    assert values[: len(given)] == ["12", "-5", "0.5", "1234", "1234.5", "12.5%", "50%", "1234.5", "-3", "5", "2026-03-01", "2026-03-01 14:30:00"]
    assert values[len(given) :] == text


def test_sheet_names():
    table = "\n| a |\n|---|\n| 1 |\n\n"
    titles = ["Q1/Q2: [x]", "Q1/Q2: [x]", "History", "'", "y" * 40, "Y" * 40, "**b** & <c>"]
    names = [name for name, _ in office.sheets(list(office.parse(table + "".join(f"# {t}\n{table}" for t in titles))))]
    assert names == ["Table", "Q1 Q2 x", "Q1 Q2 x 2", "History 2", "Table 2", "y" * 31, "Y" * 29 + " 2", "b & <c>"]
    assert all(len(n) <= 31 for n in names) and "## Sheet: b & <c>" in back(f"# {titles[-1]}\n{table}", "x.xlsx")


def test_tables_of_any_shape():
    text = back("A | B\n--- | ---\n1 | x \\| y | 3\n|  | <br> |\n\n|a|\n|-|\n", "x.xlsx")
    assert "1 | 1" not in text and "2 | 1 | x | y | 3" in text and "## Sheet: Table 2" in text
    for bad in ("no table", "a | b\nc | d", "```\n| a |\n|---|\n```", ""):
        with pytest.raises(LlmcError, match="no table"):
            office.write(bad, "x.xlsx")


def test_word():
    text = back(
        "# Title\nOne **bold** *it* `a*b`\ntwo [l](https://x.com)\n\n1. a\n   more\n2. b\n  - c\n\n> q\n\n"
        "```sql\nSELECT *\n  FROM t\n```\n***\n" + TABLE + "snake_case 2 * 3 * 4 \\* end\x00\ud800 <&>",
        "x.docx",
    )
    assert text.startswith("# Title\nOne bold it a*b\ntwo l (https://x.com)\n- a\nmore\n- b\n- c\nq\nSELECT *\n  FROM t\n## Orders\n")
    assert "| 007 | 1,234.50 |" in text and "| b | =1+1 |" in text and "snake_case 2 * 3 * 4 * end\ufffd <&>" in text
    with pytest.raises(LlmcError, match="no text"):
        office.write("\n \n", "x.docx")


def test_numbered_lists_start_again():
    data = office.write("1. a\n2. b\n\ntext\n\n1. c\n\n7. d\n\n```\nx\n```\n8. e", "x.docx")
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        body, numbers = z.read("word/document.xml").decode(), z.read("word/numbering.xml").decode()
    used = [part.split('"')[0] for part in body.split('<w:numId w:val="')[1:]]
    assert used == ["2", "2", "3", "3", "3"] and numbers.count("<w:num ") == 3


def test_tool(llm, work, approve):  # noqa: F811
    asked = approve("yes", "no")
    calls = [("save_document", {"path": p, "content": TABLE}) for p in ("out/r.xlsx", "r.docx", "out/r.xlsx", "r.csv", "../r.docx")]
    calls += [("save_document", {"path": "n.xlsx", "content": "none"}), ("write_file", {"path": "x.docx", "content": "x"})]
    _, results = llm(calls, "ok")
    assert results[0] == "Created out/r.xlsx, an Excel file with 1 sheet: Orders (2 rows)"
    assert "declined" in results[1] and not (work / "r.docx").exists()
    for result, why in zip(results[2:], ("exists already", "must end with", "outside", "no table", "save_document"), strict=True):
        assert result.startswith("Error") and why in result
    assert len(asked) == 2 and "Orders (2 rows)" in asked[0][1] and "=1+1" in asked[0][1]
    assert "2 | 007 | 1234.5" in documents.read((work / "out" / "r.xlsx").read_bytes(), "r.xlsx")


def test_a_file_that_appears_meanwhile_is_kept(tmp_path):
    (tmp_path / "r.docx").write_text("mine")
    with pytest.raises(LlmcError, match="exists already"):
        office.create(tmp_path / "r.docx", "x")
    assert (tmp_path / "r.docx").read_text() == "mine"


def test_page_exports_a_reply(start):  # noqa: F811
    page = start("x")
    for kind in ("docx", "xlsx"):
        status, body = page.post("/api/export", {"kind": kind, "text": TABLE})
        assert status == 200 and "007" in documents.read(base64.b64decode(body["data"]), f"a.{kind}")
    assert page.post("/api/export", {"kind": "xlsx", "text": "none"})[0] == 502
    assert page.post("/api/export", {"kind": "exe", "text": TABLE})[0] == 400


def test_page_remembers_folded_regions(start):  # noqa: F811
    page = start("x")
    assert page.get("/api/library")["closed"] == []
    assert page.post("/api/regions", {"closed": ["skills", "chats", "../x", 1]})[0] == 200
    assert page.get("/api/library")["closed"] == ["chats", "skills"]
    assert start("x").get("/api/library")["closed"] == ["chats", "skills"]  # another start, another port
    for body in ({}, {"closed": "skills"}):
        page.post("/api/regions", body)
        assert page.get("/api/library")["closed"] == []
    for text in ("{", "[]", '{"closed": 5}'):
        store.folder("gui.json").write_text(text)
        assert page.get("/api/library")["closed"] == []


def test_export_command(llm, work, monkeypatch, tmp_path):  # noqa: F811
    lines = iter(["/export a.xlsx", "go", "/export a.xlsx", "/export a.xlsx", '/export "b c.docx"', "/export", "/export a.pdf"])

    def typed(_):
        try:
            return next(lines)
        except StopIteration:
            raise EOFError from None

    monkeypatch.setattr("builtins.input", typed)
    (_, _, err), _ = llm(TABLE, args=("chat",))
    for part in ("no answer to save", "Orders (2 rows)", "exists already", "a Word document", "needs a name", "must end with"):
        assert part in err, part
    assert (work / "a.xlsx").exists() and (work / "b c.docx").exists()
