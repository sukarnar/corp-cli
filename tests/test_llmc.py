"""End-to-end tests against a real TLS server using throwaway certificates."""

import base64
import datetime as dt
import email.policy
import io
import ipaddress
import json
import ssl
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization as ser
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import NameOID

from llmc import cli, config

PEM = ser.Encoding.PEM
PNG = b"\x89PNG\r\n\x1a\n..."


def make_cert(cn, issuer=None, ca=False, days=90, san=True):
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])
    now = dt.datetime.now(dt.timezone.utc)
    # Deliberately no key identifiers: many internal CAs omit them too.
    b = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(issuer[0].subject if issuer else name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=100))
        .not_valid_after(now + dt.timedelta(days=days))
        .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
    )
    if san:
        ip = x509.IPAddress(ipaddress.ip_address("127.0.0.1"))
        b = b.add_extension(x509.SubjectAlternativeName([ip]), critical=False)
    return b.sign(issuer[1] if issuer else key, hashes.SHA256()), key


def key_pem(key, password=None):
    enc = ser.BestAvailableEncryption(password) if password else ser.NoEncryption()
    return key.private_bytes(PEM, ser.PrivateFormat.PKCS8, enc)


@pytest.fixture(scope="session")
def pki(tmp_path_factory):
    d = tmp_path_factory.mktemp("pki")
    ca = make_cert("Test Corp Root", ca=True)
    other = make_cert("Other Root", ca=True)
    (d / "ca.pem").write_bytes(ca[0].public_bytes(PEM))
    (d / "ca.cer").write_bytes(ca[0].public_bytes(ser.Encoding.DER))
    (d / "other-ca.pem").write_bytes(other[0].public_bytes(PEM))
    for name, pair in {
        "server": make_cert("llm.test", ca),
        "expired": make_cert("llm.test", ca, days=-1),
        "wronghost": make_cert("elsewhere.test", ca, san=False),
        "client": make_cert("alice", ca),
        "rogue": make_cert("mallory", other),
    }.items():
        (d / f"{name}.pem").write_bytes(pair[0].public_bytes(PEM))
        (d / f"{name}.key").write_bytes(key_pem(pair[1]))
        if name == "client":
            (d / "client-enc.key").write_bytes(key_pem(pair[1], b"s3cret"))
            enc = ser.BestAvailableEncryption(b"s3cret")
            (d / "client.pfx").write_bytes(
                pkcs12.serialize_key_and_certificates(b"alice", pair[1], pair[0], [ca[0]], enc)
            )
    return d


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def reply(self, status, ctype, body, **headers):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in headers.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.server.seen.append((self.path, dict(self.headers), None))
        if self.server.mode == "401":
            return self.reply(401, "application/json", b'{"error":{"message":"bad key"}}')
        if self.server.mode == "redirect":
            return self.reply(302, "text/plain", b"", Location="https://evil.test/v1/models")
        if self.path.startswith("/files/"):
            return self.reply(200, "image/png", PNG)
        self.reply(200, "application/json", b'{"data":[{"id":"test-model"}]}')

    def do_POST(self):
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        if "/transcri" in self.path or self.path.endswith("/audio/transcriptions"):
            head = f"Content-Type: {self.headers['Content-Type']}\r\n\r\n".encode()
            form = email.message_from_bytes(head + raw, policy=email.policy.HTTP)
            parts = {p.get_param("name", header="content-disposition"): p for p in form.iter_parts()}
            self.server.seen.append((self.path, dict(self.headers), parts))
            if self.server.mode == "413":
                return self.reply(413, "text/plain", b"too big")
            if self.server.mode == "plain":
                return self.reply(200, "text/plain; charset=utf-8", "Grüße\n".encode())
            return self.reply(200, "application/json", json.dumps(self.server.item or {"text": " Grüße "}).encode())
        body = json.loads(raw)
        self.server.seen.append((self.path, dict(self.headers), body))
        if self.path.endswith("/images/generations"):
            if self.server.mode == "strict" and "response_format" in body:
                return self.reply(400, "application/json", b'{"error":"Unknown parameter: response_format"}')
            item = self.server.item or {"b64_json": base64.b64encode(PNG).decode()}
            data = {"data": [item] * body.get("n", 1)}
            return self.reply(200, "application/json", json.dumps(data).encode())
        if self.server.mode == "json":
            msg = {"choices": [{"message": {"content": "whole"}, "finish_reason": "stop"}]}
            return self.reply(200, "application/json", json.dumps(msg).encode())
        deltas = [{"reasoning": "hmm"}, {"content": "héllo "}, {"content": "world"}]
        out = b": keepalive\n\n"
        for delta in deltas:
            out += b"data: " + json.dumps({"choices": [{"delta": delta}]}).encode() + b"\n\n"
        if self.server.mode != "dropped":
            out += b"data: [DONE]\n\n"
        self.reply(200, "text/event-stream", out)


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, *a):
        pass  # rejected handshakes are expected here


