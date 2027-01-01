"""Setting up llmc for a colleague from one file: "llmc setup".

Somebody whose llmc works makes the file with --make. It is a .zip with setup.toml (the server,
the models and the rules for certificates), ca.pem if the company has its own CA, and the chosen
agents and skills as share.py packs them. Keys, passwords and client certificates are never in it.

Nothing in such a file is trusted. It can hold only the settings listed here. It cannot name the
variable of the API key, because that could send another secret to its server, nor allow plain
http. What it would change is shown first, and nothing is saved before the user agrees. For the
connections that the agents need, it can only suggest names; the user enters or confirms them,
and each connection is tried before it is saved.
"""

from __future__ import annotations

import ctypes
import getpass
import hashlib
import importlib.util
import json
import os
import re
import shutil
import ssl
import sys
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

from . import agents as crews, config, doctor, installer, settings, share
from .client import Client
from .editor import stamp
from .errors import AuthError, ConfigError, LlmcError, TLSError
from .store import _write
from .text import clean, read_text

KIND, VERSION = "llmc_setup", 1
SETTINGS, CA, AGENTS = "setup.toml", "ca.pem", "agents.zip"
SERVER = (
    "base_url", "model", "models", "image_model", "audio_model", "audio_base_url", "audio_field",
    "audio_api_key_header", "api_key_header", "context", "connect_timeout", "read_timeout",
)  # fmt: skip
TLS = ("ca_only", "strict_x509")
NEEDS = ("api_key", "audio_key", "client_cert")
LABELS = {
    "base_url": "Server", "model": "Model at the start", "models": "Models", "image_model": "Model for pictures",
    "audio_model": "Model for speech", "audio_base_url": "Speech server", "api_key_header": "Header for the API key",
    "ca_bundle": "Company CA", "ca_only": "Trust only the company CA", "context": "Context size",
    "client_cert": "Your client certificate", "client_key": "Its private key",
}  # fmt: skip
DEFAULTS = vars(config.Config())
# What a file may suggest for a connection: its field in the settings, and what to call it.
SUGGESTED = {"web": ("sites", "Websites"), "oracle": ("connections", "Oracle connections")}
SQLCL = (r"C:\sqlcl\bin\sql.exe", r"%ProgramFiles%\sqlcl\bin\sql.exe", r"%USERPROFILE%\sqlcl\bin\sql.exe", r"C:\oracle\sqlcl\bin\sql.exe")
CERTIFICATE = re.compile(rb"-----BEGIN CERTIFICATE-----[A-Za-z0-9+/=\s]+-----END CERTIFICATE-----")


@dataclass
class Setup:
    settings: dict  # as in the configuration file, with "tls" for the rules about certificates
    needs: list[str] = field(default_factory=list)
    ca: bytes | None = None
    ready: list[str] = field(default_factory=list)  # agents that come with llmc
    items: list[share.Item] = field(default_factory=list)
    suggest: dict[str, list[str]] = field(default_factory=dict)  # names for connections, by kind

    @property
    def host(self) -> str | None:
        return urlsplit(self.settings["base_url"]).hostname


def _value(key: str, cfg: config.Config) -> object:
    """A setting as the configuration file would say it, or None for the default."""
    if key == "models":
        return dict(cfg.model_names) or list(cfg.models) or None
    if key == "model" and cfg.models and cfg.model == cfg.models[0]:
        return None  # the first one is chosen anyway
    value = getattr(cfg, key)
    return None if value == DEFAULTS[key] and key != "base_url" else value


# --- certificates of the company's CA ---------------------------------------------------


def _certificates(data: bytes) -> bytes:
    """Only the certificates, as PEM. A file can also hold a key, which must not go out."""
    found = CERTIFICATE.findall(data)
    if b"-----BEGIN" not in data:
        found = [ssl.DER_cert_to_PEM_cert(data).strip().encode()]
    pem = b"".join(block.replace(b"\r\n", b"\n") + b"\n" for block in found)
    try:
        ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT).load_verify_locations(cadata=pem.decode())
    except (ssl.SSLError, ValueError):
        raise LlmcError("the certificate of the company CA is not valid") from None
    return pem


