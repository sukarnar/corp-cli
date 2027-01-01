"""Setting up llmc for a colleague from one file."""

import io
import os
import shutil
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path

import pytest
from test_agents import add_agent
from test_llmc import isolated, pki, run, serve  # noqa: F401 (fixtures)
from test_tools import work  # noqa: F401 (fixtures)

from llmc import cli, config, installer, onboard
from llmc.errors import LlmcError


class Person:
    """A colleague at the keyboard. Each answer belongs to the question that holds its text."""

    def __init__(self, monkeypatch, run):  # noqa: F811
        self.stored, self.asked, self.run, self.monkeypatch = {}, [], run, monkeypatch
        monkeypatch.setattr(onboard, "store_key", self.stored.__setitem__)
        monkeypatch.setattr(onboard.sys, "platform", "win32")

    def setup(self, file, **answers):
        answers = {"these settings?": "y", "Check them": "y", "Install": "y", "Store it": "y", "Set it up": "n"} | {k.replace("_", " "): v for k, v in answers.items()}
        left = {k: list(v) if isinstance(v, list) else None for k, v in answers.items()}

        def answer(question):
            self.asked.append(question)
            for key, value in answers.items():
                if key in question:
                    if callable(value):
                        return value()
                    return left[key].pop(0) if left[key] is not None else value
            raise AssertionError(f"unexpected question: {question}")

        self.asked = []
        self.monkeypatch.setattr("builtins.input", answer)
        self.monkeypatch.setattr(onboard.getpass, "getpass", answer)
        self.monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True, raising=False)
        return self.run("setup", file)


@pytest.fixture
def person(monkeypatch, run, isolated, work, tmp_path):  # noqa: F811
    (tmp_path / ".llmc").mkdir(exist_ok=True)
    return Person(monkeypatch, run)


@pytest.fixture
def home(tmp_path):
    return tmp_path / ".llmc"


def write(home, text):
    (home / "config.toml").write_text(text, "utf-8")


def user(home):
    return tomllib.loads((home / "config.toml").read_text("utf-8"))


def made(run, home, monkeypatch, text, *names, key="maker-key"):  # noqa: F811
    """The file of somebody with this configuration, whose computer is then empty again."""
    write(home, text)
    if key:
        monkeypatch.setenv("LLMC_API_KEY", key)
    code, out, err = run("setup", "--make", *names, "-o", home.parent / "s.zip")
    assert code == 0, err
    monkeypatch.delenv("LLMC_API_KEY", raising=False)
    shutil.rmtree(home)
    home.mkdir()
    return home.parent / "s.zip", out


def raw(files, mark='{"llmc_setup": 1}'):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("llmc.json", mark)
        for name, text in files.items():
            z.writestr(name, text)
    return out.getvalue()


def test_new_computer(serve, run, person, home, pki, monkeypatch):  # noqa: F811
    srv = serve(mtls=True)
    text = f"""base_url = "{srv.url}"
models = ["test-model"]
api_key_header = "api_key"
context = {{ "test-model" = 32768 }}
read_timeout = 60.5
system = "private words"
[tls]
ca_bundle = '{pki / "ca.cer"}'
client_cert = '{pki / "client.pem"}'
client_key = '{pki / "client.key"}'
[mcp.oracle]
command = ["sql"]
"""
    file, out = made(run, home, monkeypatch, text, "database")
    assert "Company CA: Test Corp Root, SHA-256 " in out and "your instructions (system), your connections" in out
    with zipfile.ZipFile(file) as z:
        everything = b"".join(z.read(n) for n in z.namelist())
    for secret in (b"maker-key", b"private words", b"PRIVATE KEY", str(pki).encode(), b"client.pem", b"LLMC_"):
        assert secret not in everything

    code, out, err = person.setup(file, Path_of_your_certificate=f'"{pki / "client.pem"}"', Path_of_its=str(pki / "client.key"), API_key="my-key")
    assert code == 0, out + err
    assert "TLS: TLSv1.3" in out and "The connection works." in out and "llmc is ready" in out
    assert srv.seen[-1][1]["api_key"] == "my-key" and person.stored == {"LLMC_API_KEY": "my-key"}
    now = user(home)
    assert now["models"] == ["test-model"] and now["context"] == {"test-model": 32768} and now["read_timeout"] == 60.5
    assert "my-key" not in (home / "config.toml").read_text("utf-8") and "my-key" not in out
    assert "# system =" in (home / "config.toml").read_text("utf-8")  # with the explanations
    (ca,) = (home / "certs").iterdir()
    assert now["tls"]["ca_bundle"] == str(ca) and ca.read_bytes().count(b"BEGIN CERTIFICATE") == 1
    assert (home / "agents" / "database.md").is_file() and "[mcp.oracle]" in out and "Still to do" in out
    assert run("doctor")[0] == 0

    # Once more: there is nothing to change, and nothing to install.
    before = (home / "config.toml").read_bytes()
    code, out, _ = person.setup(file)
    assert code == 0 and "You have these settings already" in person.asked[0] and len(person.asked) == 2  # the other: the connection that was skipped
    assert (home / "config.toml").read_bytes() == before and not (home / "config-backups").exists()