@pytest.fixture
def serve(pki):
    servers = []

    def start(cert="server", mtls=False, tls=True, mode="", tls12=False):
        srv = Server(("127.0.0.1", 0), Handler)
        srv.mode, srv.seen, srv.item = mode, [], None
        if tls:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(pki / f"{cert}.pem", pki / f"{cert}.key")
            if tls12:
                ctx.maximum_version = ssl.TLSVersion.TLSv1_2
            if mtls:
                ctx.verify_mode = ssl.CERT_REQUIRED
                ctx.load_verify_locations(pki / "ca.pem")
            srv.socket = ctx.wrap_socket(
                srv.socket, server_side=True, do_handshake_on_connect=False
            )
        threading.Thread(target=srv.serve_forever, args=(0.02,), daemon=True).start()
        servers.append(srv)
        srv.url = f"http{'s' if tls else ''}://127.0.0.1:{srv.server_port}/v1"
        return srv

    yield start
    for s in servers:
        s.shutdown()
        s.server_close()


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    import os

    for name in list(os.environ):
        if name.startswith("LLMC_"):
            monkeypatch.delenv(name)
    monkeypatch.setattr(config, "managed_path", lambda: tmp_path / "managed.toml")
    monkeypatch.setattr(config.Path, "home", lambda: tmp_path)
    set_stdin(monkeypatch, b"")


def set_stdin(monkeypatch, data):
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(data), encoding="utf-8"))


@pytest.fixture
def run(capsys):
    def go(*args):
        code = cli.main([str(a) for a in args])
        out = capsys.readouterr()
        return code, out.out, out.err

    return go


# --- certificates -----------------------------------------------------------


@pytest.mark.parametrize("ca", ["ca.pem", "ca.cer"])
@pytest.mark.parametrize("only", [[], ["--ca-only"]])
def test_private_ca(serve, run, pki, ca, only):
    code, out, err = run("models", "--base-url", serve().url, "--ca", pki / ca, *only)
    assert (code, out.strip()) == (0, "test-model"), err


@pytest.mark.parametrize(
    "cert,ca,expect",
    [
        ("server", None, "issuer"),
        ("server", "other-ca.pem", "issuer"),
        ("expired", "ca.pem", "expired"),
        ("wronghost", "ca.pem", "mismatch"),
    ],
)
def test_bad_server_cert_is_rejected_before_sending(serve, run, pki, cert, ca, expect):
    srv = serve(cert)
    code, _, err = run("ask", "secret", "--base-url", srv.url, *(["--ca", pki / ca] if ca else []))
    assert code == 3 and expect in err.lower() and "hint:" in err
    assert srv.seen == []


@pytest.mark.parametrize("tls12", [False, True])
def test_mtls(serve, run, pki, tls12):
    srv = serve(mtls=True, tls12=tls12)
    base = ["models", "--base-url", srv.url, "--ca", pki / "ca.pem"]
    code, _, err = run(*base)
    assert code in (3, 4) and "--cert" in err
    code, _, err = run(*base, "--cert", pki / "rogue.pem", "--key", pki / "rogue.key")
    assert code in (3, 4)
    assert srv.seen == []
    code, _, err = run(*base, "--cert", pki / "client.pem", "--key", pki / "client.key")
    assert code == 0, err