def describe(pem: bytes) -> list[str]:
    lines = []
    for block in CERTIFICATE.findall(pem):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.load_verify_locations(cadata=block.decode())
        known = ctx.get_ca_certs()
        name = doctor._name(known[0]["subject"]) if known else "(no name)"
        digest = hashlib.sha256(ssl.PEM_cert_to_DER_cert(block.decode())).hexdigest().upper()
        lines.append(f"{name}, SHA-256 {':'.join(digest[i : i + 2] for i in range(0, 64, 2))}")
    return lines


# --- making a file ------------------------------------------------------------------------


def _changed(names: list[str]) -> tuple[list[str], list[str]]:
    """Of ready-made agents, the agents and skills that the user changed."""
    crew, found = share.offered()
    parts = [n for n in installer.files(names) if n.startswith(("agents/", "skills/"))]
    own: dict[str, list[str]] = {"agents": [], "skills": []}
    for part in parts:
        kind, _, rest = part.partition("/")
        name = rest.split("/")[0].removesuffix(".md")
        mine = installer._read(installer.home() / installer.target(part))
        if mine is None or name not in (crew if kind == "agents" else found):
            continue
        if kind == "agents":  # the folder is not shared, so it is no difference
            mine = share._without_folder(mine.encode(), part)[0].decode()
        if mine != installer._read(installer.source() / part) and name not in own[kind]:
            own[kind].append(name)
    return own["agents"], own["skills"]


def needed(tools: set[str]) -> list[str]:
    """The sections of the configuration that these tools come from, as installer.SECTIONS names them."""
    return [key for key in installer.SECTIONS if key.removeprefix("tools.") in tools or key.startswith("mcp.") and any(t.startswith(f"{key[4:]}_") for t in tools)]


def _suggestions(tools: set[str], cfg: config.Config) -> tuple[dict[str, list[str]], list[str]]:
    """Names from the maker's own connections, and notes about what a colleague will not get."""
    found, notes = {}, []
    for kind, (key, _) in SUGGESTED.items():
        spec = cfg.mcp_servers.get(kind)
        if f"mcp.{kind}" not in needed(tools) or not spec or settings.kind_of(spec) != kind:
            continue
        try:
            values = settings.values(kind, spec)
        except ValueError:
            continue
        if values[key]:
            found[kind] = values[key]
        limits = [o for o in ("--read-only", "--may-use", "--never-use") if kind == "web" and o in spec["command"]]
        if limits:
            notes.append(f"Your limits for the browser are not in the file: {', '.join(limits)}. Tell your colleague to add them.")
    return found, notes


def make(names: list[str], cfg: config.Config) -> tuple[Setup, list[str], list[str]]:
    """Returns (setup, what looks private, what is good to know)."""
    cfg.check_endpoint()
    notes = []
    chosen = {key: value for key in SERVER if (value := _value(key, cfg)) is not None}
    if rules := {key: True for key in TLS if getattr(cfg, key)}:
        chosen["tls"] = rules
    speech = cfg.for_audio()
    if speech is not cfg:
        speech.check_endpoint()
    own_key = speech.base_url != cfg.base_url and speech.api_key_env != cfg.api_key_env
    needs = [need for need, yes in zip(NEEDS, (cfg.api_key, own_key and speech.api_key, cfg.client_cert), strict=True) if yes]
    ca = None
    if cfg.ca_bundle:
        try:
            ca = _certificates(Path(cfg.ca_bundle).read_bytes())
        except OSError as e:
            raise LlmcError(f"cannot read {cfg.ca_bundle}: {e.strerror or e}") from None
    if not cfg.api_key:
        notes.append("No API key is set here, so your colleague is asked for one only if the server refuses them.")
    if config.is_loopback(urlsplit(cfg.base_url).hostname or ""):
        notes.append("The server is on your own computer. Your colleague needs the same server on theirs.")
    elif not cfg.is_tls:
        notes.append("The server uses plain http. Your colleague must allow that in their own configuration first: allow_plain_http = true")
    left = [n for n, there in (("your instructions (system)", cfg.system), ("code_agents", cfg.code_agents), ("your connections", cfg.mcp_servers),
                               ("your own tools", cfg.custom_tools), ("your test commands", cfg.test_commands)) if there]  # fmt: skip
    if left:
        notes.append(f"Not in the file: {', '.join(left)}.")

    crew, found = share.offered()
    ready = [n for n in dict.fromkeys(names) if n in installer.AGENTS]
    own = [n for n in names if n not in installer.AGENTS]
    for name in own:
        if name not in crew and name not in found:
            raise ConfigError(f"there is no agent or skill {name!r}", "See yours with: llmc share, and the ready-made ones with: llmc add")
    agents, skills = _changed(ready)
    agents += [n for n in own if n in crew]
    skills += [n for n in own if n in found]
    items = share.collect(agents, skills) if agents or skills else []
    private, more = share.concerns(items, cfg) if items else ([], [])
    private += [f"{LABELS.get(key, key)}: {value}" for key, value in chosen.items() if share.SECRET.search(str(value)) or share.PERSONAL.search(str(value))]
    tools = {tool for item in items for tool in item.tools}
    for name in ready:
        header = share.skills.parse(installer._read(installer.source() / "agents" / f"{name}.md"))[0]
        tools |= {tool.strip() for tool in header.get("tools", "").split(",")}
    suggest, limits = _suggestions(tools, cfg)
    private += [f"{SUGGESTED[kind][1]}: {name}" for kind, found_names in suggest.items() for name in found_names if share.SECRET.search(name) or share.PERSONAL.search(name)]
    return Setup(chosen, needs, ca, ready, items, suggest), private, notes + more + limits