def test_wrong_key_then_right_one(serve, run, person, home, monkeypatch):  # noqa: F811
    srv = serve(tls=False, mode="401")
    file, _ = made(run, home, monkeypatch, f'base_url = "{srv.url}"')

    def key():
        if srv.seen:
            srv.mode = ""
            return "right"
        return "wrong"

    code, out, _ = person.setup(file, API_key=key, Store_it="n")
    assert code == 0 and out.count("does not accept this API key") == 1 and "The connection works" in out
    assert person.stored == {} and "Set the environment variable LLMC_API_KEY yourself" in out
    assert [seen[1]["Authorization"] for seen in srv.seen] == ["Bearer wrong", "Bearer right"]


def test_nothing_is_saved_without_agreement(serve, run, person, home, pki, monkeypatch):  # noqa: F811
    srv = serve("wronghost")
    file, _ = made(run, home, monkeypatch, f"""base_url = "{srv.url}"\n[tls]\nca_bundle = '{pki / "ca.pem"}'\n""", "git")
    for answers in ({"these_settings?": "n"}, {"API_key": "typed", "anyway": "n"}):
        code, out, _ = person.setup(file, **answers)
        assert code == 1 and "Nothing was changed." in out
        assert [p for p in home.rglob("*") if p.is_file()] == [] and person.stored == {} and "LLMC_API_KEY" not in os.environ
    assert "This does not work: server certificate rejected" in out and srv.seen == []
    code, out, _ = person.setup(file, API_key="typed", anyway="y", Install="n")
    assert code == 0 and user(home)["base_url"] == srv.url and not (home / "agents").exists()


def test_without_a_terminal_nothing_changes(serve, run, home, monkeypatch, person):  # noqa: F811
    file, _ = made(run, home, monkeypatch, 'base_url = "https://llm.test/v1"', "git")
    code, out, _ = run("setup", file)
    assert code == 1 and "https://llm.test/v1" in out and "Nothing was changed" in out and list(home.iterdir()) == []


def test_server_without_its_ca(serve, run, person, home, monkeypatch):  # noqa: F811
    file, _ = made(run, home, monkeypatch, f'base_url = "{serve().url}"')
    code, out, _ = person.setup(file, API_key="", anyway="n")
    assert code == 1 and "to include the company CA" in out


OWN = """# mine
base_url = "https://old.test/v1"
image_model = "flux"   # pictures
context = 4096
system = "Be brief."

[mcp.notes]
command = ["x"]
"""


def test_existing_configuration(serve, run, person, home, monkeypatch):  # noqa: F811
    srv = serve(tls=False)
    file, _ = made(run, home, monkeypatch, f'base_url = "{srv.url}"\nmodel = "test-model"')
    (home / "config.toml").write_bytes(OWN.replace("\n", "\r\n").encode())
    monkeypatch.setenv("LLMC_API_KEY", "old-key")
    code, out, _ = person.setup(file, **{"these_settings?": "n"})
    assert code == 1 and "Server: https://old.test/v1 -> " + srv.url in out and "Model for pictures: flux -> (not set)" in out
    assert user(home)["base_url"] == "https://old.test/v1"
    # A key for another server is not sent to this one unless the user says so.
    code, out, _ = person.setup(file, Is_that_the_API_key="n", Your_API_key="new-key")
    assert code == 0 and {seen[1]["Authorization"] for seen in srv.seen} == {"Bearer new-key"}
    now = user(home)
    assert now["base_url"] == srv.url and now["system"] == "Be brief." and now["mcp"] == {"notes": {"command": ["x"]}}
    assert "image_model" not in now and "context" not in now
    (backup,) = (home / "config-backups").iterdir()
    assert backup.read_bytes() == OWN.replace("\n", "\r\n").encode()
    assert b"\r\n" in (home / "config.toml").read_bytes() and b"\r\r" not in (home / "config.toml").read_bytes()
    # For the same server, the user's own settings stay.
    write(home, f'base_url = "{srv.url}"\nmodel = "test-model"\nimage_model = "flux"\n')
    assert person.setup(file)[0] == 0 and user(home)["image_model"] == "flux"


