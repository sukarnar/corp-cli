"""The example MCP server for local Git repositories."""

import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from test_llmc import isolated, run  # noqa: F401
from test_tools import approve, llm, work, write_user  # noqa: F401

SERVER = Path(__file__).parent.parent / "examples" / "mcp" / "git_server.py"
spec = importlib.util.spec_from_file_location("git_server", SERVER)
server = importlib.util.module_from_spec(spec)
spec.loader.exec_module(server)

GIT = shutil.which("git")
pytestmark = pytest.mark.skipif(not GIT, reason="needs Git")


class Repo:
    def __init__(self, path):
        self.path = path
        path.mkdir(parents=True)
        self.git("init", "-q", "-b", "main")

    def git(self, *args):
        done = subprocess.run([GIT, "-C", str(self.path), *args], capture_output=True, check=True)
        return done.stdout.decode("utf-8")

    def write(self, name, text):
        file = self.path / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8", newline="\n")

    def __call__(self, tool, **args):
        text, failed = server.call({self.path.name: self.path}, GIT, tool, args)
        assert not failed, text
        return text

    def fails(self, tool, **args):
        text, failed = server.call({self.path.name: self.path}, GIT, tool, args)
        assert failed, text
        return text


@pytest.fixture
def repo(tmp_path, monkeypatch):
    settings = tmp_path / "gitconfig"
    settings.write_text("[user]\nname = Ann\nemail = ann@example.com\n[core]\nautocrlf = false\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(settings))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    r = Repo(tmp_path / "repos" / "app")
    r.write("a.txt", "one\n")
    r.write("src/b.txt", "bee\n")
    r.git("add", ".")
    r.git("commit", "-qm", "First")
    return r


def test_looking(repo):
    assert "## main" in repo("status") and "Nothing to commit" in repo("status")
    assert repo("diff") == "No changes."
    repo.write("a.txt", "two\n")
    repo.write("new größe.txt", "fresh\n")
    repo.git("add", "a.txt")  # staged or not makes no difference
    assert "a.txt" in repo("status") and "new größe.txt" in repo("status")
    text = repo("diff")
    assert "-one" in text and "+two" in text and "+fresh" in text
    assert "two" not in repo("diff", path="src") and "+two" in repo("diff", path="a.txt")
    assert "First" in repo("log") and "First" in repo("log", path="src\\b.txt", search="FIRST")
    assert repo("log", search="nothing") == "No commits."
    text = repo("show", commit="HEAD")
    assert "Author: Ann" in text and "+one" in text
    assert "+one" not in repo("show", commit="main", path="src")
    assert "* main" in repo("branches")


def test_looking_changes_nothing(repo):
    repo.write("a.txt", "two\n")
    repo.write("n.txt", "x\n")
    index = (repo.path / ".git" / "index").read_bytes()
    for tool in ("status", "diff", "log", "branches"):
        repo(tool)
    assert (repo.path / ".git" / "index").read_bytes() == index


def test_commit_takes_only_the_named_files(repo):
    repo.write("a.txt", "two\n")
    repo.write("src/b.txt", "changed\n")
    repo.write("src/new.txt", "new\n")
    repo.write("src/other.txt", "other\n")
    repo.git("add", "src/b.txt")  # staged by the user, but not named
    text = repo("commit", message='Change "a"\n\nWhy: größe', files=["a.txt", "src\\new.txt"])
    assert text.startswith("Committed.")
    assert repo.git("show", "--name-only", "--format=", "HEAD").split() == ["a.txt", "src/new.txt"]
    assert repo.git("log", "-1", "--format=%B").strip() == 'Change "a"\n\nWhy: größe'
    assert repo.git("diff", "--cached", "--name-only").split() == ["src/b.txt"]
    (repo.path / "a.txt").unlink()
    repo("commit", message="Remove a", files=["a.txt"])
    assert "a.txt" not in repo.git("ls-files")


@pytest.mark.parametrize("files", [["src"], ["."], ["*"], ["a.txt"], ["../x"], ["--all"], [":(top)"], [], "n.txt", [1]])
def test_commit_refuses_other_names(repo, files):
    repo.write("n.txt", "x")
    repo.write("src/b.txt", "x")
    repo.fails("commit", message="m", files=files)
    assert repo.git("rev-list", "--count", "HEAD").strip() == "1"


def test_failed_commit_leaves_the_repository_as_it_was(repo):
    repo.write(".git/hooks/pre-commit", "#!/bin/sh\necho checks failed >&2\nexit 1\n")
    (repo.path / ".git/hooks/pre-commit").chmod(0o755)
    repo.write("a.txt", "two\n")
    repo.write("n.txt", "x\n")
    before = repo.git("status", "--porcelain")
    assert "checks failed" in repo.fails("commit", message="m", files=["a.txt", "n.txt"])
    assert repo.git("status", "--porcelain") == before


def test_secrets_stay_hidden(repo):
    repo.write(".env", "PASSWORD=hunter2\n")
    repo.write("conf/Server.KEY", "hunter2\n")
    text = repo("diff")
    assert "hunter2" not in text and ".env" in text and "conf/Server.KEY" in text
    assert "hunter2" not in repo("diff", path=".env") + repo("diff", path="conf")
    assert "secrets" in repo.fails("commit", message="m", files=[".env"])
    repo.git("add", "-f", ".")
    repo.git("commit", "-qm", "Oops")
    assert "hunter2" not in repo("show", commit="HEAD") + repo("diff", base="HEAD~1")
    repo.write(".env", "PASSWORD=hunter2 again\n")
    assert "hunter2" not in repo("diff")


def test_branches(repo):
    repo.write("a.txt", "work\n")
    assert "Made the branch feature/x" in repo("new_branch", name="feature/x")
    repo("commit", message="Work", files=["a.txt"])
    repo("switch", name="main")
    text = repo("diff", base="main", head="feature/x")
    assert "+work" in text and repo("diff", base="feature/x") == "No changes."
    repo.write("a.txt", "precious\n")
    assert "overwritten" in repo.fails("switch", name="feature/x")
    assert (repo.path / "a.txt").read_text() == "precious\n"
    for name in ("-f", "--detach", "a b", "@{-1}", "", None, "x..y"):
        repo.fails("new_branch", name=name)
        repo.fails("switch", name=name)


@pytest.mark.parametrize("ref", ["--output=x", "-p", "HEAD:a.txt", "nope", "main..main", "a b", 5, "--"])
def test_names_are_never_options(repo, ref):
    repo.fails("show", commit=ref)
    repo.fails("log", ref=ref)
    repo.fails("diff", base=ref)
    repo.fails("diff", base="main", head=ref)
    assert not (repo.path / "x").exists()


def test_paths_stay_inside(repo, tmp_path):
    (tmp_path / "outside.txt").write_text("private")
    bad = ("../../outside.txt", "src/../../../outside.txt", "..\\..", str(tmp_path / "outside.txt"), "/x", ":(top)")
    for path in bad:
        for tool, args in (("diff", {}), ("log", {}), ("show", {"commit": "HEAD"})):
            assert "inside the repository" in repo.fails(tool, path=path, **args)
    repo.write("a.txt", "two\n")
    assert "+two" in repo("diff", path=".") and "+two" in repo("diff", path="./a.txt")


def test_looking_starts_no_programs(repo, tmp_path, monkeypatch):
    trap = tmp_path / "trap"
    script = tmp_path / "t.sh"
    script.write_text(f"#!/bin/sh\necho x >> '{trap.as_posix()}'\n", newline="\n")
    script.chmod(0o755)
    command = f"sh '{script.as_posix()}'"
    for key in ("core.fsmonitor", "diff.external", "diff.t.textconv", "core.pager", "gpg.program"):
        repo.git("config", key, command)
    repo.git("config", "log.showSignature", "true")
    monkeypatch.setenv("GIT_EXTERNAL_DIFF", command)
    repo.write(".git/info/attributes", "*.txt diff=t\n")
    repo.write("a.txt", "two\n")
    trap.unlink(missing_ok=True)
    for tool, args in (("status", {}), ("diff", {}), ("log", {}), ("show", {"commit": "HEAD"}), ("branches", {})):
        repo(tool, **args)
    assert not trap.exists()
    repo.git("diff")  # without the server, the trap works
    assert trap.exists()


def test_empty_repository(repo, tmp_path):
    empty = Repo(tmp_path / "empty")
    empty.write("a.txt", "x\n")
    assert "+x" in empty("diff") and "No commits yet" in empty("status")
    empty.fails("log")
    empty("commit", message="First", files=["a.txt"])
    assert "First" in empty("log")


def test_other_repositories_are_out_of_reach(repo, tmp_path, monkeypatch):
    other = Repo(tmp_path / "repos" / "tools")
    Repo(tmp_path / "private")
    found = server.find_repos([str(tmp_path / "repos")])
    assert set(found) == {"app", "tools"}
    for name in ("private", "../private", str(tmp_path / "private"), None, 1):
        text, failed = server.call(found, GIT, "status", {"repo": name})
        assert failed and "app, tools" in text
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "private" / ".git"))
    assert "First" in server.call(found, GIT, "log", {"repo": "app"})[0]
    monkeypatch.delenv("GIT_DIR")
    Repo(tmp_path / "more" / "tools")
    with pytest.raises(SystemExit, match="same name"):
        server.find_repos([str(other.path), str(tmp_path / "more")])
    for bad in (tmp_path / "missing", repo.path / "src"):
        with pytest.raises(SystemExit, match="--repo"):
            server.find_repos([str(bad)])


