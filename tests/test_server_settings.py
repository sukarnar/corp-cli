"""The Settings page: server address, certificates and models."""

import tomllib

import pytest
from test_llmc import isolated, pki, run, serve  # noqa: F401
from test_schedule import page, ready, tasks, write_agent  # noqa: F401
from test_settings import ask, check, show, store
from test_tools import llm, work  # noqa: F401

from llmc import agents, config, gui, skills
from llmc.settings import edit


def groups(page):  # noqa: F811
    return {g["kind"]: g for g in show(page)["groups"]}


def change(page, kind, **new):  # noqa: F811
    """What the form sends: all its values, some of them changed."""
    old = groups(page)[kind]["values"]
    return {k: "\n".join(v) if isinstance(v, list) else v for k, v in (old | new).items()}


def test_address_and_certificate(page, ready, serve, pki):  # noqa: F811
    srv, path = serve(), ready / "config.toml"
    before, session = path.read_text("utf-8"), page.server.session
    server = groups(page)["server"]
    assert server["values"]["base_url"] == session.cfg.base_url and server["editable"] and "No API key" in server["notes"][0]

    # Without the certificate it does not work, and nothing is changed by the check
    found = check(page, change(page, "server", base_url=srv.url), kind="server")[1]
    assert "certificate" in found["problem"] and found["works"] == [] and path.read_text("utf-8") == before
    ask(page, "save", id=found["id"])
    assert session.cfg.base_url == srv.url

    old = session.client
    found = store(page, change(page, "certificates", ca_bundle=f'"{pki / "ca.pem"}"', ca_only=True), kind="certificates")
    assert found["problem"] == "" and found["works"] and ["Models", "test-model"] in found["lines"]
    assert "'m' is not on this server. Choose another one" in found["notes"][0]
    assert any(name == "TLS" and "verified" in text for name, text in found["lines"])
    data = tomllib.loads(path.read_text("utf-8"))
    assert data["tls"] == {"ca_bundle": str(pki / "ca.pem"), "ca_only": True} and data["tools"]["look"]["ask"] is False
    assert session.client is not old and session.client.models() == ["test-model"]  # without a restart
    assert session.planner.cfg is session.cfg and session.cfg.ca_only


def test_what_cannot_work_is_refused(page, ready, pki):  # noqa: F811
    before = (ready / "config.toml").read_bytes()
    for kind, values, text in (
        ("server", {"base_url": "http://llm.example.com/v1"}, "unencrypted"),
        ("server", {"base_url": ""}, "address"),
        ("server", {"base_url": "https://a/v1\nhttps://b/v1"}, "one line"),
        ("server", {"api_key_env": "sk-123-456"}, "not the name of a variable"),
        ("models", {"models": "a = b\na = c"}, "each line"),
        ("models", {"models": "model = c"}, "is a setting"),
    ):
        status, found = check(page, change(page, kind, **values), kind=kind)
        assert status != 200 and text in found["error"], (values, found)
    assert (ready / "config.toml").read_bytes() == before


def test_certificates_are_loaded_even_for_plain_http(page, pki):  # noqa: F811
    status, found = check(page, change(page, "certificates", ca_bundle=str(pki / "no.pem")), kind="certificates")
    assert status != 200 and "cannot read CA bundle" in found["error"]
    found = check(page, change(page, "certificates", ca_bundle=str(pki / "ca.pem")), kind="certificates")[1]
    assert found["problem"] == "" and "not used" in found["notes"][0]


def test_policy_still_applies(page, ready, tmp_path):  # noqa: F811
    (tmp_path / "managed.toml").write_text('[policy]\nallowed_hosts = ["127.0.0.1"]\nmcp = "off"\n')
    status, found = check(page, change(page, "server", base_url="https://other.example/v1"), kind="server")
    assert status != 200 and "not allowed by your organization" in found["error"]
    # The server can be changed although connections cannot
    page.server.session.cfg.mcp = "off"
    assert store(page, change(page, "models", image_model="flux"), kind="models")["problem"] == ""
    assert page.server.session.image_model == "flux"


def test_models(page, ready):  # noqa: F811
    session, path = page.server.session, ready / "config.toml"
    found = store(page, change(page, "models", models="gemma = /genai/gemma\nother", model="gemma"), kind="models")
    data = tomllib.loads(path.read_text("utf-8"))
    assert data["models"] == {"gemma": "/genai/gemma", "other": "other"} and data["model"] == "gemma"
    assert session.model == "gemma" and session.client.real_name("gemma") == "/genai/gemma"
    assert groups(page)["models"]["values"]["models"] == ["gemma = /genai/gemma", "other"]
    found = store(page, change(page, "models", models="", model="", audio_base_url="http://127.0.0.1:9/transcribe"), kind="models")
    assert any("speech server was not tried" in n for n in found["notes"])
    data = tomllib.loads(path.read_text("utf-8"))
    assert "models" not in data and "model" not in data
    assert ask(page, "models")[1]["text"]


def test_an_agent_keeps_its_own_model(page, ready):  # noqa: F811
    (ready / "agents" / "own.md").write_text("---\ndescription: d\ntools: read_file\nmodel: special\n---\nx\n")
    page.post("/api/agent", {"action": "reload"})
    session = page.server.session
    session.refresh()
    session.change({"agent": "own"})
    store(page, change(page, "models", model="n"), kind="models")
    assert session.model == "special" and session.cfg.model == "n"


