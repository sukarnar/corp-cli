"""An MCP server that lets llmc use the Edge on this computer. Needs pyagentbrowser, not Node.js.

    python browser_server.py --allow example.com *.example.org

Only the sites after --allow can be reached, also by what a page loads itself.
Screenshots are saved as pictures, by default in ~/.llmc/screenshots.
--read-only and --never-use limit what can be clicked and typed; the model cannot change that.
Every session starts without your sign-ins, and is forgotten at the end.
"""

import argparse
import base64
import json
import os
import re
import shutil
import sys
import tempfile
import time
import warnings
from pathlib import Path
from urllib.parse import urlsplit

# These variables could send the browsing to a hosted browser, or to your own one.
for _name in [n for n in os.environ if n.upper().startswith("AGENT_BROWSER_")]:
    del os.environ[_name]
os.environ["AGENT_BROWSER_NO_VERSION_CHECK"] = "1"  # it would ask a Google server

# With a limit on sites, a new tab ends the session in pyagentbrowser 0.45.1.
ONE_TAB = """(() => {
  const isFrame = name => [window, parent, top].some(w => {
    try { const f = w.frames[name]; return !!f && f.window === f; } catch { return false; }
  });
  const opens = t => typeof t === "string" && t && !/^_(self|parent|top)$/i.test(t) && !isFrame(t);
  const here = e => {
    for (const n of e.composedPath()) {
      if (opens(n.target)) n.target = "_self";
      if (opens(n.formTarget)) n.formTarget = "_self";
    }
  };
  addEventListener("click", here, true);
  addEventListener("submit", here, true);
  window.open = url => { if (url) location.href = url; return null; };
})()"""

TEMP = tempfile.gettempdir()
PICTURES = Path.home() / ".llmc" / "screenshots"
MAX_PICTURE = 4_000_000  # bytes; larger ones are saved, but not sent to the chat
PART = 15_000  # characters of a page in one answer; llmc cuts off after 20,000
TEXT = {"type": "string"}
TARGET = {"type": "string", "description": "The ref of the element on the latest page, such as e11"}
ELEMENT = {
    "type": "string",
    "description": "The name of that element, exactly as the page shows it in quotes. "
    "The user reads this before approving.",
}
TOOLS = {
    "browser_navigate": ("Open a web address and return the page.", {"url": TEXT}, ["url"]),
    "browser_navigate_back": ("Go back one page and return it.", {}, []),
    "browser_snapshot": (
        "Return the open page as text, with a ref for each element. Long pages come in parts.",
        {
            "part": {"type": "integer", "description": "Which part of a long page; default: 1"},
            "find": {"type": "string", "description": "Return only the lines around this text, from the whole page"},
        },
        [],
    ),
    "browser_click": (
        "Click an element and return the page.",
        {"target": TARGET, "element": ELEMENT},
        ["target", "element"],
    ),
    "browser_type": (
        "Replace the text of a field, or choose an option of a list, and return the page. "
        "Fields for passwords and card details are refused.",
        {
            "target": TARGET,
            "element": ELEMENT,
            "text": TEXT,
            "submit": {"type": "boolean", "description": "Press Enter afterwards"},
        },
        ["target", "element", "text"],
    ),
    "browser_wait_for": (
        "Wait until a text appears or some seconds pass, and return the page.",
        {"text": TEXT, "time": {"type": "number", "description": "Seconds, at most 30"}},
        [],
    ),
    "browser_screenshot": (
        "Save a picture of the open page for the user, and return the name of its file. "
        "You cannot see the picture; use browser_snapshot to read the page.",
        {
            "name": {"type": "string", "description": "A short name for the file, such as login-page"},
            "full_page": {"type": "boolean", "description": "The whole page, not only the part in the window"},
        },
        [],
    ),
    "browser_close": ("Close the browser.", {}, []),
}

