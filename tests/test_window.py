"""The GUI in a window of its own, and the icon that opens it."""

import json
import subprocess
import sys

import pytest
from test_gui import start  # noqa: F401
from test_llmc import isolated, run, write_user  # noqa: F401
from test_tools import llm, work  # noqa: F401

from llmc import gui, store, window
from llmc.errors import LlmcError

windows = pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")

# Stands in for the browser: asks for the page and its state, then "closes the window".
BROWSER = """
import json, sys, urllib.request
address, profile = sys.argv[1].removeprefix("--app="), sys.argv[2]
base, token = address.split("#")
urllib.request.urlopen(base + "icon.ico").read()
r = urllib.request.Request(base + "api/state", headers={"X-Llmc-Token": token})
open("state.txt", "wb").write(urllib.request.urlopen(r).read())
open("opened.txt", "a").write(base + " " + profile + "\\n")
"""


@pytest.fixture
def browser(tmp_path, monkeypatch):
    script = tmp_path / "browser.py"
    script.write_text(BROWSER)
    real = subprocess.Popen

    def popen(command, **kwargs):
        if command[0] == "BROWSER":
            command = [sys.executable, str(script), *command[1:]]
        return real(command, **kwargs)

    monkeypatch.setattr(window, "find_browser", lambda: "BROWSER")
    monkeypatch.setattr(window.subprocess, "Popen", popen)
    with gui.ThreadingHTTPServer(("127.0.0.1", 0), None) as s:
        port = s.server_port
    monkeypatch.setattr(window, "PORT", port)
    write_user(tmp_path, 'base_url = "http://127.0.0.1:9/v1"\nmodel = "m"')
    return port


def test_closing_the_window_quits(browser, run, work, tmp_path):  # noqa: F811
    assert run("gui", "--app")[0] == 0
    opened = (work / "opened.txt").read_text()
    assert f":{browser}/" in opened and str(tmp_path / ".llmc" / "window") in opened


def test_second_window(browser, run, work, tmp_path):  # noqa: F811
    class Other(gui.ThreadingHTTPServer):
        allow_reuse_address = False

    with Other(("127.0.0.1", browser), None):
        assert run("gui", "--app")[0] == 0
    base, profile = (work / "opened.txt").read_text().strip().split(" ", 1)
    assert f":{browser}/" not in base and "llmc-window-" in profile
    assert not window.Path(profile.removeprefix("--user-data-dir=")).exists()


def test_crash_is_reported(browser, run, work, tmp_path):  # noqa: F811
    (tmp_path / "browser.py").write_text("raise SystemExit(3)")
    code, _, err = run("gui", "--app")
    assert code and "ended unexpectedly (code 3)" in err


def test_no_browser(run, tmp_path, monkeypatch):  # noqa: F811
    write_user(tmp_path, 'base_url = "http://127.0.0.1:9/v1"\nmodel = "m"')

    def none():
        raise LlmcError("found neither Edge nor Chrome", hint="use llmc gui without --app")

    monkeypatch.setattr(window, "find_browser", none)
    code, _, err = run("gui", "--app")
    assert code and "without --app" in err


def test_icon_is_served(start):  # noqa: F811
    r = start().raw("GET", "/icon.ico", headers={})
    assert r.status == 200 and r.read()[:4] == b"\0\0\1\0"
    assert "img-src 'self' data:" in r.getheader("Content-Security-Policy")


@windows
def test_shortcut(tmp_path, work):  # noqa: F811
    folder = tmp_path / "Désktop & more"
    folder.mkdir()
    file = window.make_shortcut(["--agent", "it's $x; a b"], str(folder))
    assert file == str(folder / "llmc.lnk")
    ask = (
        "[Console]::OutputEncoding = New-Object Text.UTF8Encoding $false; "
        "$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:LNK); "
        "@($s.TargetPath, $s.Arguments, $s.WorkingDirectory, $s.IconLocation) | ConvertTo-Json"
    )
    env = window.os.environ | {"LNK": file}
    done = subprocess.run(["powershell", "-NoProfile", "-Command", ask], capture_output=True, env=env)
    target, arguments, folder, icon = json.loads(done.stdout.decode())
    assert target.lower().endswith("pythonw.exe") and folder == str(work)
    assert arguments == '-P -m llmc.window --agent "it\'s $x; a b"' and icon.startswith(str(window.ICON))


def test_shortcut_keeps_the_options(run, tmp_path, monkeypatch):  # noqa: F811
    write_user(tmp_path, 'base_url = "http://127.0.0.1:9/v1"\nmodel = "m"')
    made = []
    monkeypatch.setattr(window, "make_shortcut", lambda options: made.append(options) or "x.lnk")
    assert run("gui", "--tools", "--shortcut", "-m", "big")[0] == 0
    assert run("gui", "--short")[0] == 0
    assert made == [["--tools", "-m", "big"], []]


def test_icon_shows_errors(monkeypatch):
    shown = []
    done = subprocess.CompletedProcess([], 3, b"", b"error: no server is set")
    monkeypatch.setattr(window.subprocess, "run", lambda *a, **k: done)
    monkeypatch.setattr(window, "show", shown.append)
    assert window.main() == 3 and "no server is set" in shown[0]


def test_saved_by_a_script_and_opened_in_the_gui(browser, llm, run, work, tmp_path):  # noqa: F811
    (code, out, err), _ = llm("the answer", args=("ask", "go", "--save-as", "My  report"))
    assert code == 0 and "the answer" in out
    chat = err.split("Saved as chat ")[1].split()[0]
    assert store.load(chat).info.title == "My report"
    assert run("gui", "--app", "--resume", chat)[0] == 0
    assert "the answer" in (work / "state.txt").read_text()
    assert run("gui", "--app", "--resume", "00000000")[0] != 0
    (_, _, err), _ = llm("x", args=("ask", "go", "--save-as", "No", "--no-history"))
    assert "Saved" not in err and len(store.recent()) == 1
