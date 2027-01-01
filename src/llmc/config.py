"""Layered configuration.

Lowest to highest precedence:
managed file (set by IT) < user file < selected profile < environment < flags.
"""

from __future__ import annotations

import copy
import ipaddress
import os
import re
import sys
import tomllib
from dataclasses import dataclass, field, replace
from pathlib import Path
from urllib.parse import urlsplit

from .errors import ConfigError

DEFAULT_BASE_URL = "http://127.0.0.1:11434/v1"  # Ollama

SETTINGS = {
    "base_url": str,
    "model": str,
    "models": (list, dict),
    "image_model": str,
    "audio_model": str,
    "audio_base_url": str,
    "audio_field": str,
    "audio_api_key_env": str,
    "audio_api_key_header": str,
    "system": str,
    "api_key_env": str,
    "api_key_header": str,
    "allow_plain_http": bool,
    "use_tools": bool,
    "checklist": bool,
    "code_agents": list,
    "history": bool,
    "activity": bool,
    "context": (int, dict),
    "connect_timeout": (int, float),
    "read_timeout": (int, float),
}
TLS_SETTINGS = {
    "ca_bundle": str,
    "ca_only": bool,
    "client_cert": str,
    "client_key": str,
    "strict_x509": bool,
}
CUSTOM_TOOL = {"description": str, "command": list, "parameters": dict, "ask": bool, "show": str}
RESERVED_HEADERS = {"host", "content-type", "content-length", "transfer-encoding", "connection"}
MCP_SERVER = {
    "command": list,
    "env": dict,
    "read_only": bool,
    "plans": bool,
    "connections": list,
    "tools": list,
    "trust": list,
    "timeout": (int, float),
}
PATHS = ("ca_bundle", "client_cert", "client_key")
FROM_ENVIRONMENT = ("base_url", "model", "api_key_header", *PATHS)

TEMPLATE = """\
# llmc configuration. Uncomment what you need.
# On Windows, put paths in 'single quotes' so backslashes are kept as they are.

# Any OpenAI-compatible endpoint, including the /v1 part.
base_url = "http://127.0.0.1:11434/v1"
# If each model has its own address, put {model} where its name goes, and list the models below
# or in a [models] table; see the README.
# base_url = "https://llm.corp.example/{model}/v1"
# model = "qwen3.5:4b"
# Models to choose from, instead of all that the server has. Without "model", the first is used.
# models = ["qwen3.5:4b", "gemma-4-31B"]
# The model that makes pictures, for "llmc image" and the GUI.
# image_model = "flux"
# The model that turns speech into text, for "llmc transcribe" and the GUI.
# audio_model = "whisper"
# Only if the speech model is on another server or address than base_url:
# audio_base_url = "https://speech.corp.example/v1"
# audio_field = "file"    # what the server calls the recording
# audio_api_key_env = "LLMC_AUDIO_API_KEY"
# audio_api_key_header = "Authorization"
# system = "You are a concise assistant."

# Name of the environment variable that holds the API key. Never put the key here.
# api_key_env = "LLMC_API_KEY"
# Header that carries the key. Some servers want "api_key", "api-key" or "x-api-key".
# api_key_header = "Authorization"

# Let the model use tools (same as --tools). See "llmc tools" for the list.
# use_tools = false
# In Agent mode, the model shows a checklist for longer tasks. false turns it off.
# checklist = true
# Agents that Code mode may ask, for example to look something up in a database through MCP.
# code_agents = ["database"]

# Save chats in the "history" folder next to this file, so you can continue them.
# history = true

# Record which tools were used and approved, for "llmc activity". Without this line, the same as history.
# activity = true

# How many tokens the model can take in, if the server does not say so. llmc then shows how full
# a chat is, and shortens old tool results in time. For Ollama, use the value of num_ctx.
# context = 32768
# context = { "qwen3.5:4b" = 32768, "gemma-4-31B" = 131072 }    # or one for each model

# connect_timeout = 10
# read_timeout = 300

[tls]
# Extra CA to trust, on top of the operating system's store (PEM or DER).
# ca_bundle = 'C:\\certs\\corp-root-ca.pem'
# Trust only ca_bundle and ignore the operating system's store.
# ca_only = false

# Client certificate for mutual TLS: a PEM with client_key, or a .pfx/.p12 file.
# client_cert = 'C:\\certs\\me.pem'
# client_key = 'C:\\certs\\me.key'

# Named servers, selected with --profile NAME (or a top-level profile = "NAME").
# [profiles.gpu]
# base_url = "https://llm.corp.example/v1"
# model = "llama-3.3-70b"
# [profiles.gpu.tls]
# client_cert = 'C:\\certs\\me.pfx'

# Your own tools. The program gets the arguments as a JSON object on its standard
# input and prints the result. All parameters are required text values.
# [tools.lookup_ticket]
# description = "Get the status of a support ticket"
# command = ["python", 'C:\\tools\\ticket.py']
# ask = true    # false: run without asking; only for tools that change nothing
# [tools.lookup_ticket.parameters]
# id = "Ticket number, such as ABC-123"

# The tests of a project, which Code mode runs by itself after its changes. One line for each folder.
# [test_commands]
# 'C:\\work\\app' = "python -m pytest -q"

# A local MCP server: here Oracle SQLcl, limited to queries. See the README.
# [mcp.oracle]
# command = ['C:\\sqlcl\\bin\\sql.exe', "-R", "4", "-mcp"]
# read_only = true
# connections = ["reporting_ro"]
"""


