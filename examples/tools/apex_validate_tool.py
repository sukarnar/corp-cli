"""Lets llmc check an APEXlang application with SQLcl. Needs no database and changes nothing.

The arguments of this script are the SQLcl program, such as C:\\sqlcl\\bin\\sql.exe
"""

import json
import subprocess
import sys
import tempfile
from pathlib import Path


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    args = json.loads(sys.stdin.buffer.read())
    root = Path.cwd().resolve()  # llmc starts the tool in the agent's folder
    # The AI chooses the folder, so keep it inside the agent's folder.
    app = (root / args["folder"]).resolve()
    if not app.is_relative_to(root):
        sys.exit(f"the folder must be inside {root}")
    if not (app / "application.apx").is_file():
        sys.exit(f"{args['folder']} is not an APEXlang application: it has no application.apx")
    # The path becomes part of a SQLcl command, where these characters have a meaning.
    path = app.as_posix()
    if any(c in '"&' or not c.isprintable() for c in path):
        sys.exit(f"SQLcl cannot use this path: {app}")

    commands = f'apex validate -input "{path}"\nexit\n'
    # SQLcl runs a login.sql it finds in its folder. Start it in an empty one, because
    # the AI may be able to write to the application's folder.
    with tempfile.TemporaryDirectory() as empty:
        try:
            done = subprocess.run(
                [*sys.argv[1:], "/nolog"],
                input=commands.encode(),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                cwd=empty,
            )
        except OSError as e:
            sys.exit(f"cannot start SQLcl: {e}")
    output = done.stdout.decode("utf-8", "replace").strip()
    # SQLcl can report errors and still end with code 0.
    if done.returncode == 0 and "Validation successful" in output:
        print("Validation successful")
    else:
        print(f"NOT VALID. SQLcl said:\n{output or '(nothing)'}")


main()
