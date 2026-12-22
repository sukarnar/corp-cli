"""Helpers for the programs llmc starts."""

from __future__ import annotations

import os
import signal
import subprocess
import sys


def environment(hidden: set[str]) -> dict[str, str]:
    """The environment without llmc's own secrets."""
    hidden = hidden | {"LLMC_API_KEY", "LLMC_KEY_PASSWORD"}
    return {k: v for k, v in os.environ.items() if k.upper() not in hidden}


def kill_tree(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
        else:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        proc.kill()
    proc.wait()