# With --read-only, only these can be used, besides links to an address and what opens a menu.
LOOK_ROLES = {"tab", "columnheader", "searchbox", "textbox"}
LOOK_NAMES = {
    "search", "filter", "sort", "refresh", "reload", "next", "previous", "next page", "previous page",
    "first page", "last page", "show more", "load more", "more", "expand", "expand all", "collapse", "collapse all",
}  # fmt: skip
SEARCH_WORDS = ("search", "filter", "find")
# A click inside one of these is a click on it.
CLICKABLE = r"\s*- (button|link|menuitem\w*|option|checkbox|radio|switch|tab|treeitem)\b"

STEPS = {"browser_navigate", "browser_navigate_back", "browser_click", "browser_type", "browser_wait_for"}


class Problem(Exception):
    """Something the model should be told."""


def find_edge() -> str | None:
    for base in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        path = Path(os.environ.get(base) or "-", "Microsoft", "Edge", "Application", "msedge.exe")
        if path.is_file():
            return str(path)
    return shutil.which("msedge") or shutil.which("microsoft-edge")


def site(text: str) -> str:
    """Check one value of --allow."""
    name = text.lower()
    host = name.removeprefix("*.")
    if not host or not all(c.isascii() and (c.isalnum() or c in ".-") for c in host):
        raise argparse.ArgumentTypeError(
            f"{text!r}: give only the name of a site, such as {suggestion(name)}"
        )
    return name


def suggestion(text: str) -> str:
    """The site in an address that was given instead of it."""
    try:
        host = urlsplit(text if "://" in text else "//" + text).hostname or ""
    except ValueError:
        host = ""
    return host if re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", host) else "example.com or *.example.com"


def words(text: str) -> str:
    """Check one value of --never-use or --may-use."""
    if not any(c.isalnum() for c in text):
        raise argparse.ArgumentTypeError("give the name of a button, link or field")
    return " ".join(text.split())


def is_allowed(url: str, sites: list[str]) -> bool:
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
    except ValueError:
        return False
    if parts.scheme not in ("http", "https"):
        return False
    return any(
        host == s or (s.startswith("*.") and (host == s[2:] or host.endswith(s[1:]))) for s in sites
    )


def split(text: str) -> list[str]:
    """A long page in parts, cut between lines."""
    parts = [""]
    for line in text.splitlines(keepends=True):
        line = line if len(line) <= PART else line[: PART - 20] + " [cut off]\n"
        if len(parts[-1]) + len(line) > PART:
            parts.append("")
        parts[-1] += line
    return parts


def around(text: str, find: str) -> str:
    """The lines that contain a text, each with some lines before and after it."""
    lines = text.splitlines()
    hits = [i for i, line in enumerate(lines) if find.casefold() in line.casefold()]
    keep = sorted({n for i in hits for n in range(max(i - 3, 0), min(i + 6, len(lines)))})
    out = []
    for n in keep:
        if out and n - 1 not in keep:
            out.append("...")
        out.append(lines[n])
    return "\n".join(out) or f"(nothing on this page contains {find!r})"


def same(a: str, b: str) -> bool:
    return " ".join(a.split()).casefold() == " ".join(b.split()).casefold()


def mentions(text: str, name: str) -> bool:
    """Whether a text contains a name as whole words."""
    text, name = (" ".join(t.split()).casefold() for t in (text, name))
    return re.search(rf"(?<![^\W_]){re.escape(name)}(?![^\W_])", text) is not None


def surroundings(tree: str, ref: str) -> tuple[list[str], list[str]] | None:
    """The lines of a snapshot that a click on an element can hit: it and what is in it,
    and the buttons and the like that it is in."""
    lines = tree.splitlines()
    depth = [len(line) - len(line.lstrip()) for line in lines]
    for n, line in enumerate(lines):
        # A page chooses the names in quotes, so do not look for the ref there.
        if re.search(rf"[\[ ]ref={ref}[],]", re.sub(r'"(\\.|[^"\\])*"', "", line)):
            break
    else:
        return None
    end = next((i for i in range(n + 1, len(lines)) if depth[i] <= depth[n]), len(lines))
    outside, limit = [], depth[n]
    for i in range(n - 1, -1, -1):
        if depth[i] < limit:
            limit = depth[i]
            if re.match(CLICKABLE, lines[i]):
                outside.append(lines[i])
    return lines[n:end], outside