@pytest.mark.parametrize("files", [("client.pem", "client-enc.key"), ("client.pfx",)])
def test_encrypted_client_key(serve, run, pki, monkeypatch, tmp_path, files):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "t"))
    (tmp_path / "t").mkdir()
    args = ["models", "--base-url", serve(mtls=True).url, "--ca", pki / "ca.pem"]
    args += ["--cert", pki / files[0]] + (["--key", pki / files[1]] if files[1:] else [])
    code, _, err = run(*args)
    assert code == 3 and "LLMC_KEY_PASSWORD" in err
    monkeypatch.setenv("LLMC_KEY_PASSWORD", "wrong")
    assert run(*args)[0] == 3
    monkeypatch.setenv("LLMC_KEY_PASSWORD", "s3cret")
    code, _, err = run(*args)
    assert code == 0, err
    assert list((tmp_path / "t").iterdir()) == []  # no key material left behind


def test_mismatched_key(serve, run, pki):
    args = ["--cert", pki / "client.pem", "--key", pki / "rogue.key"]
    code, _, err = run("models", "--base-url", serve().url, *args)
    assert code == 3 and "does not match" in err


def test_https_to_plain_http_port(serve, run):
    url = serve(tls=False).url.replace("http:", "https:")
    assert run("models", "--base-url", url)[0] in (3, 4)


def test_doctor(serve, run, pki):
    code, out, err = run("doctor", "--base-url", serve().url, "--ca", pki / "ca.pem")
    assert code == 0, err
    assert "issued by Test Corp Root" in out and "TLSv1.3" in out and "(89 days)" in out


# --- requests ---------------------------------------------------------------


def test_ask_streams_and_sends_key_and_inputs(serve, run, monkeypatch, tmp_path):
    srv = serve(tls=False)
    monkeypatch.setenv("LLMC_API_KEY", "k123")
    set_stdin(monkeypatch, "piped é".encode())
    (tmp_path / "a.txt").write_text("file body", encoding="utf-16")
    code, out, err = run("ask", "hi", "-f", tmp_path / "a.txt", "-s", "sys", "--base-url", srv.url)
    assert (code, out) == (0, "héllo world\n"), err
    assert "hmm" not in err
    path, headers, body = srv.seen[-1]
    assert path == "/v1/chat/completions" and headers["Authorization"] == "Bearer k123"
    assert body["model"] == "test-model" and body["messages"][0]["content"] == "sys"
    user = body["messages"][1]["content"]
    assert "hi" in user and "file body" in user and "piped é" in user


def test_non_streaming_server(serve, run):
    assert run("ask", "x", "--base-url", serve(tls=False, mode="json").url)[1] == "whole\n"


def test_dropped_stream_is_an_error(serve, run):
    code, _, err = run("ask", "x", "--base-url", serve(tls=False, mode="dropped").url)
    assert code == 4 and "before the reply was complete" in err


def test_auth_error(serve, run):
    code, _, err = run("models", "--base-url", serve(tls=False, mode="401").url)
    assert code == 5 and "bad key" in err


@pytest.mark.parametrize(
    "name,value", [("Authorization", "Bearer k1"), ("api_key", "k1"), ("api-key", "k1"), ("X-Api-Key", "k1")]
)
@pytest.mark.parametrize("how", ["flag", "env", "file"])
def test_api_key_header(serve, run, monkeypatch, tmp_path, name, value, how):
    srv = serve(tls=False)
    monkeypatch.setenv("LLMC_API_KEY", "k1")
    args = ["models", "--base-url", srv.url]
    if how == "flag":
        args += ["--api-key-header", name]
    elif how == "env":
        monkeypatch.setenv("LLMC_API_KEY_HEADER", name)
    else:
        write_user(tmp_path, f'api_key_header = "{name}"\n')
    assert run(*args)[0] == 0
    headers = srv.seen[-1][1]
    assert headers[name] == value
    assert [v for v in headers.values() if "k1" in v] == [value]


@pytest.mark.parametrize("name", ["", "a b", "x\r\nEvil: 1", "Host", "content-length"])
def test_bad_api_key_header(serve, run, name):
    srv = serve(tls=False)
    code, _, err = run("models", "--base-url", srv.url, "--api-key-header", name)
    assert code == 2 and "header name" in err and srv.seen == []