@pytest.fixture
def remote(repo, tmp_path):
    """An empty remote called origin, and a colleague with a copy of it."""
    bare = tmp_path / "origin.git"
    subprocess.run([GIT, "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    repo.git("remote", "add", "origin", bare.as_uri())
    repo("push", branch="main", remote="origin")
    other = Repo(tmp_path / "colleague")
    other.git("remote", "add", "origin", bare.as_uri())
    other.git("pull", "-q", "--set-upstream", "origin", "main")

    def heads():
        out = subprocess.run([GIT, "-C", str(bare), "branch", "--format=%(refname:short) %(subject)"], capture_output=True)
        return out.stdout.decode().splitlines()

    other.heads = heads
    return other


def by_colleague(remote, name="c.txt"):
    remote.write(name, "from a colleague\n")
    remote.git("add", ".")
    remote.git("commit", "-qm", "Theirs")
    remote.git("push", "-q")


def test_push(repo, remote):
    assert remote.heads() == ["main First"]
    assert "origin/main" in repo("status")  # connected by the first push
    repo.write("a.txt", "two\n")
    repo("commit", message="Second", files=["a.txt"])
    repo.git("branch", "private")
    repo.git("tag", "-a", "v1", "-m", "v1")
    repo.git("config", "push.followTags", "true")
    repo.git("config", "remote.origin.push", "+refs/heads/*:refs/heads/*")
    text = repo("push", branch="main", remote="origin")
    assert "Pushed main to origin" in text and "Second" in text and "First" not in text
    assert remote.heads() == ["main Second"]
    assert "all commits already" in repo("push", branch="main", remote="origin")
    repo("new_branch", name="feature/x")
    assert "current branch is feature/x" in repo.fails("push", branch="main", remote="origin")
    repo("push", branch="feature/x", remote="origin")
    assert remote.heads() == ["feature/x Second", "main Second"]


def test_push_ignores_a_differently_named_upstream(repo, remote):
    repo.git("switch", "-q", "-c", "mine", "--track", "origin/main")
    repo.write("a.txt", "two\n")
    repo("commit", message="Mine", files=["a.txt"])
    repo("push", branch="mine", remote="origin")
    assert remote.heads() == ["main First", "mine Mine"]


def test_push_never_forces(repo, remote):
    by_colleague(remote)
    repo.write("a.txt", "two\n")
    repo("commit", message="Mine", files=["a.txt"])
    repo.git("config", "remote.origin.push", "+refs/heads/main:refs/heads/main")
    assert "Do not force it" in repo.fails("push", branch="main", remote="origin")
    for remote_name in ("origin --force", "--force", "+main", "https://evil.test/x.git", "..", None):
        assert "one of: origin" in repo.fails("push", branch="main", remote=remote_name)
    assert remote.heads() == ["main Theirs"]


def test_push_refuses_secrets(repo, remote):
    repo.write("conf/.env", "PASSWORD=hunter2\n")
    repo.git("add", "-f", ".")
    repo.git("commit", "-qm", "Oops")
    repo.git("rm", "-q", "conf/.env")
    repo.git("commit", "-qm", "Removed again")  # but it is still in the history
    text = repo.fails("push", branch="main", remote="origin")
    assert "conf/.env" in text and "hunter2" not in text
    assert remote.heads() == ["main First"]


def test_fetch_and_pull(repo, remote):
    assert "up to date" in repo("pull", branch="main")
    by_colleague(remote)
    repo.write("a.txt", "my change\n")
    assert "behind 1" in repo("fetch") and not (repo.path / "c.txt").exists()
    text = repo("pull", branch="main")
    assert "1 new commits" in text and "Theirs" in text and "c.txt" in text
    assert (repo.path / "c.txt").exists() and (repo.path / "a.txt").read_text() == "my change\n"
    by_colleague(remote, "a.txt")
    assert "overwritten" in repo.fails("pull", branch="main")
    assert (repo.path / "a.txt").read_text() == "my change\n"
    for name in ("--all", "--upload-pack=x", "ext::sh", str(remote.path)):
        assert "one of: origin" in repo.fails("fetch", remote=name)


def test_pull_never_merges(repo, remote):
    by_colleague(remote)
    repo.write("a.txt", "two\n")
    repo("commit", message="Mine", files=["a.txt"])
    repo.git("config", "pull.rebase", "true")
    before = repo.git("rev-parse", "HEAD")
    assert "must merge or rebase" in repo.fails("pull", branch="main")
    assert repo.git("rev-parse", "HEAD") == before
    assert "current branch is main" in repo.fails("pull", branch="other")
    repo("new_branch", name="lone")
    assert "nothing to pull" in repo.fails("pull", branch="lone")
    repo.git("checkout", "-q", "--detach")
    assert "no branch" in repo.fails("push", branch="HEAD", remote="origin")


def test_no_remote_and_no_password_in_errors(repo):
    assert "has none" in repo.fails("fetch")
    repo.git("remote", "add", "origin", "http://ann:hunter2@127.0.0.1:1/x.git")
    assert "hunter2" not in repo.fails("fetch") + repo.fails("push", branch="main", remote="origin")


def test_agent_names_every_tool():
    text = (SERVER.parent.parent / "agents" / "git.md").read_text(encoding="utf-8")
    listed = text.split("tools: ")[1].split("\n")[0].split(", ")
    assert set(listed) == {f"git_{name}" for name in server.TOOLS}


def test_through_llmc(llm, repo, tmp_path, approve):  # noqa: F811
    """With the README's settings: looking does not ask, committing does."""
    readme = (SERVER.parents[2] / "README.md").read_text(encoding="utf-8")
    start = readme.index("[mcp.git]")
    trust = next(x for x in readme[start:].splitlines() if x.startswith("trust"))
    command = json.dumps([sys.executable, str(SERVER), "--repo", str(repo.path)])
    write_user(tmp_path, f"[mcp.git]\ncommand = {command}\n{trust}")
    shutil.copytree(SERVER.parent.parent / "agents", tmp_path / ".llmc" / "agents")
    repo.write("a.txt", "two\n")
    commit = [("git_commit", {"message": "Second", "files": ["a.txt"]})]
    asked = approve("no", "yes")
    script = [[("git_status", {})], [("git_diff", {})], commit, commit, "done"]
    (code, _, _), results = llm(*script, args=("ask", "go", "--agent", "git"))
    assert code == 0 and "+two" in results[1]
    assert len(asked) == 2 and "Second" in asked[0][1] and "a.txt" in asked[0][1]
    assert results[3].startswith("Committed.") and repo.git("rev-list", "--count", "HEAD").strip() == "2"


def test_changes_since_a_release(repo):
    assert "No tags" in repo("branches")
    repo.git("tag", "v1.0")
    repo.write("a.txt", "two\n")
    repo.git("commit", "-qam", "Second\n\nFixes INC0010001\nand more")
    repo.write("src/b.txt", "wasp\n")
    repo.git("commit", "-qam", "Third")
    repo.git("tag", "-a", "v1.1", "-m", "x")
    assert "Newest tags:" in repo("branches") and "v1.1 2" in repo("branches")
    out = repo("log", base="v1.0")
    assert out.startswith("2 commits.") and "INC0010001" in out and "First" not in out
    assert out.index("Third") < out.index("Second")
    assert repo("log", base="v1.0", path="src").startswith("1 commit.")
    assert repo("log", base="v1.0", search="inc0010001").startswith("1 commit.")
    assert repo("log", base="v1.1").startswith("0 commits.")
    assert "a.txt" in repo("diff", base="v1.0", head="v1.1")
    for bad in ("--all", "v9", "v1.0..v1.1"):
        assert "no branch, tag or commit" in repo.fails("log", base=bad) or "is not a branch" in repo.fails("log", base=bad)


def test_a_long_release_says_what_is_missing(repo):
    repo.git("tag", "v1.0")
    for n in range(12):
        repo.git("commit", "-q", "--allow-empty", "-m", f"Change {n}", "-m", "x" * 5000)
    out = repo("log", base="v1.0")
    assert out.startswith("12 commits. Only the newest") and "are missing" in out and len(out) <= server.MAX_TEXT
    assert "Change 11" in out and "Change 0\n" not in out


def test_release_agent_through_llmc(llm, repo, tmp_path):  # noqa: F811
    """It reads Git, also when the browser server is not running, and can change nothing there."""
    repo.git("tag", "v1.0")
    repo.write("a.txt", "two\n")
    repo.git("commit", "-qam", "Second")
    git = json.dumps([sys.executable, str(SERVER), "--repo", str(repo.path)])
    broken = json.dumps([sys.executable, "-c", "import nothing_like_this"])
    write_user(tmp_path, f'[mcp.git]\ncommand = {git}\ntrust = ["branches", "log"]\n[mcp.web]\ncommand = {broken}')
    for kind in ("agents", "skills"):
        shutil.copytree(SERVER.parent.parent / kind, tmp_path / ".llmc" / kind)
    script = [
        [("load_skill", {"name": "release"})],
        [("git_branches", {})],
        [("git_log", {"base": "v1.0"})],
        [("web_browser_navigate", {"url": "https://a.example"})],
        [("git_push", {"branch": "main", "remote": "origin"})],
        "done",
    ]
    (code, _, _), results = llm(*script, args=("ask", "go", "--agent", "release"))
    assert code == 0 and "Settle what is in the release" in results[0] and "v1.0" in results[1]
    assert "1 commit." in results[2] and "web did not start" in results[3] and "may not use it" in results[4]