class Web:
    def __init__(
        self,
        sites: list[str],
        program: str | None,
        headless: bool,
        read_only: bool = False,
        may_use: tuple[str, ...] = (),
        never_use: tuple[str, ...] = (),
        pictures: Path = PICTURES,
        every_step: bool = False,
    ):
        self.pictures = pictures
        self.every_step = every_step
        self.picture = b""  # for the chat, from the latest call
        self.sites = sites
        self.read_only = read_only
        self.may_use = may_use
        self.never_use = never_use
        self.program = program
        self.headless = headless
        self.browser = None
        self.seen = None  # the snapshot the model got last
        self.folder = None

    # --- the browser ---

    def open(self) -> None:
        if self.browser:
            return
        from agentbrowser import Browser, LaunchOptions, SessionOptions

        # Without a program, pyagentbrowser would download a browser.
        if not self.program or not Path(self.program).is_file():
            raise Problem("Edge was not found. The user can add --browser with the path of Edge or Chrome")
        self.folder = tempfile.mkdtemp(prefix="llmc-web-", dir=TEMP)
        # Everything the browser writes goes into this folder, which close() deletes.
        for name in ("AGENT_BROWSER_SOCKET_DIR", "TMP", "TEMP", "TMPDIR"):
            os.environ[name] = self.folder
        self.browser = Browser.launch(
            LaunchOptions(
                engine="chrome",
                executable_path=self.program,
                headless=self.headless,
                download_path=self.folder,  # deleted at the end
            ),
            session=SessionOptions(allowed_domains=self.sites, timeout=30),
        )
        self.browser.scripts.add_init(ONE_TAB)

    def close(self) -> None:
        browser, self.browser, self.seen = self.browser, None, None
        folder, self.folder = self.folder, None
        try:
            if browser:
                browser.close()
        except Exception as e:
            print(f"closing the browser: {e}", file=sys.stderr)
        for _ in range(10):  # Edge may need a moment to let go of its files
            if not folder or not os.path.exists(folder):
                break
            shutil.rmtree(folder, ignore_errors=True)
            time.sleep(0.1)

    def question(self) -> str:
        """Say no to a question of the page, which blocks everything else."""
        state = self.browser.dialogs.status()
        if not state.get("hasDialog"):
            return ""
        self.browser.dialogs.dismiss()
        asked = json.dumps(str(state.get("message", "")), ensure_ascii=False)
        return f"The page asked {asked}. It was answered with Cancel; only the user may confirm.\n"

    def page(self, note: str = "", part: int = 1, find: str = "") -> str:
        """The page as the model sees it."""
        from agentbrowser import SnapshotSpec

        if not self.browser:
            raise Problem("no page is open; use browser_navigate first")
        time.sleep(0.3)  # let a click take effect
        note += self.question()
        page = self.browser.page
        try:
            page.wait_for_load_state("load")
        except Exception as e:
            note += self.question() or f"The page is still loading: {e}\n"
        url = page.url()
        if not is_allowed(url, self.sites):
            self.seen = None
            raise Problem(f"{note}{url} is not on an allowed site. {self.sites_text()}")
        if blocked := self.blocked():
            note += f"Not loaded, because these sites are not allowed: {', '.join(blocked)}\n"
        self.seen = page.observe(SnapshotSpec(interactive=False))
        text = around(self.seen.text, find) if find else self.seen.text
        parts = split(text or "(empty page)")
        if not 1 <= part <= len(parts):
            raise Problem(f"the page has {len(parts)} parts")
        if len(parts) > 1:
            note += f"This is part {part} of {len(parts)}. browser_snapshot gives the others, or use its find.\n"
        return f"{note}Address: {url}\nTitle: {page.title()}\n\n{parts[part - 1]}"

    def blocked(self) -> list[str]:
        """Other sites the page wanted something from, so the user can decide about them."""
        script = "performance.getEntriesByType('resource').map(e => e.name)"
        hosts = set()
        for url in self.browser.page.evaluate(script) or []:
            if str(url).startswith(("http://", "https://")) and not is_allowed(str(url), self.sites):
                hosts.add(str(url).split("/")[2][:100])
        return sorted(hosts)[:10]

    def sites_text(self) -> str:
        return f"Allowed: {', '.join(self.sites)}. Only the user can change this"

    def element(self, args: dict):
        """The element to use, if it still is what the user approved."""
        if not self.seen:
            raise Problem("look at the page with browser_snapshot first")
        before = self.seen
        target = str(args.get("target", "")).removeprefix("@")
        if target not in before.refs:
            raise Problem(f"the page has no {target!r}; use a ref such as e11 from the latest page")
        note = self.question()
        now = before.refresh()
        old, new = before.refs[target], now.refs.get(target)
        if note or not new or (old.role, old.name) != (new.role, new.name):
            raise Problem(f"{note}the page has changed. This is the page now:\n{self.page()}")
        name = new.name or new.inner_text().strip()[:200] or new.role
        if not same(str(args.get("element", "")), name):
            raise Problem(f"{target} is the {new.role} {json.dumps(name, ensure_ascii=False)}; give that as element")
        self.check(new, name, now.text, target, args.get("text"), args.get("submit") is True)
        return new

    # --- what the user ruled out ---

    def limits(self) -> str:
        """For the model, so that it does not try."""
        text = ""
        if self.read_only:
            text += " Read-only: only links, tabs, menus and search fields can be used."
        if self.never_use:
            text += f" Never allowed: {', '.join(self.never_use)}."
        return text

    def check(self, element, name: str, tree: str, ref: str, text, enter: bool) -> None:
        """Refuse what --never-use and --read-only rule out. text is None for a click."""
        if not self.read_only and not self.never_use:
            return
        shown = f"{element.role} {json.dumps(name, ensure_ascii=False)}"

        def refuse(why: str):
            raise Problem(
                f"refused: {why}. The user set this limit and only they can change it. Do not look for "
                "another way; tell them that they can do this step themselves in the browser window"
            )

        if self.never_use:
            found = surroundings(tree, ref)
            if not found:
                refuse(f"cannot tell what the {shown} belongs to")
            inside, outside = found
            if text is not None or element.role == "combobox":
                inside = inside[:1]  # its list of choices; choosing one is checked by itself
            if text is None and not element.name and not re.search(r'"|: \S', "\n".join(inside)):
                refuse(f"this {element.role} has no name, so it may be one that is never allowed")
            hit = [name, *inside, *outside]
            if element.role in ("combobox", "listbox") and text is not None:
                hit.append(str(text))
            for never in self.never_use:
                if any(mentions(line, never) for line in hit):
                    refuse(f"the {shown} is, contains or chooses {never!r}, which is never allowed")
        search = element.role == "searchbox" or (
            element.role in ("textbox", "combobox")
            and (element.attribute("type") == "search" or any(mentions(name, w) for w in SEARCH_WORDS))
        )
        if enter and not search:
            refuse("Enter could send a form, so it is only allowed in search fields")
        if not self.read_only or any(same(name, may) for may in self.may_use):
            return
        if text is not None:
            if not search:
                refuse(f"this browser is read-only, and the {shown} is not a search field")
        elif not self.only_looks(element, name):
            refuse(f"this browser is read-only, and the {shown} could change something")

    def only_looks(self, element, name: str) -> bool:
        if element.role in LOOK_ROLES or " ".join(name.split()).casefold() in LOOK_NAMES:
            return True
        if element.role == "link":
            href = (element.attribute("href") or "").strip().lower()
            if href not in ("", "#") and not href.startswith("javascript:"):
                return True
        # It opens a menu or a part of the page.
        return any(element.attribute(a) not in (None, "") for a in ("aria-haspopup", "aria-expanded"))

    # --- the tools ---

    def browser_navigate(self, args: dict) -> str:
        url = str(args.get("url", "")).strip()
        if "://" not in url:
            url = "https://" + url
        if "\\" in url or "@" in urlsplit(url).netloc or not is_allowed(url, self.sites):
            raise Problem(f"{url} is not on an allowed site. {self.sites_text()}")
        self.open()
        self.seen = None
        note = self.question()
        self.browser.page.open(url)
        return self.page(note)

    def browser_navigate_back(self, args: dict) -> str:
        if self.browser:
            self.browser.page.back()
        return self.page()

    def browser_snapshot(self, args: dict) -> str:
        part = args.get("part") or 1
        return self.page(part=part if isinstance(part, int) else 1, find=str(args.get("find") or ""))

    def browser_click(self, args: dict) -> str:
        from agentbrowser import AgentBrowserError

        element = self.element(args)
        note = ""
        try:
            element.click()
        except AgentBrowserError:
            if not (note := self.question()):
                raise
        return self.page(note)

    def browser_type(self, args: dict) -> str:
        from agentbrowser import FormRefusedError

        element = self.element(args)
        text = str(args.get("text", ""))
        kinds = f"{element.attribute('type')} {element.attribute('autocomplete')}".lower()
        if "password" in kinds or "one-time-code" in kinds:
            raise Problem("passwords and codes are for the user to type, never for you")
        if re.search(r"\bcc-(number|csc|exp)", kinds):
            raise Problem("card details are for the user to type, never for you")
        try:
            element.fill(text)
        except FormRefusedError:
            if element.role not in ("combobox", "listbox"):
                raise
            element.select(text)
        if args.get("submit") is True:
            self.browser.keyboard.press("Enter")
        return self.page()

    def browser_wait_for(self, args: dict) -> str:
        if not self.browser:
            return self.page()
        if text := args.get("text"):
            self.browser.page.wait_for_text(str(text), timeout_ms=30_000)
        else:
            seconds = args.get("time")
            time.sleep(min(max(seconds, 0), 30) if isinstance(seconds, (int, float)) else 1)
        return self.page()

    def browser_screenshot(self, args: dict) -> str:
        if not self.browser:
            raise Problem("no page is open; use browser_navigate first")
        note = self.question()
        url = self.browser.page.url()
        if not is_allowed(url, self.sites):
            raise Problem(f"{note}{url} is not on an allowed site. {self.sites_text()}")
        path = self.save_picture(str(args.get("name") or ""), args.get("full_page") is True)
        if path.stat().st_size <= MAX_PICTURE:
            self.picture = path.read_bytes()
        return f"{note}Saved {path}\nAddress: {url}"

    def save_picture(self, name: str = "", full_page: bool = False) -> Path:
        """The model chooses only a part of the name, never the folder."""
        name = re.sub(r"[^\w-]+", "-", name or self.browser.page.title()).strip("-_")[:60] or "page"
        self.pictures.mkdir(parents=True, exist_ok=True)
        start = f"{time.strftime('%Y%m%d-%H%M%S')}-{name}"
        path = self.pictures / f"{start}.png"
        number = 2
        while path.exists():
            path = self.pictures / f"{start}-{number}.png"
            number += 1
        self.browser.page.capture.screenshot(path, full_page=full_page, format="png")
        return path

    def browser_close(self, args: dict) -> str:
        self.close()
        return "The browser is closed."

    def call(self, name: str, args: dict) -> tuple[str, bool]:
        """Run a tool. Returns its text, and whether it failed."""
        self.picture = b""
        try:
            text = getattr(self, name)(args)
            if self.every_step and name in STEPS:
                try:
                    text = f"Screenshot: {self.save_picture()}\n{text}"
                except Exception as e:
                    text = f"No screenshot: {type(e).__name__}: {e}\n{text}"
            return text, False
        except Problem as e:
            return str(e), True
        except Exception as e:
            text = f"{type(e).__name__}: {e}"
        try:  # a browser that does not even know its address is of no use
            if self.browser:
                text += "\n" + self.question()
                self.browser.page.url()
        except Exception:
            self.close()
            text += "\nThe browser had to be closed. Open the page again."
        return text.strip(), True


