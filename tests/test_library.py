"""The ranked search over a folder of documents."""

import json
import os
import shutil
import sqlite3
import sys

import pytest
from test_documents import excel, p, word
from test_llmc import isolated, pki, run, serve, write_user  # noqa: F401 (fixtures)
from test_tools import llm, work  # noqa: F401

from llmc import agents, config, library, tools
from llmc.errors import LlmcError


@pytest.fixture
def shelf(work):  # noqa: F811
    (work / "a.txt").unlink()
    (work / "contracts").mkdir()
    pages = "".join(p(f"Filler number {i} about nothing in particular, only words. " * 6) for i in range(30))
    (work / "contracts" / "acme.docx").write_bytes(word(pages + p("Either party may terminate with 90 days notice.")))
    (work / "contracts" / "beta.md").write_text("# Beta\n\n## Ending\nThe K\u00fcndigungsfrist is REQ-123.\n", "utf-8")
    row = '<row r="{0}"><c t="inlineStr"><is><t>{1}</t></is></c><c><v>{0}</v></c></row>'
    rows = row.format(1, "Customer") + "".join(row.format(i, f"Client{i} " + "x" * 60) for i in range(2, 60))
    (work / "list.xlsx").write_bytes(excel(("Clients", "visible", rows)))
    (work / "bad.docx").write_bytes(b"broken")
    (work / "code.py").write_text("terminate = 90")
    (work / "credentials.txt").write_text("terminate hunter2")
    (work / "~$acme.docx").write_bytes(b"lock")
    return work


def search(box, query, **more):
    status, text = box.call("search_documents", json.dumps({"query": query} | more))
    assert status == "ok", text
    return text


def box():
    return tools.Toolbox(config.load(), {})


def test_finds_the_right_passage(shelf):
    b = box()
    text = search(b, "terminating contract")
    first = text.split("\n\n---")[0]
    assert first.startswith("--- contracts/acme.docx") and "90 days" in first
    line = int(first.split("from line ")[1].split("\n")[0])
    assert "terminate" in b.call("read_file", json.dumps({"path": "contracts/acme.docx", "start_line": line}))[1]
    assert "[searched 3 documents]" in text and "1 documents could not be read: bad.docx: is damaged" in text
    assert "hunter2" not in text and "code.py" not in text and "~$" not in text
    text = search(b, "kundigung")  # without the dots, and only the start of the word
    assert "contracts/beta.md, Ending, from line 3" in text and "REQ-123" in search(b, "REQ-123")
    assert "first row: 1 | Customer" in search(b, "client55")  # later rows know their columns
    assert "No passage" in search(b, "zebra") and "acme" not in search(b, "filler", pattern="*.md")
    assert search(b, "filler").count("--- contracts/acme.docx") == library.PER_FILE
    assert search(b, "filler", pattern="contracts/acme.docx").count("--- contracts/acme.docx") == 8


@pytest.mark.parametrize("query", ['"', "AND", "a OR (", 'x" OR text:y', "NEAR(a b)", "*", "-- ;", "text:terminate", "\x00a"])
def test_queries_are_only_words(shelf, query):
    status, text = box().call("search_documents", json.dumps({"query": query}))
    assert status == "ok" or "at least one word" in text


def test_only_changes_are_read_again(shelf, monkeypatch):
    read = []
    original = library.documents.read
    monkeypatch.setattr(library.documents, "read", lambda data, name: read.append(name) or original(data, name))
    search(box(), "x")
    assert sorted(read) == ["acme.docx", "bad.docx", "beta.md", "list.xlsx"]
    read.clear()
    (shelf / "contracts" / "acme.docx").unlink()
    (shelf / "contracts" / "beta.md").write_text("Now about zebras")
    (shelf / "new.txt").write_text("")
    b = box()
    assert "zebras" in search(b, "zebra") and "No passage" in search(b, "terminate") and "Ending" not in search(b, "REQ-123")
    assert read == ["beta.md"]
    db = sqlite3.connect(library.path_for(shelf))
    assert db.execute("SELECT count(*) FROM passages WHERE name LIKE '%acme%'").fetchone() == (0,)
    db.close()


