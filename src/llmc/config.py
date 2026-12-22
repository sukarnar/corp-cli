"""Layered configuration.

Lowest to highest precedence:
managed file (set by IT) < user file < selected profile < environment < flags.
"""

from __future__ import annotations

import ipaddress
import os
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from .errors import ConfigError

DEFAULT_BASE_URL = "http://127.0.0.1:11434/v1"  # Ollama

SETTINGS = {
    "base_url": str,
    "model": str,
    "system": str,
    "api_key_env": str,
    "allow_plain_http": bool,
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
PATHS = ("ca_bundle", "client_cert", "client_key")

TEMPLATE = """\
# llmc configuration. Uncomment what you need.
# On Windows, put paths in 'single quotes' so backslashes are kept as they are.

# Any OpenAI-compatible endpoint, including the /v1 part.
base_url = "http://127.0.0.1:11434/v1"
# model = "qwen3.5:4b"
# system = "You are a concise assistant."

# Name of the environment variable that holds the API key. Never put the key here.
# api_key_env = "LLMC_API_KEY"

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
    system: str | None = None
    api_key_env: str = "LLMC_API_KEY"
    allow_plain_http: bool = False
    connect_timeout: float = 10
    read_timeout: float = 300
    ca_bundle: str | None = None
    ca_only: bool = False
    client_cert: str | None = None
    client_key: str | None = None
    strict_x509: bool = False
    profile: str | None = None
    allowed_hosts: list[str] | None = None
    sources: list[str] = field(default_factory=list)

    @property
    def api_key(self) -> str | None:
        return (os.environ.get(self.api_key_env) or "").strip() or None

    @property
    def is_tls(self) -> bool:
        return urlsplit(self.base_url).scheme == "https"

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
    for key in PATHS:
        if out.get(key):
            # Relative paths are relative to the config file, not the shell's folder.
            out[key] = str(base / Path(os.path.expandvars(out[key])).expanduser())
    return out


def _merge(into: dict, layer: dict) -> None:
    # A key belongs to its certificate: never pair a new cert with an inherited key.
    if "client_cert" in layer and "client_key" not in layer:
        into.pop("client_key", None)
    into.update(layer)


def load(flags: dict | None = None, profile: str | None = None) -> Config:
    merged: dict = {}
    profiles: list[tuple[str, dict]] = []
    sources: list[str] = []
    allowed_hosts = None
    chosen = None

    for path, managed in ((managed_path(), True), (user_path(), False)):
        if not path.exists():
            if not managed and os.environ.get("LLMC_CONFIG"):
                raise ConfigError(f"LLMC_CONFIG points to a missing file: {path}")
            continue
        data = _read(path)
        sources.append(str(path))
        policy = data.pop("policy", None)
        if policy is not None:
            if not managed:
                raise ConfigError(f"{path}: [policy] is only valid in {managed_path()}")
            hosts = policy.get("allowed_hosts") if isinstance(policy, dict) else None
            if (
                not isinstance(hosts, list)
                or set(policy) != {"allowed_hosts"}
                or not all(isinstance(h, str) for h in hosts)
            ):
                raise ConfigError(f"{path}: [policy] must contain only a list, allowed_hosts")
            allowed_hosts = hosts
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
        for key in ("base_url", "model", *PATHS)
        if (value := os.environ.get(f"LLMC_{key.upper()}"))
    }
    if env:
        sources.append("environment")
    _merge(merged, env)
    _merge(merged, {k: v for k, v in (flags or {}).items() if v is not None})

    return Config(**merged, profile=chosen, allowed_hosts=allowed_hosts, sources=sources)
