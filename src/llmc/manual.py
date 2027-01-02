"""The documentation for the GUI: the README and the example files it links to.

Nothing comes from the internet. An installed llmc has the README in its package
metadata, and a copy of the source code has the file itself.
"""

from __future__ import annotations

import posixpath
import re
from importlib import metadata
from pathlib import Path

from . import installer
from .errors import LlmcError

HEADING = re.compile(r"(#{1,6}) +(.+)")
FENCE = re.compile(r" *(`{3,}|~{3,})")


def readme() -> str:
    root = Path(__file__).resolve().parent.parent.parent
    if (root / "pyproject.toml").is_file() and (root / "README.md").is_file():
        return (root / "README.md").read_text("utf-8")
    try:
        text = metadata.metadata("llmc").get_payload()
    except metadata.PackageNotFoundError:
        text = ""
    if not text:
        raise LlmcError("the documentation is missing from this installation", "Install llmc again from its folder.")
    return text


def slug(title: str) -> str:
    """The name that links to a heading use, as on GitHub."""
    return re.sub(r"[^\w\- ]", "", title.lower()).strip().replace(" ", "-")


def sections(text: str) -> list[dict]:
    """One entry for each heading, with the text up to the next one."""
    found = [{"level": 1, "title": "", "slug": "", "lines": []}]
    fence = ""
    for line in text.splitlines():
        if mark := FENCE.match(line):
            if not fence:
                fence = mark[1]
            elif line.strip().startswith(fence):
                fence = ""
        if not fence and (heading := HEADING.fullmatch(line)):
            title = heading[2].replace("`", "")
            found.append({"level": len(heading[1]), "title": title, "slug": slug(title), "lines": []})
        else:
            found[-1]["lines"].append(line)
    for section in found:
        section["text"] = "\n".join(section.pop("lines")).strip("\n")
    return [s for s in found if s["title"] or s["text"]]


def _example(name: str) -> str:
    """An example file, or the list of a folder, as Markdown. Only what belongs to the examples."""
    root = installer.source().resolve()
    path = (root.parent / "examples" / name.removeprefix("examples").lstrip("/")).resolve()
    if not path.is_relative_to(root) or not path.exists():
        raise LlmcError(f"{name} is not in the documentation")
    if path.is_dir():
        entries = sorted(p for p in path.iterdir() if p.is_dir() or p.suffix in (".md", ".py", ".sql", ".json"))
        return "\n".join(f"- [{p.name}]({p.name})" for p in entries if not p.name.startswith("__"))
    text = path.read_text("utf-8")
    if path.suffix != ".md":
        return f"~~~~~~\n{text}\n~~~~~~"
    return re.sub(r"\A---\n(.*?)\n---\n", r"~~~~~~\n\1\n~~~~~~\n", text, count=1, flags=re.S)


def page(body: dict) -> dict:
    """The README, or the file that a link on another page leads to."""
    name, origin = str(body.get("page") or ""), str(body.get("from") or "")
    if not name:
        return {"page": "", "sections": sections(readme())}
    # Links are relative to the folder of their page. A page without an ending is a folder itself.
    folder = posixpath.dirname(origin) if posixpath.splitext(origin)[1] else origin
    name = posixpath.normpath(posixpath.join(folder, name))
    if name.split("/")[0] != "examples":
        raise LlmcError(f"{name} is not in the documentation")
    return {"page": name, "sections": sections(_example(name))}
