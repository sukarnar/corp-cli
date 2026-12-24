"""An MCP server that lets llmc work with Git repositories on this computer.

    python git_server.py --repo C:\\work\\app C:\\work\\tools

Each folder is a repository, or holds repositories. No others can be used.
It can look, commit, make or change branches, and fetch, pull and push. It has
no way to force a push, merge, delete, reset or discard anything. Only fetch,
pull and push use the network, and only with the remotes the repository has.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from fnmatch import fnmatch
from pathlib import Path

MAX_TEXT = 18_000  # llmc cuts off longer results
MAX_NEW = 20  # new files shown in one diff
# Files that likely hold secrets, as in llmc itself: never shown and never committed.
SECRET = [
    ".env", ".env.*", "*.pem", "*.key", "*.pfx", "*.p12", "*.kdbx", "id_rsa*", "id_ecdsa*",
    "id_ed25519*", ".netrc", ".npmrc", ".pypirc", ".git-credentials", "credentials*",
]  # fmt: skip
# Settings of a repository must not start other programs while we only look.
SAFE = ["core.fsmonitor=false", "core.quotePath=false", "color.ui=false", "log.showSignature=false"]
PATCH = ["--no-ext-diff", "--no-textconv", "--submodule=short", "--stat", "--patch"]

TEXT = {"type": "string"}
PATH = {"type": "string", "description": "Only this file or folder, relative to the repository"}
TOOLS = {
    "status": ("Show the branch and the changed files.", {}, []),
    "diff": (
        "Show changes line by line. Without base: everything not committed yet, with new files. "
        "With base: what head added since it left base.",
        {"base": TEXT, "head": {"type": "string", "description": "Default: HEAD"}, "path": PATH},
        [],
    ),
    "log": (
        "List commits, newest first. With base: only what ref has and base does not, with full messages.",
        {
            "ref": {"type": "string", "description": "Branch, tag or commit; default: HEAD"},
            "base": {"type": "string", "description": "Such as the tag of the last release"},
            "path": PATH,
            "search": {"type": "string", "description": "Only commits with this text in the message"},
            "count": {"type": "integer", "description": "Default 20, at most 100"},
        },
        [],
    ),
    "show": ("Show one commit with its changes.", {"commit": TEXT, "path": PATH}, ["commit"]),
    "branches": ("List the branches, last used first, and the newest tags.", {}, []),
    "commit": (
        "Commit the named files as they are now, and nothing else. New and deleted files work too.",
        {
            "message": TEXT,
            "files": {
                "type": "array",
                "items": TEXT,
                "description": "Each file by its full path as status shows it; no folders",
            },
        },
        ["message", "files"],
    ),
    "new_branch": ("Make a branch from the current commit and switch to it.", {"name": TEXT}, ["name"]),
    "switch": ("Switch to another local branch.", {"name": TEXT}, ["name"]),
    "fetch": (
        "Get the news from a remote. Changes no files and no local branch.",
        {"remote": {"type": "string", "description": "Default: the one of the current branch"}},
        [],
    ),
    "pull": (
        "Fetch, then bring the current branch up to date. Refused if that needs a merge.",
        {"branch": {"type": "string", "description": "The current branch, as status shows it"}},
        ["branch"],
    ),
    "push": (
        "Send the commits of the current branch to the branch of the same name on a remote. Never forces.",
        {
            "branch": {"type": "string", "description": "The current branch, as status shows it"},
            "remote": {"type": "string", "description": "Such as origin"},
        },
        ["branch", "remote"],
    ),
}


class Problem(Exception):
    """Something the model should be told."""


def is_secret(path: str) -> bool:
    name = path.rstrip("/").rsplit("/", 1)[-1].lower()
    return any(fnmatch(name, pattern) for pattern in SECRET)


def find_repos(folders: list[str]) -> dict[str, Path]:
    """Name and place of every repository in or directly below these folders."""
    out: dict[str, Path] = {}
    for given in folders:
        folder = Path(given).expanduser().resolve()
        if not folder.is_dir():
            sys.exit(f"--repo: {given} is not a folder")
        found = [folder] if (folder / ".git").exists() else []
        found = found or sorted(p.parent for p in folder.glob("*/.git"))
        if not found:
            sys.exit(f"--repo: {given} is not a Git repository and has none directly in it")
        for repo in found:
            if out.setdefault(repo.name, repo) != repo:
                sys.exit(f"--repo: {out[repo.name]} and {repo} have the same name")
    return out


def environment(network: bool = False) -> dict[str, str]:
    """Without variables that would send Git to another repository or start programs."""
    keep = ("GIT_AUTHOR_", "GIT_COMMITTER_", "GIT_CONFIG_")
    if network:  # how the user signs in and which certificates count
        keep += ("GIT_SSH", "GIT_SSL_", "GIT_ASKPASS", "GIT_HTTP_", "GIT_PROXY_")
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.upper().startswith("GIT_") or k.upper().startswith(keep)
    }
    env |= {"GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"}
    return env if network else env | {"GIT_NO_LAZY_FETCH": "1"}


class Git:
    def __init__(self, repo: Path, program: str):
        self.repo = repo
        self.program = program

    def run(self, *args: str, text: str = "", ok=(0,), changes=False, network=False) -> str:
        settings = [part for s in SAFE for part in ("-c", s)]
        env = environment(network) | ({} if changes else {"GIT_OPTIONAL_LOCKS": "0"})
        try:
            done = subprocess.run(
                [self.program, "--no-pager", "-C", str(self.repo), *settings, *args],
                input=text.encode(),
                capture_output=True,
                env=env,
                timeout=100,
            )
        except subprocess.TimeoutExpired:
            raise Problem("git did not finish within 100 seconds") from None
        out = done.stdout.decode("utf-8", "replace")
        if done.returncode not in ok:
            said = done.stderr.decode("utf-8", "replace").strip() or out.strip()
            said = re.sub(r"://[^/\s@]+@", "://", said)  # an address may hold a password
            raise Problem(f"git {args[0]} failed: {said[-3000:]}")
        return out

    def ref(self, name) -> str:
        """The commit that a name stands for, so that no option or path gets through."""
        if not isinstance(name, str) or not re.fullmatch(r"[^\s\-:][^\s:]*", name) or ".." in name:
            raise Problem(f"{name!r} is not a branch, tag or commit")
        try:
            return self.run("rev-parse", "--verify", "--quiet", "--end-of-options", name + "^{commit}").strip()
        except Problem:
            raise Problem(f"there is no branch, tag or commit {name!r}") from None

    def head(self) -> str:
        """The current commit, or nothing at all in a new repository."""
        try:
            return self.ref("HEAD")
        except Problem:
            return self.run("hash-object", "-t", "tree", "--stdin").strip()

    def paths(self, path) -> list[str]:
        """Limit a command to a path, and never to files with secrets."""
        if path is not None and not isinstance(path, str):
            raise Problem("path must be a text")
        path = (path or "").replace("\\", "/").removeprefix("./").rstrip("/")
        if path.startswith("/") or ":" in path or ".." in path.split("/"):
            raise Problem("path must be inside the repository, such as src/app.py")
        path = "" if path == "." else path
        return ["--", f":(top,literal){path}" if path else ":(top)"] + [
            f":(top,exclude,icase,glob)**/{pattern}{below}" for pattern in SECRET for below in ("", "/**")
        ]

    def changed(self) -> dict[str, str]:
        """Every file that is not committed as it is, with the two letters of git status."""
        out = self.run("status", "--porcelain=v1", "-z", "--no-renames", "--untracked-files=all")
        return {entry[3:]: entry[:2] for entry in out.split("\0") if entry}

    # --- the tools ---

    def status(self, args: dict) -> str:
        out = self.run("status", "--short", "--branch", "--untracked-files=all")
        return out if len(out.splitlines()) > 1 else out + "Nothing to commit.\n"

    def diff(self, args: dict) -> str:
        where = self.paths(args.get("path"))
        if args.get("base"):
            base, head = self.ref(args["base"]), self.ref(args.get("head") or "HEAD")
            return self.run("diff", *PATCH, f"{base}...{head}", *where) or "No changes."
        if args.get("head"):
            raise Problem("give base as well")
        out = self.run("diff", *PATCH, self.head(), *where)
        new = self.run("ls-files", "-z", "--others", "--exclude-standard", *where).split("\0")[:-1]
        for name in new[:MAX_NEW]:
            if len(out) > MAX_TEXT:
                break
            out += self.run("diff", *PATCH[:3], "--no-index", "--", "/dev/null", name, ok=(0, 1))
        if len(new) > MAX_NEW:
            out += f"\n{len(new) - MAX_NEW} more new files are not shown; status lists them.\n"
        hidden = [f for f in self.changed() if any(map(is_secret, f.split("/")))]
        if hidden:
            out += f"\nNot shown, because they may hold secrets: {', '.join(hidden[:20])}\n"
        return out or "No changes."

    def log(self, args: dict) -> str:
        count = args.get("count", 20)
        count = min(max(count, 1), 100) if isinstance(count, int) else 20
        options = [f"--max-count={count}", "--date=short", "--format=%h %ad %an%d: %s"]
        if search := args.get("search"):
            options += ["--fixed-strings", "--regexp-ignore-case", f"--grep={search}"]
        where = self.paths(args["path"]) if args.get("path") else ["--"]
        ref = self.ref(args.get("ref") or "HEAD")
        if not args.get("base"):
            return self.run("log", *options, ref, *where) or "No commits."
        wanted = [f"{self.ref(args['base'])}..{ref}"]
        if args.get("search"):
            wanted = [*options[3:], *wanted]
        entries = self.run(
            "log", "-z", "--date=short", "--format=%h %ad %an%d: %s%n%w(0,4,4)%b", *wanted, *where
        ).split("\0")
        entries = [e.strip() for e in entries if e.strip()]
        out, shown = "", 0
        for entry in entries:  # whole commits only, so that none is missed unnoticed
            entry = entry if len(entry) <= 2000 else entry[:2000] + " [cut off; use show]"
            if out and len(out) + len(entry) > MAX_TEXT - 200:
                break
            out, shown = f"{out}{entry}\n", shown + 1
        note = f"{len(entries)} commit{'' if len(entries) == 1 else 's'}"
        if shown < len(entries):
            note += f". Only the newest {shown} are shown, {len(entries) - shown} are missing; use path to see them"
        return f"{note}.\n{out}"

    def show(self, args: dict) -> str:
        commit = self.ref(args.get("commit"))
        head = self.run("show", "--no-patch", "--format=commit %H%nAuthor: %an <%ae>%nDate: %ad%n%n%B", commit)
        body = self.run("show", "--format=", *PATCH, commit, *self.paths(args.get("path")))
        return f"{head.rstrip()}\n\n{body or 'No changes to show.'}"

    def branches(self, args: dict) -> str:
        form = "%(if)%(HEAD)%(then)* %(else)  %(end)%(refname:lstrip=2) %(committerdate:short) %(contents:subject)"
        out = self.run("branch", "--all", "--sort=-committerdate", f"--format={form}") or "No branches yet.\n"
        form = "  %(refname:lstrip=2) %(creatordate:short)"
        tags = self.run("for-each-ref", "--sort=-creatordate", "--count=30", f"--format={form}", "refs/tags")
        return out + (f"Newest tags:\n{tags}" if tags else "No tags.\n")

    def commit(self, args: dict) -> str:
        message, files = args.get("message"), args.get("files")
        if not isinstance(message, str) or not message.strip():
            raise Problem("the commit needs a message")
        if not isinstance(files, list) or not files or not all(isinstance(f, str) for f in files):
            raise Problem("files must be a list of file names")
        files = list(dict.fromkeys(f.replace("\\", "/") for f in files))
        state = self.changed()
        # Exact names only: a folder would take in files the user did not see.
        if wrong := [f for f in files if f not in state]:
            raise Problem(f"not a changed file: {', '.join(wrong)}. Use the names that status shows")
        if secret := [f for f in files if any(map(is_secret, f.split("/")))]:
            raise Problem(f"may hold secrets, so only the user can commit it: {', '.join(secret)}")
        if clash := [f for f in files if "U" in state[f] or state[f] in ("AA", "DD")]:
            raise Problem(f"has merge conflicts, which the user must solve: {', '.join(clash)}")
        where = ["--", *(f":(top,literal){f}" for f in files)]
        new = [f":(top,literal){f}" for f in files if state[f] == "??"]
        if new:
            self.run("add", "--", *new, changes=True)
        try:
            self.run("commit", "--quiet", "--only", "--file=-", *where, text=message, changes=True)
        except Problem:
            if new:  # leave the repository as it was
                self.run("rm", "--cached", "--quiet", "--force", "--", *new, changes=True)
            raise
        return "Committed. " + self.run("show", "--stat", "--format=%h %s", "HEAD")

    def new_branch(self, args: dict) -> str:
        name = self.branch_name(args)
        self.run("switch", "--quiet", "--no-track", "--create", name, changes=True)
        return f"Made the branch {name} and switched to it.\n" + self.status({})

    def switch(self, args: dict) -> str:
        # Git itself refuses when this would overwrite changes.
        self.run("switch", "--quiet", "--no-guess", self.branch_name(args), changes=True)
        return self.status({})

    def fetch(self, args: dict) -> str:
        remote = args.get("remote") or self.upstream(self.current())[0] or "origin"
        self.get(remote)
        return f"Fetched from {remote}.\n" + self.status({})

    def pull(self, args: dict) -> str:
        branch = self.named_branch(args)
        remote, upstream = self.upstream(branch)
        if not remote:
            raise Problem(f"{branch} is not connected to a branch on a remote, so there is nothing to pull")
        self.get(remote)
        before, after = self.ref("HEAD"), self.ref(upstream)
        ahead, behind = self.run("rev-list", "--left-right", "--count", f"{before}...{after}").split()
        if behind == "0":
            return "Already up to date.\n" + self.status({})
        if ahead != "0":
            raise Problem(
                f"{branch} has {ahead} commits that {remote} does not have, and {remote} has {behind} "
                "new ones. Nothing was changed. The user must merge or rebase"
            )
        # Git itself refuses when this would overwrite changes.
        self.run("merge", "--quiet", "--ff-only", "--no-autostash", after, changes=True)
        news = self.run("log", "--max-count=50", "--format=%h %an: %s", f"{before}..{after}")
        files = self.run("diff", "--no-ext-diff", "--stat", before, after)
        return f"{branch} has {behind} new commits:\n{news}\n{files}"

    def push(self, args: dict) -> str:
        branch, remote = self.named_branch(args), args.get("remote")
        self.check_remote(remote)
        head = self.ref("HEAD")
        unsent = [head, "--not", f"--remotes={remote}"]
        names = self.run("log", "-z", "-m", "--name-only", "--diff-filter=d", "--no-renames", "--format=", *unsent)
        secret = {n for n in names.replace("\n", "\0").split("\0") if any(map(is_secret, n.split("/")))}
        if secret:
            raise Problem(f"these commits hold files with likely secrets: {', '.join(sorted(secret)[:20])}. Only the user can push them")
        news = self.run("log", "--max-count=50", "--format=%h %an: %s", *unsent)
        options = ["--quiet", "--no-force", "--no-follow-tags", "--recurse-submodules=no"]
        if not self.upstream(branch)[0]:
            options.append("--set-upstream")
        try:
            # Both names in full: settings of the repository must not choose another target.
            where = f"refs/heads/{branch}:refs/heads/{branch}"
            self.run("push", *options, "--", remote, where, changes=True, network=True)
        except Problem as e:
            if "rejected" in str(e):
                raise Problem(f"{e}\nNothing was sent. Do not force it; pull first, or tell the user") from None
            raise
        return f"Pushed {branch} to {remote}.\n{news or 'The remote had all commits already.'}"

    def get(self, remote) -> None:
        self.check_remote(remote)
        self.run("fetch", "--quiet", "--recurse-submodules=no", "--", remote, changes=True, network=True)

    def check_remote(self, name) -> None:
        """Only the remotes the user set up, never an address."""
        remotes = self.run("remote").split()
        if name not in remotes:
            raise Problem(f"remote must be one of: {', '.join(remotes) or '(this repository has none)'}")

    def current(self) -> str:
        return self.run("symbolic-ref", "--quiet", "--short", "HEAD", ok=(0, 1)).strip()

    def named_branch(self, args: dict) -> str:
        """The current branch, if it is the one that the user approved."""
        branch = self.current()
        if not branch:
            raise Problem("no branch is checked out")
        if args.get("branch") != branch:
            raise Problem(f"the current branch is {branch}; give that as branch, or switch first")
        return branch

    def upstream(self, branch: str) -> tuple[str, str]:
        """The remote of a branch and the full name of the branch it follows there."""
        form = "--format=%(refname)%00%(upstream:remotename)%00%(upstream)"
        for line in self.run("for-each-ref", form, f"refs/heads/{branch}").splitlines():
            name, remote, follows = line.split("\0")
            if name == f"refs/heads/{branch}" and remote not in ("", "."):
                return remote, follows
        return "", ""

    def branch_name(self, args: dict) -> str:
        name = args.get("name")
        try:
            if not isinstance(name, str) or name.startswith(("-", "@")):
                raise Problem("")
            self.run("check-ref-format", f"refs/heads/{name}")
        except (Problem, ValueError):
            raise Problem(f"{name!r} is not a good name for a branch") from None
        return name


def call(repos: dict[str, Path], program: str, name: str, args: dict) -> tuple[str, bool]:
    """Run a tool. Returns its text, and whether it failed."""
    try:
        repo = args.get("repo") or (next(iter(repos)) if len(repos) == 1 else None)
        if not isinstance(repo, str) or repo not in repos:
            raise Problem(f"repo must be one of: {', '.join(repos)}")
        text = getattr(Git(repos[repo], program), name)(args)
    except Problem as e:
        return str(e), True
    except Exception as e:
        return f"{type(e).__name__}: {e}", True
    if len(text) > MAX_TEXT:
        text = text[:MAX_TEXT] + "\n[cut off; use path to see one file or folder]"
    return text, False


def answer(repos: dict[str, Path], program: str, message: dict) -> dict:
    method, params = message.get("method"), message.get("params") or {}
    if method == "initialize":
        return {
            "result": {
                "protocolVersion": "2025-06-18",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "llmc-git", "version": "1"},
            }
        }
    if method == "ping":
        return {"result": {}}
    if method == "tools/list":
        repo = {"type": "string", "enum": list(repos), "description": "The repository"}
        first = ["repo"] if len(repos) > 1 else []
        tools = [
            {
                "name": name,
                "description": text,
                "inputSchema": {
                    "type": "object",
                    "properties": {"repo": repo, **properties},
                    "required": first + required,
                },
            }
            for name, (text, properties, required) in TOOLS.items()
        ]
        return {"result": {"tools": tools}}
    if method == "tools/call" and params.get("name") in TOOLS:
        text, failed = call(repos, program, params["name"], params.get("arguments") or {})
        return {"result": {"content": [{"type": "text", "text": text}], "isError": failed}}
    return {"error": {"code": -32601, "message": f"not supported: {method} {params.get('name', '')}"}}


def main() -> None:
    parser = argparse.ArgumentParser(description="Lets llmc work with local Git repositories")
    parser.add_argument("--repo", nargs="+", required=True, metavar="FOLDER")
    args = parser.parse_args()
    program = shutil.which("git")
    if not program:
        sys.exit("git was not found. Install Git, or add it to PATH")
    repos = find_repos(args.repo)
    for line in sys.stdin.buffer:
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if isinstance(message, dict) and "method" in message and "id" in message:
            reply = {"jsonrpc": "2.0", "id": message["id"], **answer(repos, program, message)}
            sys.stdout.buffer.write(json.dumps(reply).encode() + b"\n")
            sys.stdout.buffer.flush()


if __name__ == "__main__":
    main()