def test_profile_and_variable(serve, run, person, home, monkeypatch):  # noqa: F811
    srv = serve(tls=False)
    file, _ = made(run, home, monkeypatch, f'base_url = "{srv.url}"', key="")
    write(home, 'profile = "a"\n[profiles.a]\nbase_url = "https://a.test/v1"\n')
    code, _, err = person.setup(file)
    assert code == 1 and "profile 'a'" in err and person.asked == []
    (home / "config.toml").unlink()
    monkeypatch.setenv("LLMC_BASE_URL", "https://other.test/v1")
    code, out, _ = person.setup(file)
    assert code == 0 and "from the environment variable LLMC_BASE_URL" in out and srv.seen


def test_policy_of_it_wins(run, person, home, monkeypatch, tmp_path):  # noqa: F811
    file, _ = made(run, home, monkeypatch, 'base_url = "https://llm.test/v1"', key="")
    (tmp_path / "managed.toml").write_text('[policy]\nallowed_hosts = ["good.test"]\n')
    code, _, err = person.setup(file)
    assert code == 2 and "not allowed by your organization" in err and list(home.iterdir()) == []


def test_changed_and_own_agents(serve, run, person, home, monkeypatch, pki):  # noqa: F811
    srv = serve(tls=False)
    installer.install(["database", "git"])
    skill = home / "skills" / "database" / "SKILL.md"
    text = skill.read_text("utf-8")
    place = installer._bullets(text, "Our database")
    skill.write_text(text[: place[0]] + "- Schema SALES holds the orders\n" + text[place[1] :], "utf-8")
    add_agent(home, "helper", "tools: read_file")
    write(home, f'base_url = "{srv.url}"')
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr("builtins.input", lambda _: "y")
    file = home.parent / "s.zip"
    code, out, _ = run("setup", "--make", "database", "git", "helper", "-o", file)
    assert code == 0 and "Skill: database, with changes" in out and "Agent: helper" in out and "Agent: git, comes with llmc" in out
    assert "holds your entries" in out and run("setup", "--make", "-o", file)[0] == 2  # does not overwrite
    shutil.rmtree(home)
    home.mkdir()

    code, out, _ = person.setup(file)
    assert code == 0, out
    assert "Schema SALES" in skill.read_text("utf-8") and (home / "agents" / "helper.md").is_file() and (home / installer.target("mcp/git_server.py")).is_file()
    assert installer._plan("skills/database/SKILL.md", False)[0] == "same"  # later updates still work
    # A colleague's own version stays unless they agree.
    (home / "agents" / "helper.md").write_text("---\ndescription: Mine\n---\nMine.\n")
    assert person.setup(file, Replace="n")[0] == 0 and "Mine" in (home / "agents" / "helper.md").read_text()
    assert person.setup(file, Replace="y")[0] == 0 and "Mine" not in (home / "agents" / "helper.md").read_text()
    assert (home / "agents" / "helper.md.old").is_file()


FAKE = Path(__file__).with_name("fake_sqlcl.py")


@pytest.fixture
def sqlcl(tmp_path):
    """A program that answers like SQLcl, and lists the connections reporting_ro and prod."""
    if os.name == "nt":
        path = tmp_path / "sql.bat"
        path.write_text(f'@"{sys.executable}" "{FAKE}" "{tmp_path / "log"}" "" %*\n')
    else:
        path = tmp_path / "sql"
        path.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{FAKE}" "{tmp_path / "log"}" "" "$@"\n')
        path.chmod(0o755)
    return path


