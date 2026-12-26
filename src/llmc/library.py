"""A ranked search over the documents in a folder.

The text is cut into passages and kept in a SQLite full-text index, one for each folder,
next to the configuration file. It holds the text of the documents and is not encrypted.
Without a path, the index is only in memory. No text leaves this computer to build it.
"""

from __future__ import annotations

import fnmatch
import hashlib
import re
import sqlite3
import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path, PurePath

from . import config, documents
from .errors import LlmcError
from .text import clean

VERSION = 1  # of the tables; an index with another one is built again
PASSAGE = 1200  # characters
MAX_FILES = 20_000
MAX_TEXT_FILE = 2_000_000
TEXT = {".txt", ".md", ".markdown", ".rst", ".adoc", ".csv", ".tsv"}
ONLINE_ONLY = 0x400000 | 0x1000  # reading such a OneDrive file would download it
HEADING = re.compile(r"#{1,6} \S")
PER_FILE = 3  # passages of one file in a result, so that one long file does not fill it


@dataclass
class State:
    """What an update found."""

    files: int = 0  # that can be searched
    passages: int = 0
    waiting: int = 0  # not read yet, because the time was up
    online: int = 0  # only in the cloud
    too_many: bool = False
    problems: list[tuple[str, str]] = field(default_factory=list)  # (file, why it cannot be read)


@dataclass
class Hit:
    name: str
    place: str
    line: int
    text: str


def suits(name: str) -> bool:
    return PurePath(name).suffix.lower() in TEXT or documents.is_document(name)


def folder() -> Path:
    return config.user_path().parent / "index"


def path_for(root: Path) -> Path:
    return folder() / f"{hashlib.sha256(str(root).casefold().encode()).hexdigest()[:16]}.db"


def delete(root: Path | None = None) -> int:
    """Delete the index of a folder, or all of them. Returns how many there were."""
    found = [path_for(root)] if root else list(folder().glob("*.db"))
    count = 0
    for path in found:
        try:
            path.unlink()
            count += 1
        except FileNotFoundError:
            pass
        except OSError as e:
            raise LlmcError(f"cannot delete {path}: {e.strerror or e}", "Close other llmc windows first.") from None
    return count