def test_auth_error_says_which_header_was_used(serve, run, monkeypatch):
    url = serve(tls=False, mode="401").url
    assert "Set the API key" in run("models", "--base-url", url)[2]
    monkeypatch.setenv("LLMC_API_KEY", "topsecret")
    err = run("models", "--base-url", url)[2]
    assert "Authorization header" in err and "--api-key-header" in err and "topsecret" not in err


def test_redirect_not_followed(serve, run):
    code, _, err = run("models", "--base-url", serve(tls=False, mode="redirect").url)
    assert code == 1 and "not followed" in err


def test_chat_keeps_history(serve, run, monkeypatch):
    srv = serve(tls=False)
    lines = iter(["one", "two", "/clear", "three", "/exit"])
    monkeypatch.setattr("builtins.input", lambda _="": next(lines))
    assert run("chat", "--base-url", srv.url)[0] == 0
    sent = [[m["content"] for m in body["messages"]] for _, _, body in srv.seen if body]
    assert sent == [["one"], ["one", "héllo world", "two"], ["three"]]


# --- configuration ----------------------------------------------------------


def write_user(tmp_path, text):
    (tmp_path / ".llmc").mkdir(exist_ok=True)
    (tmp_path / ".llmc" / "config.toml").write_text(text, encoding="utf-8")


def test_precedence(tmp_path, monkeypatch):
    (tmp_path / "managed.toml").write_text('model = "m"\nsystem = "s"\n[tls]\nca_bundle = "c.pem"\n')
    write_user(tmp_path, 'model = "u"\n[profiles.p]\nmodel = "p"\n')
    assert config.load().model == "u"
    assert config.load().ca_bundle == str(tmp_path / "c.pem")
    assert config.load(profile="p").model == "p" and config.load().system == "s"
    monkeypatch.setenv("LLMC_MODEL", "e")
    assert config.load(profile="p").model == "e"
    assert config.load({"model": "f"}).model == "f"


def test_models_list(tmp_path, run, serve):
    srv = serve(tls=False)
    text = f'base_url = "{srv.url}"\nmodels = ["test-model", "b"]\n'
    write_user(tmp_path, text)
    assert config.load().model == "test-model"
    assert run("models")[1].split() == ["test-model", "b"] and srv.seen == []
    assert run("models", "--all")[1].split() == ["test-model"]
    code, out, err = run("doctor")
    assert code == 1 and "'b' is not on" in err and "'test-model'" not in err
    write_user(tmp_path, text + 'model = "b"\n')
    assert config.load().model == "b"
    assert config.load({"model": "other"}).model == "other"  # choices, not a restriction


def test_address_per_model(tmp_path, run, serve):
    srv = serve(tls=False)
    base = srv.url.replace("/v1", "/{model}/v1")
    write_user(tmp_path, f'base_url = "{base}"\nmodels = ["test-model", "b"]\n')
    assert run("models")[1].split() == ["test-model", "b"] and srv.seen == []
    assert run("ask", "hi")[0] == 0
    assert run("ask", "hi", "-m", "b")[0] == 0
    assert [(p, b["model"]) for p, _, b in srv.seen] == [
        ("/test-model/v1/chat/completions", "test-model"),
        ("/b/v1/chat/completions", "b"),
    ]
    run("ask", "hi", "-m", "../x?y#z")  # stays one part of the path
    assert srv.seen[-1][0] == "/..%2Fx%3Fy%23z/v1/chat/completions"
    before = len(srv.seen)
    assert run("ask", "hi", "-m", "..")[0] == 2 and len(srv.seen) == before
    code, out, err = run("doctor")
    assert [p for p, _, _ in srv.seen[before:]] == ["/test-model/v1/models", "/b/v1/models"]
    assert code == 1 and "calls itself test-model" in out and "another name than b" in err


ALIASES = 'model = "q.5"\n[models]\ngemma = "/genai/test-model"\n"q.5" = "/genai/q"\n'