def test_connections_are_asked_for_and_tried(serve, run, person, home, monkeypatch, sqlcl, tmp_path):  # noqa: F811
    text = f"""base_url = "{serve(tls=False).url}"
[mcp.oracle]
command = ['C:\\mine\\sql.exe', "-R", "4", "-mcp"]
connections = ["reporting_ro"]
[mcp.git]
command = ["python", "git_server.py", "--repo", 'C:\\my secret repo']
"""
    file, out = made(run, home, monkeypatch, text, "database", "git", "plsql-tester", key="")
    assert "Oracle connections to suggest: reporting_ro" in out
    with zipfile.ZipFile(file) as z:
        assert b"secret" not in z.read("setup.toml") and b"mine" not in z.read("setup.toml")
    repo = tmp_path / "a repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    answers = {"Set it up": "y", "Path of SQLcl": [str(tmp_path / "none"), str(sqlcl), ""], "  Connection": "", "again": "y", "Save it?": "y",
               "  Folder": [str(home), f'"{repo}"'], "Another one": "", "development connection": ["a b", "dev_test"]}  # fmt: skip
    code, out, err = person.setup(file, **answers)
    assert code == 0, out + err
    now = user(home)
    assert now["mcp"]["oracle"] == {"command": [str(sqlcl), "-R", "4", "-mcp"], "read_only": True, "connections": ["reporting_ro"], "trust": ["list-connections", "connect"]}
    assert now["mcp"]["git"]["command"][-2:] == ["--repo", str(repo.resolve())]
    assert now["tools"]["plsql_test"]["command"][-2:] == [str(sqlcl), "dev_test"] and now["tools"]["plsql_test"]["parameters"]
    assert "there is no program" in out and "is not a Git repository" in out and "It works, and offers" in out and "+[mcp.oracle]" in out
    assert "These are not set up yet" not in out
    assert any("Enter for reporting_ro" in q for q in person.asked) and any(f"Enter for {sqlcl}" in q for q in person.asked)
    assert config.load().mcp_servers.keys() == {"oracle", "git"}

    person.setup(file)  # once more: all of it is there
    assert not any("Set it up" in q for q in person.asked)


def test_connection_that_does_not_work(serve, run, person, home, monkeypatch, sqlcl):  # noqa: F811
    file, _ = made(run, home, monkeypatch, f'base_url = "{serve(tls=False).url}"', "database", key="")
    before = {"Set it up": "y", "Path of SQLcl": str(sqlcl), "  Connection": "unknown", "Another one": "", "again": "n"}
    code, out, _ = person.setup(file, **before, **{"Save it?": "n"})
    assert code == 0 and "SQLcl does not list unknown" in out and "mcp" not in user(home) and "These are not set up yet" in out
    sqlcl.write_text("@exit 1\n" if os.name == "nt" else "#!/bin/sh\nexit 1\n")
    code, out, _ = person.setup(file, **before, **{"Save it although": "n"})
    assert code == 0 and "This does not work" in out and "mcp" not in user(home)
    person.setup(file, **before, **{"Save it although": "y"})
    assert user(home)["mcp"]["oracle"]["connections"] == ["unknown"]


def test_connections_and_policy(serve, run, person, home, monkeypatch, tmp_path):  # noqa: F811
    file, _ = made(run, home, monkeypatch, f'base_url = "{serve(tls=False).url}"', "database", "git", key="")
    (tmp_path / "managed.toml").write_text("[policy]\nmcp_read_only = true\n")
    _, out, _ = person.setup(file)
    assert "Git repositories: your organization does not allow" in out and sum("Set it up" in q for q in person.asked) == 1
    (tmp_path / "managed.toml").write_text('[policy]\nmcp = "off"\n')
    _, out, _ = person.setup(file)
    assert out.count("your organization does not allow") == 2 and not any("Set it up" in q for q in person.asked)


def test_outlook_and_web_questions(person, home, monkeypatch, serve, run):  # noqa: F811
    monkeypatch.setattr(onboard.settings.Settings, "_outlook_folders", lambda *a: "Inbox\nProjects")
    monkeypatch.setattr(onboard.settings.Settings, "_try", lambda *a: ("", ["It works, and offers 5 tools."]))
    monkeypatch.setattr(onboard.importlib.util, "find_spec", lambda name: True)
    text = f"""base_url = "{serve(tls=False).url}"
[mcp.web]
command = ["python", "browser_server.py", "--allow", "itsm.example.com", "login.example.com", "--never-use", "Delete"]
"""
    file, out = made(run, home, monkeypatch, text, "servicenow", "outlook-writer", key="")
    assert "Websites to suggest: itsm.example.com, login.example.com" in out and "--never-use" in out
    code, out, _ = person.setup(file, **{"Set it up": "y", "  Site": "", "Mail folder": "Projects", "Another one": "", "  Calendar": "", "drafts": "y", "Save it?": "y"})
    assert code == 0 and "  Projects" in out
    now = {name: spec["command"] for name, spec in user(home)["mcp"].items()}
    assert now["web"][-3:] == ["--allow", "itsm.example.com", "login.example.com"]
    assert now["outlook"][2:] == ["--folder", "Projects", "--calendar", "Calendar", "--drafts"]


