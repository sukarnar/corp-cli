"""Connection and certificate checks, shown by "llmc doctor" and the GUI."""

from __future__ import annotations

import ssl
import time
from collections.abc import Iterator

from .client import Client
from .errors import LlmcError


def _name(rdns) -> str:
    parts = dict(pair for rdn in rdns for pair in rdn)
    return parts.get("commonName") or parts.get("organizationName") or "(no name)"


def settings(cfg) -> Iterator[tuple[str, str]]:
    yield "Config", ", ".join(cfg.sources) or "built-in defaults"
    yield "Profile", cfg.profile or "(none)"
    yield "Server", cfg.base_url
    where = f"{cfg.api_key_env}, sent in the {cfg.api_key_header} header"
    yield "API key", f"set ({where})" if cfg.api_key else f"not set ({cfg.api_key_env})"
    speech = cfg.for_audio()
    if speech is not cfg:
        key = "set" if speech.api_key else "not set"
        yield "Speech", f"{speech.base_url}, key {key} ({speech.api_key_env}); not checked here"
    if cfg.is_tls or speech.is_tls:
        trust = [] if cfg.ca_only else ["system store"]
        yield "Trusted CAs", " + ".join(trust + ([cfg.ca_bundle] if cfg.ca_bundle else []))
        yield "Client cert", cfg.client_cert or "(none)"


def connection(client: Client) -> Iterator[tuple[str, str]]:
    """Connect and describe the result. Raises LlmcError after the last useful line."""
    failure = None
    models: list[str] = []
    wanted = list(dict.fromkeys(filter(None, [client.cfg.model, *client.cfg.models])))
    each: list[tuple[str, str]] = []
    other: list[str] = []
    try:
        if client.cfg.per_model and wanted:
            for name in wanted:
                try:
                    found = client.models_at(name)
                    real = client.real_name(name)
                    if real in found:
                        each.append((name, "answers" if real == name else f"answers as {real}"))
                    else:
                        other.append(name)
                        each.append((name, f"answers, but calls itself {', '.join(found) or '(nothing)'}"))
                except LlmcError as e:
                    each.append((name, f"failed: {e}"))
                    failure = failure or e
        else:
            models = client.models()
    except LlmcError as e:
        failure = e
    if info := client.tls_info:
        cert = info["cert"]
        days = int((ssl.cert_time_to_seconds(cert["notAfter"]) - time.time()) // 86400)
        yield "TLS", f"{info['version']}, certificate and host name verified"
        yield "Server cert", f"{_name(cert['subject'])}, issued by {_name(cert['issuer'])}"
        soon = " - RENEW SOON" if days < 30 else ""
        yield "Expires", f"{cert['notAfter']} ({days} days){soon}"
    elif not client.cfg.is_tls:
        yield "TLS", "not used (plain http)"
    yield from each
    sizes = {name: client.known_size(name) for name in wanted or models[:1]}
    if any(sizes.values()):
        source = "from the configuration" if client.cfg.context else "says the server"
        told = ", ".join(f"{name}: {size:,}" for name, size in sizes.items() if size)
        yield "Context", f"{told} tokens, {source}"
    if failure:
        raise failure
    if each:
        if other:
            raise LlmcError(
                f"the server uses another name than {', '.join(map(client.real_name, other))}",
                "It may refuse requests under your name. See \"One address per model\" in the README.",
            )
        return
    yield "Models", ", ".join(models) or "(none)"
    if missing := [name for name in wanted if client.real_name(name) not in models]:
        raise LlmcError(f"configured model {', '.join(map(repr, missing))} is not on this server")