def managed_path() -> Path:
    if sys.platform == "win32":
        return Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "llmc" / "config.toml"
    return Path("/etc/llmc/config.toml")


def user_path() -> Path:
    if override := os.environ.get("LLMC_CONFIG"):
        return Path(override).expanduser()
    return Path.home() / ".llmc" / "config.toml"


@dataclass
class Config:
    base_url: str = DEFAULT_BASE_URL
    model: str | None = None
    models: list[str] = field(default_factory=list)  # to choose from; empty: ask the server
    model_names: dict[str, str] = field(default_factory=dict)  # what the server calls them
    image_model: str | None = None  # makes pictures
    audio_model: str | None = None  # turns speech into text
    audio_base_url: str | None = None  # its server, if not base_url
    audio_field: str = "file"  # the form field with the recording
    audio_api_key_env: str | None = None
    audio_api_key_header: str | None = None
    system: str | None = None
    api_key_env: str = "LLMC_API_KEY"
    api_key_header: str = "Authorization"
    allow_plain_http: bool = False
    use_tools: bool = False
    checklist: bool = True  # the model may keep one in Agent mode
    code_agents: list[str] = field(default_factory=list)  # that Code mode may give work
    history: bool = True
    activity: bool | None = None  # None: like history
    context: int | dict[str, int] | None = None  # tokens the models can take in
    connect_timeout: float = 10
    read_timeout: float = 300
    ca_bundle: str | None = None
    ca_only: bool = False
    client_cert: str | None = None
    client_key: str | None = None
    strict_x509: bool = False
    profile: str | None = None
    allowed_hosts: list[str] | None = None
    disabled_tools: list[str] = field(default_factory=list)
    custom_tools: dict[str, dict] = field(default_factory=dict)
    mcp_servers: dict[str, dict] = field(default_factory=dict)
    test_commands: dict[str, str] = field(default_factory=dict)  # by folder, for Code mode
    mcp: str | None = None  # policy: "managed" or "off"
    mcp_read_only: bool = False  # policy
    sources: list[str] = field(default_factory=list)
    given: dict = field(default_factory=dict)  # the flags, to load it again

    @property
    def api_key(self) -> str | None:
        return (os.environ.get(self.api_key_env) or "").strip() or None

    @property
    def key_names(self) -> set[str]:
        """The variables that hold keys, to be kept from other programs."""
        return {self.api_key_env.upper(), self.for_audio().api_key_env.upper()}

    def test_folder(self, folder: Path) -> str | None:
        """How the configuration writes this folder, if it has a test command."""
        for name in self.test_commands:
            path = Path(os.path.expandvars(name)).expanduser()
            if _same_folder(path, folder):
                return name
        return None

    def test_command(self, folder: Path) -> str | None:
        name = self.test_folder(folder)
        return self.test_commands[name] if name else None

    def for_audio(self) -> Config:
        """The settings for requests to the speech model. base_url is then the full address."""
        if not self.audio_base_url:
            return self
        url = self.audio_base_url.rstrip("/")
        # The key of one server is never sent to another, unless the user says so.
        try:
            there = urlsplit(url)
            same = there.hostname == urlsplit(self.base_url).hostname
            if re.search(r"^$|/v\d+$", there.path):  # an API, not yet the address for speech
                url += "/audio/transcriptions"
        except ValueError:  # reported by check_endpoint
            same = False
        return replace(
            self,
            base_url=url,
            api_key_env=self.audio_api_key_env or (self.api_key_env if same else "LLMC_AUDIO_API_KEY"),
            api_key_header=self.audio_api_key_header or self.api_key_header,
        )

    @property
    def records_activity(self) -> bool:
        return self.history if self.activity is None else self.activity

    @property
    def is_tls(self) -> bool:
        return urlsplit(self.base_url).scheme == "https"

    @property
    def per_model(self) -> bool:
        """Whether each model has its own address."""
        return "{model}" in self.base_url

    def key_header(self) -> dict[str, str]:
        """The request header that carries the API key, or nothing without a key."""
        name, key = self.api_key_header, self.api_key
        if not re.fullmatch(r"[A-Za-z0-9_-]+", name) or name.lower() in RESERVED_HEADERS:
            raise ConfigError(f"api_key_header is not a usable header name: {name!r}")
        if not key:
            return {}
        if not (key.isascii() and key.isprintable()):
            raise ConfigError(f"the API key in {self.api_key_env} has invalid characters")
        return {name: f"Bearer {key}" if name.lower() == "authorization" else key}

    def check_endpoint(self) -> None:
        """Refuse endpoints that would expose data or that IT has not allowed."""
        try:
            url = urlsplit(self.base_url)
            host, _ = url.hostname, url.port
        except ValueError as e:
            raise ConfigError(f"base_url is not a valid URL: {e}") from None
        if url.scheme not in ("http", "https") or not host:
            raise ConfigError(f"base_url must be an http:// or https:// URL, got {self.base_url!r}")
        if url.username or url.password:
            raise ConfigError("base_url must not contain credentials", "Use an API key variable.")
        # Agent files can name a model, so a name must never decide the host.
        if any(c in url.netloc + url.path.replace("{model}", "") for c in "{}"):
            raise ConfigError(
                f"base_url has a wrong placeholder: {self.base_url!r}",
                "Only {model} is known, and only after the host name.",
            )
        if url.query or url.fragment:
            raise ConfigError("base_url must not contain a query string or fragment")
        if self.allowed_hosts is not None and host not in [h.lower() for h in self.allowed_hosts]:
            raise ConfigError(
                f"host {host!r} is not allowed by your organization's policy",
                f"Allowed: {', '.join(self.allowed_hosts) or '(none)'}. Policy: {managed_path()}",
            )
        if url.scheme == "http" and not is_loopback(host) and not self.allow_plain_http:
            raise ConfigError(
                f"refusing to send prompts to {host} over unencrypted http",
                "Use https://, or set allow_plain_http = true if you accept the risk.",
            )