def passages(text: str) -> Iterator[tuple[str, int, str]]:
    """(place, first line, text). The place is the heading, page or sheet a passage is in."""
    place = here = first_row = ""
    start, lines, size = 1, [], 0
    for number, line in enumerate(text.splitlines(), 1):
        heading = HEADING.match(line)
        if lines and (heading or size + len(line) > PASSAGE):
            yield here, start, "\n".join(lines)
            lines, size = [], 0
        if heading:
            place, first_row = line.lstrip("# ").strip()[:120], ""
        elif place.startswith("Sheet: ") and not first_row and not line.startswith("Row | "):
            first_row = line  # normally the names of the columns, which later rows need
        if not line.strip():
            continue
        if not lines:
            start = number
            here = f"{place}; first row: {first_row[:300]}" if first_row and first_row != line else place
        while len(line) > PASSAGE:  # a very long paragraph
            cut = line.rfind(" ", PASSAGE // 2, PASSAGE)
            cut = cut if cut > 0 else PASSAGE
            yield here, number, "\n".join([*lines, line[:cut]])
            lines, size, start, line = [], 0, number, line[cut:].strip()
        lines.append(line)
        size += len(line) + 1
    if lines:
        yield here, start, "\n".join(lines)


def _query(text: str) -> str:
    """Any of the words, also as the start of a word. Each is quoted, so it cannot be an operator."""
    words = dict.fromkeys(w.strip(".,;:!?()[]{}'\"").replace('"', " ") for w in clean(text).split())
    words = [w for w in words if any(c.isalnum() for c in w)][:40]
    return " OR ".join(f'"{w}"*' if len(w) > 3 else f'"{w}"' for w in words)


class Library:
    def __init__(self, path: Path | None):
        self.db: sqlite3.Connection | None = None
        try:
            if path:
                path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            # The GUI answers each request in a thread of its own, but only one at a time.
            self.db = sqlite3.connect(path or ":memory:", timeout=30, check_same_thread=False)
            if self.db.execute("PRAGMA user_version").fetchone()[0] != VERSION:
                self._create()
        except (sqlite3.Error, OSError) as e:
            self.close()
            raise self._broken(e) from None

    def _broken(self, e: Exception) -> LlmcError:
        if "fts5" in str(e):
            return LlmcError("this Python has no full-text search (SQLite FTS5)")
        return LlmcError(f"the search index cannot be used: {e}. The user can delete it with: llmc index --delete")

    def _create(self) -> None:
        with self.db:
            self.db.execute("DROP TABLE IF EXISTS passages")
            self.db.execute("DROP TABLE IF EXISTS files")
            self.db.execute(
                "CREATE TABLE files (name TEXT PRIMARY KEY, stamp TEXT, problem TEXT, first INTEGER, last INTEGER)"
            )
            self.db.execute(
                "CREATE VIRTUAL TABLE passages USING fts5(text, place, name, line UNINDEXED, "
                "tokenize = 'porter unicode61 remove_diacritics 2')"
            )
            self.db.execute(f"PRAGMA user_version = {VERSION}")

    def close(self) -> None:
        if self.db:
            self.db.close()

    def update(
        self,
        found: Iterable[tuple[str, Path]],
        seconds: float,
        stopped: Callable[[], bool] = lambda: False,
        progress: Callable[[str], None] = lambda name: None,
    ) -> State:
        """Read what is new or changed among the files, and forget what is gone."""
        state, end = State(), time.monotonic() + seconds
        try:
            known = {name: (stamp, problem) for name, stamp, problem in self.db.execute("SELECT name, stamp, problem FROM files")}
            changed, seen = [], set()
            for name, path in found:
                if len(seen) == MAX_FILES:
                    state.too_many = True
                    break
                try:
                    stat = path.stat()
                except OSError:
                    continue
                stamp = f"{stat.st_mtime_ns} {stat.st_size}"
                old = known.get(name)
                # A missing package may have been installed since.
                if old and old[0] == stamp and "pip install" not in (old[1] or ""):
                    seen.add(name)
                elif getattr(stat, "st_file_attributes", 0) & ONLINE_ONLY:
                    state.online += 1
                else:
                    seen.add(name)
                    changed.append((name, path, stamp, stat.st_size))
            for name in known.keys() - seen:
                with self.db:
                    self._forget(name)
            for at, (name, path, stamp, size) in enumerate(changed):
                if stopped():
                    raise LlmcError("stopped by the user")
                if time.monotonic() > end:
                    state.waiting = len(changed) - at
                    break
                progress(name)
                self._read(name, path, stamp, size)
            state.files = self.db.execute("SELECT count(*) FROM files WHERE problem IS NULL").fetchone()[0]
            state.passages = self.db.execute("SELECT count(*) FROM passages").fetchone()[0]
            state.problems = self.db.execute("SELECT name, problem FROM files WHERE problem IS NOT NULL ORDER BY name").fetchall()
        except sqlite3.Error as e:
            raise self._broken(e) from None
        return state

    def _forget(self, name: str) -> None:
        row = self.db.execute("SELECT first, last FROM files WHERE name = ?", (name,)).fetchone()
        if row and row[0]:
            self.db.execute("DELETE FROM passages WHERE rowid BETWEEN ? AND ?", row)
        self.db.execute("DELETE FROM files WHERE name = ?", (name,))

    def _read(self, name: str, path: Path, stamp: str, size: int) -> None:
        problem, cut = None, []
        try:
            document = documents.is_document(name)
            if size > (documents.MAX_BYTES if document else MAX_TEXT_FILE):
                raise LlmcError("is too large")
            cut = list(passages(documents.read(path.read_bytes(), PurePath(name).name))) if size else []
        except (LlmcError, OSError) as e:
            problem = str(e).removeprefix(PurePath(name).name).strip()
        with self.db:  # all or nothing, so a stop cannot leave half a file
            self._forget(name)
            last = self.db.execute("SELECT coalesce(max(last), 0) FROM files").fetchone()[0]
            self.db.executemany(
                "INSERT INTO passages (rowid, text, place, name, line) VALUES (?, ?, ?, ?, ?)",
                [(last + i, text, place, name, line) for i, (place, line, text) in enumerate(cut, 1)],
            )
            rows = (last + 1, last + len(cut)) if cut else (None, None)
            self.db.execute("INSERT INTO files VALUES (?, ?, ?, ?, ?)", (name, stamp, problem, *rows))

    def search(self, text: str, pattern: str = "*", count: int = 8) -> list[Hit]:
        """The best passages. Words that are rare in the folder count more."""
        query = _query(text)
        if not query:
            raise LlmcError("the search needs at least one word")
        hits: list[Hit] = []
        each: dict[str, int] = {}
        try:
            rows = self.db.execute(
                "SELECT name, place, line, text FROM passages WHERE passages MATCH ? "
                "ORDER BY bm25(passages, 1.0, 1.5, 2.0) LIMIT 2000",
                (query,),
            )
            for row in rows:
                hit = Hit(*row)
                if not fnmatch.fnmatch(PurePath(hit.name).name, pattern) and not fnmatch.fnmatch(hit.name, pattern):
                    continue
                each[hit.name] = each.get(hit.name, 0) + 1
                if each[hit.name] <= PER_FILE or not re.search(r"[*?\[]", pattern):  # one file was asked for
                    hits.append(hit)
                if len(hits) == count:
                    break
        except sqlite3.Error as e:
            raise self._broken(e) from None
        return hits