def answer(web: Web, message: dict) -> dict:
    method, params = message.get("method"), message.get("params") or {}
    if method == "initialize":
        return {
            "result": {
                "protocolVersion": "2025-06-18",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "llmc-browser", "version": "1"},
            }
        }
    if method == "ping":
        return {"result": {}}
    if method == "tools/list":
        tools = [
            {
                "name": name,
                "description": text + (web.limits() if name in ("browser_click", "browser_type") else ""),
                "inputSchema": {"type": "object", "properties": properties, "required": required},
            }
            for name, (text, properties, required) in TOOLS.items()
        ]
        return {"result": {"tools": tools}}
    if method == "tools/call" and params.get("name") in TOOLS:
        text, failed = web.call(params["name"], params.get("arguments") or {})
        content = [{"type": "text", "text": text}]
        if web.picture:
            data = base64.b64encode(web.picture).decode()
            content.append({"type": "image", "mimeType": "image/png", "data": data})
        return {"result": {"content": content, "isError": failed}}
    return {"error": {"code": -32601, "message": f"not supported: {method} {params.get('name', '')}"}}


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Lets llmc use a web browser",
        usage=argparse.SUPPRESS,  # llmc shows errors in one line
        allow_abbrev=False,
    )
    parser.add_argument("--allow", nargs="+", required=True, type=site, metavar="SITE")
    parser.add_argument("--read-only", action="store_true", help="only look: links, tabs, menus and search")
    parser.add_argument(
        "--may-use", nargs="+", action="extend", default=[], type=words, metavar="NAME", help="allow this with --read-only"
    )
    parser.add_argument(
        "--never-use",
        nargs="+",
        action="extend",
        default=[],
        type=words,
        metavar="WORDS",
        help="refuse every button, link or field whose name contains this",
    )
    parser.add_argument("--pictures", type=Path, default=PICTURES, metavar="FOLDER", help="where screenshots go")
    parser.add_argument("--every-step", action="store_true", help="save a screenshot after every step")
    parser.add_argument("--headless", action="store_true", help="do not show the window")
    parser.add_argument("--browser", default=find_edge(), help="path of Edge or Chrome")
    args = parser.parse_args()
    if args.may_use and not args.read_only:
        parser.error("--may-use needs --read-only")
    warnings.simplefilter("ignore")
    # Only answers may go to standard output; whatever else is printed goes to the errors.
    out = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)
    try:
        import agentbrowser  # noqa: F401
    except ImportError as e:
        sys.exit(f"{e}. Install it: {sys.executable} -m pip install pyagentbrowser==0.45.1")
    web = Web(
        args.allow,
        args.browser,
        args.headless,
        args.read_only,
        tuple(args.may_use),
        tuple(args.never_use),
        Path(os.path.expandvars(args.pictures)).expanduser().resolve(),
        args.every_step,
    )
    try:
        for line in sys.stdin.buffer:
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if isinstance(message, dict) and "method" in message and "id" in message:
                reply = {"jsonrpc": "2.0", "id": message["id"], **answer(web, message)}
                out.write(json.dumps(reply).encode() + b"\n")
                out.flush()
    finally:
        web.close()


if __name__ == "__main__":
    main()