def _same_folder(one: Path, other: Path) -> bool:
    if os.path.normcase(one) == os.path.normcase(other):
        return True
    try:  # for links and network drives
        return os.path.normcase(one.resolve()) == os.path.normcase(other.resolve())
    except OSError:
        return False


def is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _read(path: Path) -> dict:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError) as e:
        raise ConfigError(f"cannot read {path}: {e}") from None
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(
            f"{path}: {e}", "Windows paths need 'single quotes' in this file."
        ) from None


def _check(table: dict, allowed: dict, where: str) -> dict:
    # Unknown keys are errors: a silently ignored typo in a TLS setting is dangerous.
    for key, value in table.items():
        if key not in allowed:
            raise ConfigError(f"{where}: unknown setting {key!r}")
        want = allowed[key]
        if not isinstance(value, want) or (isinstance(value, bool) and want is not bool):
            raise ConfigError(f"{where}: {key} has the wrong type")
    return table


def _flatten(table: dict, where: str, base: Path) -> dict:
    table = dict(table)
    tls = table.pop("tls", {})
    if not isinstance(tls, dict):
        raise ConfigError(f"{where}: tls must be a table")
    out = _check(table, SETTINGS, where) | _check(tls, TLS_SETTINGS, f"{where} [tls]")
    if "models" in out:
        names = out["models"]
        real = names if isinstance(names, dict) else {}
        if not all(isinstance(name, str) and name for name in [*names, *real.values()]):
            raise ConfigError(
                f"{where}: models must be a list of names, or a table of alias = name",
                'Put aliases that contain a dot in quotes: "gemma-3.1" = "NAME"',
            )
        if misplaced := [name for name in real if name in SETTINGS]:
            raise ConfigError(
                f"{where} [models]: {', '.join(misplaced)} is a setting, not a model",
                "Move it to the top of the file, above the first [section].",
            )
        out["models"], out["model_names"] = list(names), real
    if not all(isinstance(name, str) and name for name in out.get("code_agents", ())):
        raise ConfigError(f"{where}: code_agents must be a list of agent names")
    if "context" in out:
        size = out["context"]
        if not all(type(n) is int and n >= 1024 for n in (size.values() if isinstance(size, dict) else [size])):
            raise ConfigError(
                f"{where}: context must be a number of tokens, at least 1024, or a table of model = number",
                'Put model names that contain a dot in quotes: { "gemma-3.1" = 32768 }',
            )
    for key in PATHS:
        if out.get(key):
            # Relative paths are relative to the config file, not the shell's folder.
            out[key] = str(base / Path(os.path.expandvars(out[key])).expanduser())
    return out