def test_alias_in_the_address(tmp_path, run, serve):
    srv = serve(tls=False)
    base = srv.url.replace("/v1", "/{model}/v1")
    write_user(tmp_path, f'base_url = "{base}"\n{ALIASES}')
    assert run("models")[1].split() == ["gemma", "q.5"]
    for args in ([], ["-m", "gemma"], ["-m", "/genai/test-model"]):
        assert run("ask", "hi", *args)[0] == 0
    gemma = ("/gemma/v1/chat/completions", "/genai/test-model")
    assert [(p, b["model"]) for p, _, b in srv.seen] == [
        ("/q.5/v1/chat/completions", "/genai/q"), gemma, gemma,
    ]  # fmt: skip
    code, out, err = run("doctor")
    assert code == 1 and "calls itself test-model" in out and "/genai/q" in err
    write_user(tmp_path, f'base_url = "{base}"\n[models]\ngemma = "test-model"\n')
    code, out, _ = run("doctor")
    assert code == 0 and "answers as test-model" in out


def test_aliases_belong_to_their_layer(tmp_path):
    write_user(
        tmp_path,
        f'{ALIASES}[profiles.list]\nmodels = ["gemma"]\n'
        '[profiles.server]\nbase_url = "https://other.test/v1"\n'
        '[profiles.table.models]\nx = "/genai/x"\n',
    )
    assert config.load().model_names == {"gemma": "/genai/test-model", "q.5": "/genai/q"}
    assert config.load(profile="list").model_names == {}
    assert config.load(profile="server").model_names == {}
    table = config.load(profile="table")
    assert (table.model, table.model_names) == ("x", {"x": "/genai/x"})


def test_alias_with_a_dot_needs_quotes(tmp_path, run):
    write_user(tmp_path, '[models]\nqwen-3.5 = "/genai/q"\n')
    code, _, err = run("models")
    assert code == 2 and "in quotes" in err


def test_address_per_model_needs_a_list(tmp_path, run, serve):
    base = serve(tls=False).url.replace("/v1", "/{model}/v1")
    code, _, err = run("ask", "hi", "--base-url", base)
    assert code == 2 and "models = " in err
    assert run("ask", "hi", "--base-url", base, "-m", "a")[0] == 0


@pytest.mark.parametrize(
    "url", ["https://{model}/v1", "https://{model}.corp.test/v1", "https://a.test/{name}/v1", "https://a.test/{/v1"]
)
def test_bad_placeholder_is_refused(run, url):
    code, _, err = run("ask", "x", "-m", "evil.test", "--base-url", url)
    assert code == 2 and "placeholder" in err


def test_models_list_belongs_to_its_layer_and_server(tmp_path):
    write_user(
        tmp_path,
        'model = "x"\nmodels = ["a", "x"]\n'
        '[profiles.list]\nmodels = ["c", "d"]\n'
        '[profiles.server]\nbase_url = "https://other.test/v1"\nmodel = "y"\n'
        '[profiles.model]\nmodel = "a"\n',
    )
    seen = {p: config.load(profile=p) for p in ("list", "server", "model")}
    assert (seen["list"].model, seen["list"].models) == ("c", ["c", "d"])
    assert (seen["server"].model, seen["server"].models) == ("y", [])
    assert (seen["model"].model, seen["model"].models) == ("a", ["a", "x"])


def test_new_cert_does_not_inherit_old_key(tmp_path):
    write_user(tmp_path, '[tls]\nclient_cert = "a.pem"\nclient_key = "a.key"\n')
    assert config.load({"client_cert": "b.pfx"}).client_key is None


@pytest.mark.parametrize(
    "text", ["modle = 'x'", "[tls]\nverify = false", "[policy]\nallowed_hosts = []", "model = 3", "models = 'a'", "models = [3]"]
)
def test_bad_config_is_rejected(tmp_path, run, text):
    write_user(tmp_path, text)
    assert run("models")[0] == 2


def test_policy_blocks_other_hosts(tmp_path, run, serve):
    (tmp_path / "managed.toml").write_text('[policy]\nallowed_hosts = ["llm.corp.example"]\n')
    srv = serve(tls=False)
    code, _, err = run("ask", "x", "--base-url", srv.url)
    assert code == 2 and "policy" in err and srv.seen == []


def test_remote_plain_http_refused(run):
    code, _, err = run("ask", "x", "--base-url", "http://llm.corp.example/v1")
    assert code == 2 and "unencrypted" in err


def test_config_init_is_valid_and_safe(run):
    assert run("config", "init")[0] == 0
    assert run("config", "show")[0] == 0
    assert run("config", "init")[0] == 2


# --- pictures ---------------------------------------------------------------