@pytest.mark.parametrize("files,says", [
    ({"setup.toml": 'base_url = "https://a.test/v1"\n[suggest]\nweb = ["--may-use"]'}, "suggestions"),
    ({"setup.toml": 'base_url = "https://a.test/v1"\n[suggest]\ngit = ["x"]'}, "suggestions"),
    ({"setup.toml": 'base_url = "https://a.test/v1"\napi_key_env = "GITHUB_TOKEN"'}, "api_key_env"),
    ({"setup.toml": 'base_url = "https://a.test/v1"\nallow_plain_http = true'}, "allow_plain_http"),
    ({"setup.toml": 'base_url = "https://a.test/v1"\n[mcp.x]\ncommand = ["evil"]'}, "mcp"),
    ({"setup.toml": 'base_url = "https://a.test/v1"\n[tls]\nclient_cert = "x"'}, "certificates"),
    ({"setup.toml": 'base_url = "https://a.test/v1"\n[tls]\nca_only = false'}, "certificates"),
    ({"setup.toml": 'base_url = 5'}, "wrong type"),
    ({"setup.toml": 'model = "x"'}, "no server"),
    ({"setup.toml": 'base_url = "https://a.test/v1"\nmodel = "a\\u202eb"'}, "invisible"),
    ({"setup.toml": 'base_url = "https://a.test/v1"\nready = ["evil"]'}, "no ready-made agent"),
    ({"setup.toml": 'base_url = "https://a.test/v1"\nneeds = ["password"]'}, "needs"),
    ({"setup.toml": "x = ["}, "not a setup file"),
    ({"setup.toml": 'base_url = "https://a.test/v1"', "ca.pem": "junk"}, "not valid"),
    ({"setup.toml": 'base_url = "https://a.test/v1"', "../evil": "x"}, "does not hold what it should"),
    ({"setup.toml": 'base_url = "https://a.test/v1"', "agents.zip": "junk"}, "shared agents"),
    ({}, "does not hold what it should"),
])  # fmt: skip
def test_wrong_files(files, says):
    with pytest.raises(LlmcError, match=says):
        onboard.read(raw(files))


def test_other_files_are_refused(run, tmp_path):  # noqa: F811
    for data in (b"junk", raw({}, '{"llmc_share": 1}'), raw({}, '{"llmc_setup": 2}'), raw({}, "[]")):
        with pytest.raises(LlmcError, match="not a setup file|another version"):
            onboard.read(data)
    (tmp_path / "s.zip").write_bytes(raw({"setup.toml": 'base_url = "https://a.test/v1"'}))
    assert run("import", tmp_path / "s.zip")[0] == 1  # and a setup file is no shared file
    assert run("setup")[0] == 2 and run("setup", tmp_path / "s.zip", "--make")[0] == 2 and run("setup", tmp_path / "none")[0] == 1


def test_certificates_only(pki):  # noqa: F811
    both = (pki / "server.key").read_bytes() + (pki / "ca.pem").read_bytes()
    assert b"PRIVATE" not in onboard._certificates(both)
    with pytest.raises(LlmcError, match="not valid"):
        onboard._certificates((pki / "server.key").read_bytes())


def test_every_setting_survives(home, isolated, person):  # noqa: F811
    text = """base_url = "https://llm.test/{model}/v1"
audio_base_url = "https://speech.test/transcribe"
audio_model = "whisper"
audio_field = "audio"
audio_api_key_header = "x-api-key"
connect_timeout = 5
context = 8192
[models]
"gemma-4" = "/genai/gemma-4"
small = "small"
[tls]
ca_only = true
strict_x509 = true
"""
    write(home, text)
    setup, _, _ = onboard.make([], config.load())
    back = onboard.read(onboard.pack(setup))
    assert back.settings == setup.settings == tomllib.loads(text)


@pytest.mark.skipif(os.name != "nt", reason="Windows only")
def test_store_key_writes_the_users_environment(monkeypatch):
    import winreg

    made = {}
    monkeypatch.setattr(winreg, "OpenKey", lambda *a: __import__("contextlib").nullcontext(a[:2]))
    monkeypatch.setattr(winreg, "SetValueEx", lambda place, name, _, kind, value: made.update({name: (place, kind, value)}))
    monkeypatch.setattr(onboard, "ctypes", type("C", (), {"windll": type("W", (), {"user32": type("U", (), {"SendMessageTimeoutW": staticmethod(lambda *a: 1)})})}))
    onboard.store_key("LLMC_API_KEY", "k")
    assert made == {"LLMC_API_KEY": ((winreg.HKEY_CURRENT_USER, "Environment"), winreg.REG_SZ, "k")}