def test_a_missing_package_is_tried_again(shelf, monkeypatch):
    (shelf / "x.pdf").write_bytes(b"%PDF")
    monkeypatch.setitem(sys.modules, "pypdf", None)
    assert "-m pip install pypdf" in search(box(), "x")
    monkeypatch.setattr(library.documents, "_pdf", lambda data: "About giraffes")
    assert "--- x.pdf" in search(box(), "giraffe")


def test_goes_on_when_the_time_was_up(shelf, monkeypatch):
    monkeypatch.setattr(tools, "INDEX_SECONDS", -1)
    assert "INCOMPLETE: 4 more" in search(box(), "terminate")
    monkeypatch.setattr(tools, "INDEX_SECONDS", 60)
    assert "INCOMPLETE" not in search(box(), "terminate")


def test_stop(shelf):
    b = box()
    b.cancelled = True
    with pytest.raises(LlmcError, match="stopped"):
        b.index(60)


def test_online_files_are_not_downloaded(shelf, monkeypatch):
    class Stat:
        st_mtime_ns, st_size, st_file_attributes = 1, 1, 0x400000

    shut = library.Library(None)
    real = type("P", (), {"stat": lambda self: Stat, "read_bytes": lambda self: pytest.fail("downloaded")})()
    state = shut.update([("cloud.docx", real)], 60)
    assert (state.online, state.files) == (1, 0)


def test_too_many_files(shelf, monkeypatch):
    monkeypatch.setattr(library, "MAX_FILES", 2)
    assert "only the first 2" in search(box(), "terminate")


def test_nothing_is_saved_without_history(shelf, tmp_path, run):  # noqa: F811
    write_user(tmp_path, "history = false")
    b = box()
    assert "90 days" in search(b, "terminate") and "90 days" in search(b, "terminate")
    assert not library.folder().exists()
    assert run("index")[0] == 2


def test_command(shelf, run):  # noqa: F811
    code, out, err = run("index", "contracts")
    assert code == 0 and "2 documents can be searched" in out and "acme.docx" in err
    assert "bad.docx: is damaged" in run("index")[1]
    assert len(list(library.folder().glob("*.db"))) == 2
    assert "Deleted 1 " in run("index", "contracts", "--delete")[1] and "Deleted 1 " in run("index", "--delete")[1]
    assert run("index", "nowhere")[0] == 2


def test_broken_or_old_index(shelf):
    path = library.path_for(shelf)
    path.parent.mkdir(parents=True)
    path.write_bytes(b"not a database" * 100)
    status, text = box().call("search_documents", '{"query": "x"}')
    assert status == "failed" and "llmc index --delete" in text
    path.unlink()
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE files (old)")
    db.commit()
    db.close()
    assert "90 days" in search(box(), "terminate")


def test_long_paragraphs_lose_nothing():
    words = [f"w{i}" for i in range(2000)]
    found = list(library.passages("# Top\n" + " ".join(words) + "\nend"))
    assert " ".join(t for _, _, t in found).split()[2:] == [*words, "end"]
    assert max(len(t) for _, _, t in found) <= library.PASSAGE + 10 and {place for place, _, _ in found} == {"Top"}


def test_agent_answers_from_its_folder(llm, shelf, tmp_path):  # noqa: F811
    source = os.path.join(os.path.dirname(__file__), "..", "examples", "agents", "documents.md")
    target = tmp_path / ".llmc" / "agents"
    target.mkdir(parents=True)
    shutil.copy(source, target)
    text = (target / "documents.md").read_text("utf-8").replace("\ntools:", f"\nfolder: {shelf / 'contracts'}\ntools:", 1)
    (target / "documents.md").write_text(text, "utf-8")
    (code, _, _), results = llm([("search_documents", {"query": "terminate"})], "ok", args=("ask", "q", "--agent", "documents"))
    assert code == 0 and results[0].startswith("--- acme.docx")
    assert agents.discover()[0]["documents"].tools[0] == "search_documents"