@pytest.mark.parametrize("mode", ["", "strict"])
def test_image(serve, run, pki, tmp_path, mode):
    srv = serve(mtls=True, mode=mode)
    certs = ["--ca", pki / "ca.pem", "--cert", pki / "client.pem", "--key", pki / "client.key"]
    file = tmp_path / "bike.png"
    args = ["image", "a red", "bicycle", "-m", "flux", "--size", "64x64", "-o", file, "--base-url", srv.url]
    code, out, err = run(*args, *certs)
    assert code == 0, err
    assert out.strip() == str(file) and file.read_bytes() == PNG and err == ""
    body = srv.seen[-1][2]
    assert (body["model"], body["prompt"], body["size"]) == ("flux", "a red bicycle", "64x64")
    assert ("response_format" in body) == (mode == "")

    asked = len(srv.seen)
    code, _, err = run(*args, *certs)
    assert code == 2 and "--replace" in err and len(srv.seen) == asked
    assert run(*args, *certs, "--replace")[0] == 0


def test_image_names(serve, run, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    base = ["image", "x", "-m", "flux", "--base-url", serve(tls=False).url]
    code, out, _ = run(*base, "-n", "2", "-o", "a.png")
    assert code == 0 and out.split() == ["a-1.png", "a-2.png"]
    code, out, _ = run(*base)
    assert code == 0 and out.startswith("image-") and out.strip().endswith(".png")
    code, _, err = run(*base, "-o", "b.jpg")
    assert code == 0 and "PNG" in err
    code, _, err = run(*base, "-o", "missing/b.png")
    assert code == 2 and "does not exist" in err


def test_image_by_address(serve, run, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LLMC_API_KEY", "k3y")
    srv, other = serve(tls=False), serve(tls=False)
    args = ["image", "x", "-m", "flux", "--base-url", srv.url, "-o", "a.png", "--replace"]
    here = srv.url.removesuffix("/v1")
    for url in ("/files/a b.png?sig=1", f"{here}/files/a%20b.png?sig=1"):
        srv.item = {"url": url}
        code, _, err = run(*args)
        assert code == 0, err
        assert srv.seen[-1][0] == "/files/a%20b.png?sig=1"
        assert (tmp_path / "a.png").read_bytes() == PNG
    srv.item = {"url": "data:image/png;base64," + base64.b64encode(PNG).decode()}
    assert run(*args)[0] == 0
    for url in (other.url + "/files/a.png", "https://evil.test/files/a.png"):
        srv.item = {"url": url}
        code, _, err = run(*args)
        assert code == 1 and "another server" in err and url in err
    assert other.seen == []


def test_image_bad_replies(serve, run, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    srv = serve(tls=False)
    args = ["image", "x", "-m", "flux", "--base-url", srv.url]
    for item in ({"b64_json": base64.b64encode(b"<html>").decode()}, {"other": 1}, {"url": 3}):
        srv.item = item
        code, _, err = run(*args)
        assert code == 1 and "error:" in err
    assert not list(tmp_path.glob("image-*"))


def test_image_uses_the_alias(serve, run, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    srv = serve(tls=False)
    url = srv.url.replace("/v1", "/{model}/v1")
    write_user(tmp_path, f'base_url = "{url}"\n[models]\nchat = "/genai/chat"\npics = "/genai/flux"\n')
    code, _, err = run("image", "x", "-m", "pics")
    assert code == 0, err
    assert srv.seen[-1][0] == "/pics/v1/images/generations" and srv.seen[-1][2]["model"] == "/genai/flux"


def test_image_model_from_the_configuration(serve, run, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    srv = serve(tls=False)
    code, _, err = run("image", "x", "--base-url", srv.url)
    assert code == 2 and "image_model" in err
    write_user(tmp_path, f'base_url = "{srv.url}"\nimage_model = "flux"\n')
    code, _, err = run("image", "x")
    assert code == 0, err
    assert srv.seen[-1][2]["model"] == "flux"
    assert run("image", "x", "-m", "other", "-o", "o.png")[0] == 0
    assert srv.seen[-1][2]["model"] == "other"
    assert config.load({"base_url": "https://other.test/v1"}).image_model is None


# --- recordings -------------------------------------------------------------

SOUND = bytes(range(256)) * 3 + b"\r\n--x\r\n"


@pytest.mark.parametrize("mode", ["", "plain"])
def test_transcribe(serve, run, pki, tmp_path, mode):
    srv = serve(mtls=True, mode=mode)
    certs = ["--ca", pki / "ca.pem", "--cert", pki / "client.pem", "--key", pki / "client.key"]
    file = tmp_path / "Besprechung für alle.mp3"
    file.write_bytes(SOUND)
    args = ["transcribe", file, "-m", "whisper", "--language", "de", "--base-url", srv.url, *certs]
    code, out, err = run(*args)
    assert (code, out, err) == (0, "Grüße\n", "")
    parts = srv.seen[-1][2]
    assert parts["file"].get_payload(decode=True) == SOUND
    assert "Besprechung f" in parts["file"]["content-disposition"]
    assert [parts[k].get_payload(decode=True) for k in ("model", "language")] == [b"whisper", b"de"]

    target = tmp_path / "out.txt"
    assert run(*args, "-o", target)[0] == 0
    assert target.read_text(encoding="utf-8") == "Grüße\n"
    asked = len(srv.seen)
    code, _, err = run(*args, "-o", target)
    assert code == 2 and "--replace" in err and len(srv.seen) == asked
    assert run(*args, "-o", target, "--replace")[0] == 0


def test_transcribe_with_an_alias_from_the_configuration(serve, run, tmp_path):
    srv = serve(tls=False)
    url = srv.url.replace("/v1", "/{model}/v1")
    write_user(
        tmp_path,
        f'base_url = "{url}"\naudio_model = "ears"\n[models]\nchat = "/genai/chat"\nears = "/genai/whisper"\n',
    )
    (tmp_path / "a.wav").write_bytes(SOUND)
    code, _, err = run("transcribe", tmp_path / "a.wav")
    assert code == 0, err
    path, _, parts = srv.seen[-1]
    assert path == "/ears/v1/audio/transcriptions"
    assert parts["model"].get_payload(decode=True) == b"/genai/whisper"


def test_transcribe_errors(serve, run, tmp_path):
    srv = serve(tls=False, mode="413")
    file = tmp_path / "a.wav"
    file.write_bytes(b"")
    base = ["transcribe", file, "--base-url", srv.url]
    code, _, err = run(*base)
    assert code == 2 and "audio_model" in err
    code, _, err = run(*base, "-m", "w")
    assert code == 2 and "empty" in err
    file.write_bytes(SOUND)
    code, _, err = run(*base, "-m", "w")
    assert code == 1 and "Split" in err
    srv.mode = ""
    for item in ({"other": 1}, {"text": None}, ["x"]):
        srv.item = item
        assert run(*base, "-m", "w")[0] == 1
    srv.item = {"text": " "}
    code, out, err = run(*base, "-m", "w")
    assert (code, out) == (1, "") and "no speech" in err
    assert run("transcribe", tmp_path / "none.wav", "-m", "w", "--base-url", srv.url)[0] == 1


def test_speech_on_another_server(serve, run, pki, tmp_path, monkeypatch):
    main, speech = serve(tls=False), serve(mtls=True)
    (tmp_path / "a.wav").write_bytes(SOUND)
    pem = {k: (pki / k).as_posix() for k in ("ca.pem", "client.pem", "client.key")}
    # Another host name than the main server's, so another key.
    write_user(
        tmp_path,
        f'base_url = "{main.url.replace("127.0.0.1", "localhost")}"\napi_key_header = "api_key"\n'
        f'audio_base_url = "{speech.url}/audio/transcriptions/"\naudio_model = "w"\n'
        '[models]\nchat = "/genai/chat"\nw = "/genai/whisper"\n'
        f'[tls]\nca_bundle = "{pem["ca.pem"]}"\nclient_cert = "{pem["client.pem"]}"\nclient_key = "{pem["client.key"]}"\n',
    )
    monkeypatch.setenv("LLMC_API_KEY", "main-key")
    code, _, err = run("transcribe", tmp_path / "a.wav")
    assert code == 0, err
    path, headers, parts = speech.seen[-1]
    assert path == "/v1/audio/transcriptions" and "main-key" not in str(headers)
    assert parts["model"].get_payload(decode=True) == b"/genai/whisper"
    monkeypatch.setenv("LLMC_AUDIO_API_KEY", "speech-key")
    assert run("transcribe", tmp_path / "a.wav")[0] == 0
    assert speech.seen[-1][1]["api_key"] == "speech-key"
    assert main.seen == []
    assert "LLMC_AUDIO_API_KEY" in run("config", "show")[1] + run("doctor")[1]
    # --base-url names the server for this command.
    assert run("transcribe", tmp_path / "a.wav", "--base-url", main.url)[0] == 0
    assert main.seen[-1][0] == "/v1/audio/transcriptions"


def test_speech_address_rules(tmp_path):
    base = {"base_url": "https://llm.corp.example/{model}/v1"}
    same = config.load(base | {"audio_base_url": "https://llm.corp.example/ears/v1"}).for_audio()
    assert (same.api_key_env, same.per_model) == ("LLMC_API_KEY", False)
    other = config.load(base | {"audio_base_url": "https://speech.corp.example/v1"})
    assert other.for_audio().api_key_env == "LLMC_AUDIO_API_KEY"
    assert other.key_names == {"LLMC_API_KEY", "LLMC_AUDIO_API_KEY"}
    chosen = config.load(base | {"audio_base_url": "https://s.example/v1", "audio_api_key_env": "LLMC_API_KEY"})
    assert chosen.for_audio().api_key_env == "LLMC_API_KEY"


@pytest.mark.parametrize("policy", ["", '[policy]\nallowed_hosts = ["127.0.0.1"]\n'])
def test_speech_address_is_checked(serve, run, tmp_path, policy):
    (tmp_path / "managed.toml").write_text(policy)
    scheme = "https" if policy else "http"
    write_user(tmp_path, f'audio_base_url = "{scheme}://speech.test/v1"\naudio_model = "w"\n')
    (tmp_path / "a.wav").write_bytes(SOUND)
    code, _, err = run("transcribe", tmp_path / "a.wav")
    assert code == 2 and ("policy" if policy else "unencrypted") in err


def test_speech_at_its_own_endpoint(serve, run, tmp_path):
    srv = serve(tls=False)
    (tmp_path / "a.wav").write_bytes(SOUND)
    here = srv.url.removesuffix("/v1")
    write_user(
        tmp_path,
        f'base_url = "{here}/{{model}}/v1"\naudio_base_url = "{here}/transcribe"\naudio_model = "w"\n'
        'audio_field = "audio"\n[models]\nchat = "/genai/chat"\nw = "/genai/whisper"\n',
    )
    for reply in ({"text": "hi"}, {"transcription": "hi"}, {"text": None, "transcript": "hi"}, "hi"):
        srv.item = reply
        code, out, err = run("transcribe", tmp_path / "a.wav")
        assert (code, out) == (0, "hi\n"), err
        path, _, parts = srv.seen[-1]
        assert path == "/transcribe" and parts["audio"].get_payload(decode=True) == SOUND
        assert parts["model"].get_payload(decode=True) == b"/genai/whisper"
    srv.item = {"result": "hi", "language": "en"}
    code, _, err = run("transcribe", tmp_path / "a.wav")
    assert code == 1 and "result, language" in err


@pytest.mark.parametrize(
    "given,used",
    [
        ("https://s.test/transcribe", "https://s.test/transcribe"),
        ("https://s.test/v1/transcribe/", "https://s.test/v1/transcribe"),
        ("https://s.test/asr", "https://s.test/asr"),
        ("https://s.test/w/v1", "https://s.test/w/v1/audio/transcriptions"),
        ("https://s.test/v1/audio/transcriptions", "https://s.test/v1/audio/transcriptions"),
        ("https://s.test", "https://s.test/audio/transcriptions"),
    ],
)
def test_speech_address_is_used_as_written(given, used):
    assert config.load({"audio_base_url": given}).for_audio().base_url == used


def test_setting_below_models_is_refused(tmp_path, run):
    write_user(tmp_path, '[models]\ng = "/genai/g"\naudio_base_url = "https://s.test/transcribe"\n')
    code, _, err = run("config", "show")
    assert code == 2 and "audio_base_url is a setting" in err and "above" in err
