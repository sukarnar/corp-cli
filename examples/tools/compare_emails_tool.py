"""Lets llmc run compare() as a tool: JSON arguments on standard input, the result as text."""

import json
import sys
from pathlib import Path

from compare_emails import compare  # your file and your function


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    args = json.loads(sys.stdin.buffer.read())
    folder = Path.cwd().resolve()  # llmc starts the tool in the agent's folder
    paths = []
    for name in ("source", "target"):
        # The AI chooses these names, so keep them inside the folder.
        path = (folder / args[name]).resolve()
        if not path.is_relative_to(folder) or path.suffix.lower() != ".csv":
            sys.exit(f"{name} must be a CSV file inside {folder}")
        if not path.is_file():
            sys.exit(f"{name} not found: {args[name]}")
        paths.append(str(path))
    try:
        results = compare(*paths)
    except (OSError, ValueError) as e:
        sys.exit(f"cannot compare: {e}")
    for email, answer in results.items():
        print(f"{email}: {answer}")
    print(f"Checked {len(results)}, found {list(results.values()).count('YES')}")


main()
