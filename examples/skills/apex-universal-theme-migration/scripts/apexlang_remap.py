#!/usr/bin/env python3
"""Swap template references in APEXlang page files (APEX 26.1+). Previews unless --write is given.

  apexlang_remap.py APP_DIR --map remap.json [--write]

remap.json maps property -> {old reference: new reference}. Copy references exactly from the .apx files:
  {"template": {"@old-region": "@/standard"}, "buttonTemplate": {"@old-button": "@/text"}}
Only whole "property: @reference" lines under pages/ change. Fenced code (SQL, JavaScript) is skipped.
Template options are not touched: review them, since old options don't exist on the new template.
"""
import argparse, json, pathlib, re, sys

LINE = re.compile(r"^(\s*)(\w+)(:\s*)(@\S+)([ \t]*\r?\n?)$")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("app"); ap.add_argument("--map", required=True); ap.add_argument("--write", action="store_true")
    o = ap.parse_args()
    remap = json.loads(pathlib.Path(o.map).read_text(encoding="utf-8"))
    pages = pathlib.Path(o.app) / "pages"
    if not pages.is_dir():
        sys.exit(f"ERROR: {pages} not found. Point at the APEXlang application directory.")
    total, used = 0, set()
    for f in sorted(pages.rglob("*.apx")):
        lines, fenced, n = f.read_bytes().decode("utf-8").splitlines(keepends=True), False, 0
        for i, line in enumerate(lines):
            if line.count("```") % 2:
                fenced = not fenced
                continue
            m = None if fenced else LINE.match(line)
            new = remap.get(m.group(2), {}).get(m.group(4)) if m else None
            if new:
                used.add((m.group(2), m.group(4)))
                print(f"{f.name}:{i + 1}: {m.group(2)}: {m.group(4)} -> {new}")
                lines[i] = m.group(1) + m.group(2) + m.group(3) + new + m.group(5)
                n += 1
        if n and o.write:
            f.write_bytes("".join(lines).encode("utf-8"))
        total += n
    for prop, d in remap.items():
        for old in d:
            if (prop, old) not in used:
                print(f"WARNING: no match for {prop}: {old}")
    print(f"{total} reference(s) {'changed' if o.write else 'would change (preview only)'}")


if __name__ == "__main__":
    main()