def pack(setup: Setup) -> bytes:
    lines = [f"{key} = {settings.toml(value)}\n" for key, value in setup.settings.items() if key != "tls"]
    lines += [f"ready = {settings.toml(setup.ready)}\n", f"needs = {settings.toml(setup.needs)}\n"]
    if rules := setup.settings.get("tls"):
        lines += ["[tls]\n", *(f"{key} = {settings.toml(value)}\n" for key, value in rules.items())]
    if setup.suggest:
        lines += ["[suggest]\n", *(f"{key} = {settings.toml(value)}\n" for key, value in setup.suggest.items())]
    files = {SETTINGS: "".join(lines).encode()}
    if setup.ca:
        files[CA] = setup.ca
    if setup.items:
        files[AGENTS] = share.pack(setup.items)
    return share.zipped(KIND, VERSION, files)


# --- reading a file -------------------------------------------------------------------------


def _names(value: object) -> bool:
    return isinstance(value, list) and len(value) <= 100 and all(
        isinstance(n, str) and 0 < len(n) <= 200 and n.isprintable() and n == n.strip() and not n.startswith("-") for n in value
    )


def read(data: bytes) -> Setup:
    wrong = "this is not a setup file"
    files = share._unpack(data, KIND, VERSION, LlmcError(wrong, "A colleague whose llmc works makes one with: llmc setup --make"))
    if SETTINGS not in files or not files.keys() <= {SETTINGS, CA, AGENTS}:
        raise LlmcError(f"{wrong}: it does not hold what it should")
    try:
        found = tomllib.loads(read_text(files[SETTINGS], SETTINGS))
        ready, needs, rules = found.pop("ready", []), found.pop("needs", []), found.get("tls", {})
        suggest = found.pop("suggest", {})
        allowed = {key: config.SETTINGS[key] for key in SERVER}
        top = {key: value for key, value in found.items() if key != "tls"}
        config._check(top, allowed, SETTINGS)
        config._flatten(dict(top), SETTINGS, Path())
        if not isinstance(rules, dict) or not rules.keys() <= set(TLS) or not all(value is True for value in rules.values()):
            raise ValueError("its rules for certificates are wrong")
        if not isinstance(ready, list) or not isinstance(needs, list) or not all(n in NEEDS for n in needs):
            raise ValueError("its list of needs is wrong")
        if not isinstance(suggest, dict) or not suggest.keys() <= SUGGESTED.keys() or not all(map(_names, suggest.values())):
            raise ValueError("its suggestions are wrong")
        if "base_url" not in top:
            raise ValueError("it names no server")
        if not json.dumps(found, ensure_ascii=False).isprintable():
            raise ValueError("it holds invisible characters")
    except (ValueError, TypeError, LlmcError) as e:
        raise LlmcError(f"{wrong}: {e}") from None
    if unknown := [name for name in ready if name not in installer.AGENTS]:
        raise LlmcError(f"this llmc has no ready-made agent {', '.join(map(str, unknown))}", "Update llmc and try again.")
    setup = Setup(found, needs, _certificates(files[CA]) if CA in files else None, list(dict.fromkeys(ready)), suggest=suggest)
    if AGENTS in files:
        setup.items = share.read(files[AGENTS])
    return setup