def _policy(policy: object, path: Path) -> dict:
    known = ("allowed_hosts", "disabled_tools", "mcp", "mcp_read_only", "history", "activity")
    if not isinstance(policy, dict) or not policy.keys() <= set(known):
        raise ConfigError(f"{path}: [policy] may contain only {', '.join(known)}")
    if policy.get("mcp", "off") not in ("managed", "off"):
        raise ConfigError(f'{path}: [policy] mcp must be "managed" or "off"')
    if not isinstance(policy.get("mcp_read_only", False), bool):
        raise ConfigError(f"{path}: [policy] mcp_read_only must be true or false")
    if policy.get("history", False) is not False:
        raise ConfigError(f"{path}: [policy] history can only be false")
    if not isinstance(policy.get("activity", False), bool):
        raise ConfigError(f"{path}: [policy] activity must be true or false")
    for key, value in policy.items():
        if key.startswith("mcp") or key in ("history", "activity"):
            continue
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise ConfigError(f"{path}: [policy] {key} must be a list of names")
    return policy


def _custom_tools(table: object, path: Path) -> dict[str, dict]:
    if not isinstance(table, dict):
        raise ConfigError(f"{path}: tools must be a table")
    out = {}
    for name, spec in table.items():
        where = f"{path} [tools.{name}]"
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", name) or not isinstance(spec, dict):
            raise ConfigError(f"{where}: must be a table named with letters, digits, _ or -")
        spec = {"parameters": {}, "ask": True} | _check(spec, CUSTOM_TOOL, where)
        command = spec.get("command")
        if not command or not all(isinstance(part, str) for part in command):
            raise ConfigError(f"{where}: command must be a list of texts")
        if not spec.get("description"):
            raise ConfigError(f"{where}: description is missing")
        if not all(isinstance(d, str) for d in spec["parameters"].values()):
            raise ConfigError(f"{where}: each parameter must be a description text")
        if spec.get("show") is not None and spec["show"] not in spec["parameters"]:
            raise ConfigError(f"{where}: show must be the name of one of its parameters, which names a file")
        out[name] = spec
    return out


def _test_commands(table: object, path: Path) -> dict[str, str]:
    if not isinstance(table, dict):
        raise ConfigError(f"{path}: test_commands must be a table")
    for name, command in table.items():
        where = f"{path} [test_commands] {name!r}"
        if not Path(os.path.expandvars(name)).expanduser().is_absolute():
            raise ConfigError(f"{where}: must be the full path of a folder")
        if not isinstance(command, str) or not command.strip() or not command.isprintable():
            raise ConfigError(f"{where}: the command must be one line of text")
    return table


def _mcp_servers(table: object, path: Path) -> dict[str, dict]:
    if not isinstance(table, dict):
        raise ConfigError(f"{path}: mcp must be a table")
    out = {}
    for name, spec in table.items():
        where = f"{path} [mcp.{name}]"
        if not re.fullmatch(r"[a-zA-Z0-9-]{1,24}", name) or not isinstance(spec, dict):
            raise ConfigError(f"{where}: must be a table named with letters, digits or -")
        defaults = {"env": {}, "read_only": False, "plans": False, "connections": None, "tools": None}
        spec = defaults | {"trust": [], "timeout": 120} | _check(spec, MCP_SERVER, where)
        if not spec.get("command"):
            raise ConfigError(f"{where}: command is missing")
        for key in ("command", "connections", "tools", "trust"):
            if not all(isinstance(v, str) for v in spec[key] or ()):
                raise ConfigError(f"{where}: {key} must be a list of texts")
        if not all(isinstance(v, str) for v in spec["env"].values()):
            raise ConfigError(f"{where}: env values must be texts")
        out[name] = spec
    return out