def test_variables_and_options_win(ready, monkeypatch, work):  # noqa: F811
    monkeypatch.setenv("LLMC_MODEL", "from-variable")
    cfg = config.load({"base_url": config.load().base_url, "ca_only": None})
    session = gui.Session(cfg, skills.discover()[0], (), {}, agents.discover()[0])
    shown = {g["kind"]: g for g in session.settings.act({"action": "show"})["groups"]}
    assert shown["models"]["values"]["model"] == "m" and "LLMC_MODEL" in shown["models"]["over"]["model"]
    values = shown["models"]["values"] | {"models": "", "model": "x"}
    stamp = session.settings.act({"action": "show"})["stamp"]
    found = session.settings.act({"action": "check", "kind": "models", "values": values, "stamp": stamp})
    assert any("no effect" in n and "LLMC_MODEL" in n for n in found["notes"])


def test_profile(ready, work):  # noqa: F811
    path = ready / "config.toml"
    url = config.load().base_url
    path.write_text(path.read_text("utf-8") + f'\n[profiles.gpu]\nbase_url = "{url}"\nmodel = "big"\n', "utf-8")
    session = gui.Session(config.load(None, "gpu"), skills.discover()[0], (), {}, agents.discover()[0])
    shown = session.settings.act({"action": "show"})
    values = {g["kind"]: g for g in shown["groups"]}["models"]["values"] | {"models": "", "model": "bigger"}
    found = session.settings.act({"action": "check", "kind": "models", "values": values, "stamp": shown["stamp"]})
    session.settings.act({"action": "save", "id": found["id"]})
    data = tomllib.loads(path.read_text("utf-8"))
    assert data["model"] == "m" and data["profiles"]["gpu"]["model"] == "bigger" and session.model == "bigger"


def test_key_password_is_not_asked_for(page, pki, monkeypatch):  # noqa: F811
    monkeypatch.setattr("getpass.getpass", lambda *_: pytest.fail("asked at the terminal"))
    monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
    store(page, change(page, "certificates", ca_bundle=str(pki / "ca.pem")), kind="certificates")
    values = change(page, "certificates", client_cert=str(pki / "client.pem"), client_key=str(pki / "client-enc.key"))
    session = page.server.session
    monkeypatch.setattr(session.cfg, "given", {"base_url": "https://127.0.0.1:9/v1"})
    status, found = check(page, values, kind="certificates")
    assert status != 200 and "needs a password" in found["error"]
    monkeypatch.setenv("LLMC_KEY_PASSWORD", "s3cret")
    assert "nothing is listening" in check(page, values, kind="certificates")[1]["problem"]


def test_restart_reads_everything(page, ready):  # noqa: F811
    path = ready / "config.toml"
    path.write_text(path.read_text("utf-8").replace('model = "m"', 'model = "z"'), "utf-8")
    assert groups(page)["models"]["stale"]
    assert ask(page, "restart")[0] == 200
    assert not groups(page)["models"]["stale"] and page.server.session.model == "z"
    path.write_text("nonsense = 1\n" + path.read_text("utf-8"), "utf-8")
    shown = show(page)
    assert "nonsense" in shown["problem"] and shown["groups"] == []


# --- the text of the file ---


@pytest.mark.parametrize("text", [config.TEMPLATE, "", 'base_url = "x"', '[tls]\n[mcp.a]\ncommand = ["b"]\n', '[[x]]\na = 1\n'])
def test_edit_changes_only_what_it_should(text):
    changes = [((), "base_url", "https://x/v1"), (("tls",), "ca_bundle", "C:\\a b\\ca.pem"), (("tls",), "ca_only", True), ((), "models", ["a", "b"])]
    out = edit(text, changes)
    data = tomllib.loads(out)
    assert data["base_url"] == "https://x/v1" and data["models"] == ["a", "b"]
    assert data["tls"] == {"ca_bundle": "C:\\a b\\ca.pem", "ca_only": True}
    kept = [line for line in text.splitlines() if line.startswith("#")]
    assert [line for line in out.splitlines() if line.startswith("#")] == kept
    back = edit(out, [((), "models", None), (("tls",), "ca_bundle", None), (("tls",), "ca_only", None)])
    assert "models" not in tomllib.loads(back) and not tomllib.loads(back).get("tls")


def test_models_table_keeps_its_notes():
    text = 'base_url = "x"\n\n[models]\n# the big one\na = "1"\n"b.c" = "2"\n\n[tls]\nca_only = true\n'
    out = edit(text, [((), "models", {"a": "1", "b.c": "3", "d": "4"})])
    assert "# the big one\na = \"1\"\n\"b.c\" = \"3\"\nd = \"4\"\n" in out and "[tls]\nca_only = true" in out
    out = edit(text, [((), "models", {"b.c": "2", "a": "1"})])
    assert list(tomllib.loads(out)["models"]) == ["b.c", "a"]
    out = edit(text, [((), "models", ["x"])])
    assert tomllib.loads(out) == {"base_url": "x", "models": ["x"], "tls": {"ca_only": True}}