# --- setting up -----------------------------------------------------------------------------


@dataclass
class Change:
    table: tuple[str, ...]
    key: str
    old: object
    new: object  # None takes it out


def changes(setup: Setup, cfg: config.Config, data: dict, ca: Path | None) -> list[Change]:
    """What to change in the user's file. cfg: what is used now, data: what the file says."""
    other = setup.settings["base_url"] != cfg.base_url
    out = []
    for key in SERVER:
        new, old = setup.settings.get(key), _value(key, cfg)
        # Settings of the old server make no sense for a new one. For the same server, the user's own ones stay.
        if (new is not None and (other or new != old)) or (new is None and other and key in data):
            out.append(Change((), key, old, new))
    wanted = {key: True for key in setup.settings.get("tls", {}) if not getattr(cfg, key)}
    if ca and not _same_ca(cfg.ca_bundle, setup.ca):
        wanted["ca_bundle"] = str(ca)
    return out + [Change(("tls",), key, getattr(cfg, key) or None, new) for key, new in wanted.items()]


def _same_ca(path: str | None, pem: bytes | None) -> bool:
    try:
        return bool(path) and _certificates(Path(path).read_bytes()) == pem
    except (OSError, LlmcError):
        return False


def _shown(value: object) -> str:
    if isinstance(value, dict):
        return ", ".join(name if name == real else f"{name} = {real}" for name, real in value.items())
    return ", ".join(map(str, value)) if isinstance(value, list) else "yes" if value is True else str(value)


def summary(setup: Setup) -> list[str]:
    lines = [f"{LABELS.get(key, key)}: {_shown(value)}" for key, value in setup.settings.items() if key != "tls"]
    lines += [f"{LABELS.get(key, key)}: yes" for key in setup.settings.get("tls", {})]
    lines += [f"Company CA: {line}" for line in (describe(setup.ca) if setup.ca else ())]
    words = {"api_key": "an API key", "audio_key": "an API key for the speech server", "client_cert": "a client certificate"}
    if setup.needs:
        lines.append(f"Each person needs their own: {', '.join(words[need] for need in setup.needs)}")
    for item in setup.items:
        lines.append(f"{item.kind.capitalize()}: {item.name}{', with changes' if item.name in setup.ready else ''}")
    lines += [f"{SUGGESTED[kind][1]} to suggest: {', '.join(names)}" for kind, names in setup.suggest.items()]
    given = {item.name for item in setup.items if item.kind == "agent"}
    return lines + [f"Agent: {name}, comes with llmc" for name in setup.ready if name not in given]


def store_key(name: str, key: str) -> None:
    """Set a variable for the user's Windows account, as Windows' own dialog does. Not with setx,
    because other programs can see the arguments of a command."""
    import winreg

    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_SET_VALUE) as place:
        winreg.SetValueEx(place, name, 0, winreg.REG_SZ, key)
    # Tell open programs, so that new windows see it.
    ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x1A, 0, "Environment", 2, 2000, None)


