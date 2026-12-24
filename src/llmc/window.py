"""The GUI as an app: a window of its own, and an icon that opens it.

The icon runs this module with pythonw, which has no console. It starts llmc
with a hidden one, so that the programs llmc starts do not open windows either.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from .errors import LlmcError

PORT = 8765  # the same each time, so the browser remembers the microphone permission
ICON = Path(__file__).parent / "web" / "icon.ico"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# The values come as JSON on stdin, so none of them can become part of the script.
SHORTCUT = """
$ErrorActionPreference = 'Stop'
[Console]::InputEncoding = New-Object Text.UTF8Encoding $false
[Console]::OutputEncoding = New-Object Text.UTF8Encoding $false
$v = [Console]::In.ReadToEnd() | ConvertFrom-Json
if (-not $v.folder) { $v.folder = [Environment]::GetFolderPath('Desktop') }
$file = Join-Path $v.folder 'llmc.lnk'
$s = (New-Object -ComObject WScript.Shell).CreateShortcut($file)
$s.TargetPath = $v.program
$s.Arguments = $v.arguments
$s.WorkingDirectory = $v.work
$s.IconLocation = $v.icon
$s.Description = 'Chat with your LLM server'
$s.Save()
$file
"""


def find_browser() -> str:
    """Edge or Chrome; other browsers have no windows without tabs."""
    for name in ("msedge", "google-chrome", "chromium", "chromium-browser", "microsoft-edge"):
        if found := shutil.which(name):
            return found
    places = [
        Path(os.environ[var]) / rest
        for rest in (r"Microsoft\Edge\Application\msedge.exe", r"Google\Chrome\Application\chrome.exe")
        for var in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA")
        if var in os.environ
    ]
    for app in ("Microsoft Edge", "Google Chrome"):
        places.append(Path(f"/Applications/{app}.app/Contents/MacOS/{app}"))
    for place in places:
        if place.is_file():
            return str(place)
    raise LlmcError("found neither Edge nor Chrome", hint="use llmc gui without --app")


class Window:
    """A browser window with its own profile, so that its process ends with the window."""

    def __init__(self, first: bool):
        self.browser = find_browser()
        # Two windows cannot share a profile: the second would close at once.
        self.temporary = None if first else tempfile.mkdtemp(prefix="llmc-window-")
        self.profile = self.temporary or str(Path.home() / ".llmc" / "window")
        self.proc: subprocess.Popen | None = None

    def open(self, address: str) -> None:
        self.proc = subprocess.Popen(
            [
                self.browser,
                f"--app={address}",
                f"--user-data-dir={self.profile}",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-background-mode",
                "--disable-sync",
                "--window-size=1200,850",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    def wait(self) -> int:
        """Until the window is closed. Not 0 if the browser crashed or could not start."""
        return self.proc.wait()

    def close(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            self.proc.wait()
        if self.temporary:
            shutil.rmtree(self.temporary, ignore_errors=True)


def make_shortcut(options: list[str], folder: str = "") -> str:
    """Put an icon on the desktop that opens the GUI in the current folder."""
    if sys.platform != "win32":
        raise LlmcError("--shortcut works only on Windows", hint="use llmc gui --app")
    python = Path(sys.executable).with_name("pythonw.exe")
    if not python.is_file():
        raise LlmcError(f"{python} does not exist, so the icon could not start llmc")
    values = {
        "folder": folder,
        "program": str(python),
        # -P: a file in the working folder must not replace a part of llmc
        "arguments": subprocess.list2cmdline(["-P", "-m", "llmc.window", *options]),
        "work": os.getcwd(),
        "icon": str(ICON),
    }
    try:
        done = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", SHORTCUT],
            input=json.dumps(values).encode(),
            capture_output=True,
            timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        raise LlmcError(f"cannot make the icon: {e}") from None
    if done.returncode:
        raise LlmcError(f"cannot make the icon: {done.stderr.decode('utf-8', 'replace').strip()[:500]}")
    return done.stdout.decode("utf-8", "replace").strip()


def show(text: str) -> None:
    import ctypes

    ctypes.windll.user32.MessageBoxW(None, text, "llmc", 0x10 | 0x10000)


def main() -> int:
    """What the icon runs."""
    python = Path(sys.executable)
    if python.stem.lower() == "pythonw":
        python = python.with_name("python.exe")
    done = subprocess.run(
        [str(python), "-P", "-m", "llmc", "gui", "--app", *sys.argv[1:]],
        input=b"",
        capture_output=True,
        creationflags=NO_WINDOW,
    )
    if done.returncode:
        said = done.stderr.decode("utf-8", "replace").strip()
        show(f"llmc could not start, or stopped.\n\n{said[-800:]}")
    return done.returncode


if __name__ == "__main__":
    sys.exit(main())