def _merge(into: dict, layer: dict) -> None:
    # A key belongs to its certificate: never pair a new cert with an inherited key.
    if "client_cert" in layer and "client_key" not in layer:
        into.pop("client_key", None)
    # A list of models belongs to its server, and brings its own default.
    if layer.get("base_url", into.get("base_url")) != into.get("base_url"):
        into.pop("image_model", None)
        into.pop("context", None)
        if not into.get("audio_base_url"):
            into.pop("audio_model", None)
        if "models" not in layer:
            into.pop("models", None)
            into.pop("model_names", None)
    if layer.get("models") and "model" not in layer:
        into.pop("model", None)
    into.update(layer)


def load(
    flags: dict | None = None, profile: str | None = None, user: dict | None = None, overrides: bool = True
) -> Config:
    """user: other contents for the user's file, to try them. overrides: also look at LLMC_ variables."""
    merged: dict = {}
    profiles: list[tuple[str, dict]] = []
    sources: list[str] = []
    rules: dict = {}
    custom_tools: dict[str, dict] = {}
    servers: dict[str, dict] = {}
    from_it: set[str] = set()
    test_commands: dict[str, str] = {}
    chosen = None

    for path, managed in ((managed_path(), True), (user_path(), False)):
        trial = user is not None and not managed
        if not trial and not path.exists():
            if not managed and os.environ.get("LLMC_CONFIG"):
                raise ConfigError(f"LLMC_CONFIG points to a missing file: {path}")
            continue
        data = copy.deepcopy(user) if trial else _read(path)
        sources.append(str(path))
        policy = data.pop("policy", None)
        if policy is not None:
            if not managed:
                raise ConfigError(f"{path}: [policy] is only valid in {managed_path()}")
            rules = _policy(policy, path)
        # The managed file is read first, and its tools win over the user's.
        custom_tools = _custom_tools(data.pop("tools", {}), path) | custom_tools
        test_commands |= _test_commands(data.pop("test_commands", {}), path)
        own = _mcp_servers(data.pop("mcp", {}), path)
        if managed:
            from_it = set(own)
        if managed or not rules.get("mcp"):
            servers = own | servers
        chosen = data.pop("profile", chosen)
        file_profiles = data.pop("profiles", {})
        if not isinstance(file_profiles, dict):
            raise ConfigError(f"{path}: profiles must be a table")
        for name, table in file_profiles.items():
            if not isinstance(table, dict):
                raise ConfigError(f"{path}: profile {name!r} must be a table")
            profiles.append((name, _flatten(table, f"{path} [profiles.{name}]", path.parent)))
        _merge(merged, _flatten(data, str(path), path.parent))

    chosen = profile or os.environ.get("LLMC_PROFILE") or chosen
    if chosen:
        matches = [table for name, table in profiles if name == chosen]
        if not matches:
            known = ", ".join(sorted({name for name, _ in profiles})) or "(none)"
            raise ConfigError(f"unknown profile {chosen!r}", f"Defined profiles: {known}")
        for table in matches:
            _merge(merged, table)

    env = {
        key: value
        for key in FROM_ENVIRONMENT
        if overrides and (value := os.environ.get(f"LLMC_{key.upper()}"))
    }
    if env:
        sources.append("environment")
    _merge(merged, env)
    _merge(merged, {k: v for k, v in (flags or {}).items() if v is not None})

    if merged.get("models") and not merged.get("model"):
        merged["model"] = merged["models"][0]
    if "history" in rules:
        merged["history"] = merged["activity"] = rules.pop("history")
    if "activity" in rules:  # IT may want this record although chats are not saved
        merged["activity"] = rules.pop("activity")
    if rules.get("mcp") == "off":
        servers = {}
    if rules.get("mcp_read_only"):
        # Plans write to the plan table, so then only IT can allow them.
        servers = {
            name: spec | {"read_only": True, "plans": spec["plans"] and name in from_it}
            for name, spec in servers.items()
        }

    return Config(
        **merged,
        **rules,
        profile=chosen,
        custom_tools=custom_tools,
        mcp_servers=servers,
        test_commands=test_commands,
        sources=sources,
        given=dict(flags or {}),
    )