class Assistant:
    """Talks with the user. yes: asks a question and returns whether they agreed."""

    def __init__(self, setup: Setup, yes: Callable[[str], bool]):
        self.setup, self.yes = setup, yes
        self.path = config.user_path()
        self.sqlcl = ""

    @staticmethod
    def say(text: str = "") -> None:
        print(clean(text), flush=True)

    def show(self) -> None:
        self.say("This file sets up llmc for:")
        for line in summary(self.setup):
            self.say(f"  {line}")
        self.say(f"\nYour questions, your files and your API key will go to {self.setup.host}.")
        self.say("Go on only if you got this file from somebody you trust, and if this is a server of your company.")

    def run(self) -> bool:
        self.show()
        if not sys.stdin.isatty():
            self.say("\nNothing was changed. Run this in a terminal to set up llmc.")
            return False
        if not self.server():
            return False
        self.agents()
        self.connections()
        self.remaining()
        self.say("\nllmc is ready. Start it with: llmc gui")
        return True

    # --- the server

    def _file(self) -> tuple[str, dict]:
        raw = config.TEMPLATE
        if self.path.exists():
            config._read(self.path)  # says what is wrong with it
            raw = self.path.read_text("utf-8-sig")
        return raw, tomllib.loads(raw)

    def server(self) -> bool:
        s = self.setup
        text, data = self._file()
        exists = self.path.exists()
        cfg = config.load(user=data if exists else {}, overrides=False)
        if cfg.profile:
            raise LlmcError(
                f"your configuration uses the profile {cfg.profile!r}, which can have another server",
                f"Take the line with profile out of the configuration first, or make the changes by hand: {self.path}",
            )
        ca = self.path.parent / "certs" / f"company-ca-{hashlib.sha256(s.ca).hexdigest()[:12]}.pem" if s.ca else None
        wanted = changes(s, cfg, data if exists else {}, ca)
        if exists and wanted:
            self.say(f"\nYou already have a configuration, {self.path}. This would change:")
            for c in wanted:
                now = _shown(c.old) if c.old is not None else "(not set)"
                self.say(f"  {LABELS.get(c.key, c.key)}: {now} -> {_shown(c.new) if c.new is not None else '(not set)'}")
            self.say("The rest stays as it is, and the old file is kept.")
        if not self.yes("\nUse these settings?" if wanted else "\nYou have these settings already. Check them?"):
            self.say("Nothing was changed.")
            return False

        new_ca = bool(ca) and any(c.key == "ca_bundle" for c in wanted) and not ca.exists()
        keep = False
        try:
            if new_ca:
                _write(ca, s.ca)
            wanted += self._certificate(cfg)
            new = settings.edit(text, [(c.table, c.key, c.new) for c in wanted]) if wanted else text
            trial = config.load(user=tomllib.loads(new), overrides=False)
            trial.check_endpoint()
            trial.for_audio().check_endpoint()
            new_key = self._connect(trial, other=cfg.base_url not in (config.DEFAULT_BASE_URL, trial.base_url))
            keep = new_key is not None
            if not keep:
                self.say("Nothing was changed.")
                return False
            if wanted:
                self._save(new)
                self.say(f"\nSaved in {self.path}")
        except (ValueError, AttributeError, StopIteration):
            raise LlmcError("llmc cannot change your configuration file by itself", f"Make the changes above by hand in {self.path}") from None
        except OSError as e:
            raise LlmcError(f"cannot read or write a file: {e.filename or self.path.parent}: {e.strerror or e}") from None
        finally:
            if new_ca and not keep:
                ca.unlink(missing_ok=True)
        if new_key:
            self._keep_key(trial.api_key_env, new_key)
        self._overridden(trial)
        speech = trial.for_audio()
        if "audio_key" in s.needs and speech is not trial and not speech.api_key:
            self.say(f"\nThe speech server wants a key of its own. Set it as the environment variable {speech.api_key_env}.")
        return True

    def _save(self, text: str) -> None:
        if self.path.exists():
            raw = self.path.read_bytes()
            name = f"{datetime.now():%Y-%m-%d_%H%M%S}"
            folder, number = self.path.parent / "config-backups", 1
            while (backup := folder / f"{name}{f'-{number}' if number > 1 else ''}.toml").exists():
                number += 1
            _write(backup, raw)
            if b"\r\n" in raw:
                text = text.replace("\r\n", "\n").replace("\n", "\r\n")
        _write(self.path, text)

    def _overridden(self, trial: config.Config) -> None:
        now = config.load()
        for key in config.FROM_ENVIRONMENT:
            if getattr(now, key) != getattr(trial, key):
                self.say(f"\nNote: {LABELS.get(key, key)} is {getattr(now, key)}, from the environment variable LLMC_{key.upper()}. Remove that variable to use the new setting.")

    def _certificate(self, cfg: config.Config) -> list[Change]:
        """Each person has their own client certificate, so only its path can be asked for."""
        if "client_cert" not in self.setup.needs or (cfg.client_cert and Path(cfg.client_cert).is_file()):
            return []
        self.say("\nThe server wants a client certificate of your own: a .pfx, .p12 or .pem file, usually from IT.")
        cert = self._path("Path of your certificate: ")
        if cert is None:
            return []
        found = [Change(("tls",), "client_cert", None, str(cert)), Change(("tls",), "client_key", None, None)]
        if cert.suffix.lower() not in (".pfx", ".p12") and b"PRIVATE KEY" not in cert.read_bytes():
            if key := self._path("Path of its private key: "):
                found[1] = Change(("tls",), "client_key", None, str(key))
        return found

    def _path(self, question: str) -> Path | None:
        while answer := input(question).strip().strip("\"'").strip():
            path = Path(os.path.expandvars(answer)).expanduser()
            if path.is_file():
                return path.resolve()
            self.say(f"There is no file {path}. Press Enter without a path to skip this.")
        return None

    # --- the connection

    def _connect(self, cfg: config.Config, other: bool) -> str | None:
        """Returns the API key if it was typed, "" if not, or None if the settings shall not be saved."""
        name, before, typed = cfg.api_key_env, os.environ.get(cfg.api_key_env), ""
        if cfg.api_key and other and not self.yes(f"\n{name} is set already. Is that the API key for {self.setup.host}?"):
            typed = self._ask_key(name)
        elif not cfg.api_key and "api_key" in self.setup.needs:
            typed = self._ask_key(name)
        context = None
        while True:
            lines: list[str] = []
            self.say(f"\nConnecting to {self.setup.host} ...")
            try:
                client = Client(cfg, context=context)
                context = client.context
                for label, value in doctor.connection(client):
                    lines.append(label)
                    self.say(f"  {label}: {value}")
                self.say("  The connection works.")
                return typed
            except AuthError as e:
                if "ssl certificate" in str(e).lower():
                    self.say(f"  The server does not accept your client certificate. {e}")
                    break
                self.say("  The server does not accept this API key." if cfg.api_key else "  The server wants an API key.")
                self.say(f"  ({e})")
                if typed := self._ask_key(name):
                    continue
                break
            except LlmcError as e:
                self.say(f"  {'The server answers, but ' if 'Models' in lines else 'This does not work: '}{e}")
                if e.hint:
                    self.say(f"  {self._hint(e)}")
                break
        if self.yes("Save these settings anyway?"):
            return typed
        if before is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = before
        return None

    @staticmethod
    def _hint(e: LlmcError) -> str:
        if isinstance(e, TLSError) and "issuer" in str(e):
            return "This computer does not trust the server's certificate. Ask whoever made this file to include the company CA."
        return e.hint or ""

    def _ask_key(self, name: str) -> str:
        while key := getpass.getpass(f"Your API key for {self.setup.host} (not shown; Enter to skip): ").strip():
            if key.isascii() and key.isprintable():
                os.environ[name] = key
                return key
            self.say("This key has invalid characters. Copy it again.")
        return ""

    def _keep_key(self, name: str, key: str) -> None:
        by_hand = f"Set the environment variable {name} yourself, or llmc will not find the key the next time."
        if sys.platform != "win32":
            return self.say(f"\n{by_hand}")
        self.say(f"\nllmc reads the key from the environment variable {name}. Programs that you start can read it too.")
        if not self.yes("Store it for your Windows account?"):
            return self.say(by_hand)
        try:
            store_key(name, key)
        except OSError as e:
            return self.say(f"This did not work: {e.strerror or e}. {by_hand}")
        self.say("Stored. Windows that are open already do not know it yet: open a new terminal.")

    # --- agents and skills

    def agents(self) -> None:
        s, cfg = self.setup, config.load()
        places = [(item, share.look(item, cfg)) for item in s.items]
        places = [(item, place) for item, place in places if place.state not in ("same", "managed")]
        lacking = [name for name in s.ready if not (installer.home() / "agents" / f"{name}.md").is_file()]
        if not places and not lacking:
            return
        self.say("\nAgents and skills from this file:")
        for name in lacking:
            if not any(item.kind == "agent" and item.name == name for item, _ in places):
                self.say(f"  {name}: comes with llmc")
        for item, place in places:
            self.say(f"  {item.name} ({item.kind}{', you have another version' if place.state == 'different' else ''}): {item.about}")
            if item.tools:
                self.say(f"    may use: {', '.join(item.tools)}")
            for text in place.notes:
                if "comes with llmc but is not set up" not in text:
                    self.say(f"    - {text}")
        self.say("Tools that change something still ask you each time.")
        if not self.yes("Install them?"):
            return self.say("No agents were installed.")
        for item, place in places:
            if place.state == "different" and not self.yes(f"Replace your {item.kind} {item.name}? The old files are kept as .old files."):
                continue
            share.install(item, place.token, cfg)
            self.say(f"  installed: {item.name}")
        installer.install(lacking)
        for name in lacking:
            self.say(f"  installed: {name}, with what belongs to it")

    def remaining(self) -> None:
        sections, steps = installer.missing([n for n in self.setup.ready if (installer.home() / "agents" / f"{n}.md").is_file()])
        if sections:
            self.say("\nThese are not set up yet. Run the same command again when you have what they need, or add this at the end")
            self.say(f"of {self.path}, and replace what is in CAPITALS:\n")
            self.say("\n".join(sections))
        if steps:
            self.say("\nStill to do:")
            for step in steps:
                self.say(f"- {step}")

    # --- connections and tools

    def connections(self) -> None:
        crew = crews.discover()[0]
        names = {*self.setup.ready, *(i.name for i in self.setup.items if i.kind == "agent")}
        tools = {tool for name in names if name in crew for tool in crew[name].tools}
        for key in needed(tools):
            kind, _, name = key.partition(".")
            cfg = config.load()
            if name in (cfg.mcp_servers if kind == "mcp" else cfg.custom_tools):
                continue
            users = ", ".join(sorted(n for n in names if n in crew and key in needed(set(crew[n].tools))))
            page = settings.Settings(SimpleNamespace(cfg=cfg))
            title = settings.KINDS[name].title if kind == "mcp" else name
            if kind == "mcp" and (page._locked() or cfg.mcp_read_only and name != "oracle"):
                self.say(f"\n{title}: your organization does not allow you to add this connection. The agents {users} need it.")
                continue
            self.say(f"\n{title}, for {users}: {settings.KINDS[name].about if kind == 'mcp' else _about(name)}")
            if name == "web" and not importlib.util.find_spec("agentbrowser"):
                self.say(f'This needs a package. Install it, then run llmc setup again: "{sys.executable}" -m pip install pyagentbrowser==0.45.1')
                continue
            if not self.yes("Set it up now?"):
                continue
            self._connection(page, name, crew, names) if kind == "mcp" else self._tool(name)

    def _connection(self, page: settings.Settings, kind: str, crew: dict, names: set[str]) -> None:
        while True:
            given = getattr(self, f"_for_{kind}")(crew, names)
            self.say("Trying it. This can take a minute ...")
            try:
                text = page._read()[0]
                found = page.act({"action": "check", "kind": kind, "values": given, "stamp": stamp(text.encode())})
            except LlmcError as e:
                self.say(f"  {e}" + (f" {e.hint}" if e.hint else ""))
                if self.yes("Enter it again?"):
                    continue
                return
            for line in [*found["works"], *found["notes"]]:
                self.say(f"  {line}")
            if found["problem"]:
                self.say(f"  This does not work: {found['problem']}")
                if self.yes("Enter it again?"):
                    continue
            self.say("This goes into your configuration:")
            for line in found["diff"]:
                self.say(f"  {line}")
            if self.yes("Save it although it does not work yet?" if found["problem"] else "Save it?"):
                self._save(page.checked["new"])
                self.say("  Saved.")
            return

    def _outlook_names(self) -> None:
        """Also shows whether Outlook answers: its program looks for the folders only when it is used."""
        self.say("Asking Outlook for your folders. This can take a minute ...")
        try:
            page = settings.Settings(SimpleNamespace(cfg=config.load()))
            lines = page.act({"action": "outlook-folders"})["text"].splitlines()
        except LlmcError as e:
            return self.say(f"  This does not work: {e}")
        for line in lines[:60]:
            self.say(f"  {line}")
        if len(lines) > 60:
            self.say(f"  ... and {len(lines) - 60} more")

    def _lines(self, label: str, start: list[str]) -> str:
        """Several names, one after another. Enter alone takes those to start with, or ends the list."""
        found: list[str] = []
        first = f" (Enter for {', '.join(start)})" if start else ""
        while answer := input(clean(f"  {label}{first}: " if not found else "  Another one (Enter if that is all): ")).strip():
            found.append(answer)
        return "\n".join(found or start)

    def _for_web(self, crew: dict, names: set[str]) -> dict:
        self.say("Enter the sites without https://, one at a time. *.example.com means all sites below example.com.")
        return {"sites": self._lines("Site", self.setup.suggest.get("web", []))}

    def _for_git(self, crew: dict, names: set[str]) -> dict:
        self.say("Enter the folders of your repositories, one at a time. A folder can also hold several.")
        folders = [Path(os.path.expandvars(line.strip("\"'"))).expanduser() for line in self._lines("Folder", []).splitlines()]
        return {"folders": "\n".join(str(f.resolve() if f.is_dir() else f) for f in folders)}

    def _for_outlook(self, crew: dict, names: set[str]) -> dict:
        self._outlook_names()
        start = settings.values("outlook", settings.Settings._template("outlook"))
        given = {"folders": self._lines("Mail folder", start["folders"]), "calendars": self._lines("Calendar", start["calendars"])}
        tools = {tool for name in names if name in crew for tool in crew[name].tools}
        if "outlook_draft" in tools:
            given["drafts"] = self.yes("May agents save email drafts, after you allow each one?")
        if "outlook_book" in tools:
            given["book"] = self.yes("May agents add entries to this calendar, after you allow each one?")
        return given

    def _for_oracle(self, crew: dict, names: set[str]) -> dict:
        program = self._program()
        self.say("Enter the name of a connection that you saved in SQLcl. It should use an account that can only read.")
        self.say("To save one, enter this in SQLcl first: conn -save NAME -savepwd USER@//HOST:1521/SERVICE")
        return {"program": program, "connections": self._lines("Connection", self.setup.suggest.get("oracle", []))}

    def _program(self) -> str:
        """The path of SQLcl, which several connections and tools need."""
        oracle = config.load().mcp_servers.get("oracle")
        places = [self.sqlcl, oracle["command"][0] if oracle and settings.kind_of(oracle) == "oracle" else "", shutil.which("sql") or "", *SQLCL]
        found = next((p for p in map(os.path.expandvars, places) if p and Path(p).is_file()), "")
        answer = input(clean(f"  Path of SQLcl, sql.exe{f' (Enter for {found})' if found else ''}: ")).strip().strip('"').strip()
        self.sqlcl = answer or found
        return self.sqlcl

    def _tool(self, name: str) -> None:
        """A tool is a program of llmc with a description. Only the capitals in its section have to be replaced."""
        script = installer.home() / installer.target(installer.SCRIPTS[f"tools.{name}"])
        if not script.is_file():
            return self.say(f"  {script} is missing. Install it with: llmc add")
        text = installer.SECTIONS[f"tools.{name}"].format(python=json.dumps(sys.executable), file=json.dumps(str(script)), more="")
        spec = tomllib.loads(text)["tools"][name]
        for at, part in enumerate(spec["command"]):
            if part.startswith("C:\\PATH\\TO\\sqlcl"):
                while not Path(part := self._program()).is_file():
                    self.say(f"  There is no file {part or '(nothing entered)'}.")
                    if not self.yes("Enter it again?"):
                        return
                spec["command"][at] = part
            elif part == "DEVELOPMENT_CONNECTION":
                what = "Creating tables cannot be rolled back." if name == "sql_script" else "The tests change data and roll it back."
                self.say(f"{what} Use a development database, never production.")
                while not re.fullmatch(r"[\w.-]+", part := input("  Name of the development connection in SQLcl (Enter to skip): ").strip()):
                    if not part:
                        return
                    self.say("  Use only letters, digits, _ . and -")
                spec["command"][at] = part
        old = settings.Settings._read()[0]
        try:
            new = settings.edit(old, [(("tools", name), key, value) for key, value in spec.items()])
        except (ValueError, AttributeError, StopIteration):
            return self.say("  llmc cannot add this by itself. See below.")
        self.say(f"This goes into your configuration: [tools.{name}], which runs {' '.join(spec['command'])}")
        if self.yes("Save it?"):
            self._save(new)
            self.say("  Saved. It was not tried.")


def _about(name: str) -> str:
    return tomllib.loads(installer.SECTIONS[f"tools.{name}"].format(python='""', file='""', more=""))["tools"][name]["description"]
