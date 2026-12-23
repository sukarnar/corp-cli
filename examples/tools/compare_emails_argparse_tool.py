"""Lets llmc run a script whose main() reads --source and --target with argparse."""

import json
import sys
from pathlib import Path

from compare_emails import main as compare_main  # your file, without .py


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
    sys.argv = ["compare_emails.py", "--source", paths[0], "--target", paths[1]]
    try:
        compare_main()  # what it prints goes back to the AI
    except (OSError, ValueError) as e:
        sys.exit(f"cannot compare: {e}")


main()
