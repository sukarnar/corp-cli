"""The part of the Settings page about the server, its certificates and its models.

As with connections, "check" tries a change and shows the lines that would differ. There is
no switch for the certificate checks or for plain http, and the API key itself is neither
shown nor stored: only the name of the environment variable that holds it.
"""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import MISSING, dataclass, fields, replace
from typing import TYPE_CHECKING

from . import config, doctor, tls
from .client import Client
from .errors import LlmcError

if TYPE_CHECKING:
    from .gui import Session


@dataclass(frozen=True)
class Field:
    key: str  # also the setting
    label: str
    form: str = "text"  # "lines", "text" or "tick"
    about: str = ""
    example: str = ""
    add: bool = True


@dataclass(frozen=True)
class Group:
    title: str
    about: str
    fields: tuple[Field, ...]


GROUPS = {
    "server": Group("Model server", "Your questions, files, tool results and the API key go to this server.", (
        Field("base_url", "Address", about="Including /v1. If each model has its own address, put {model} where its name goes.", example="https://llm.example.com/v1"),
        Field("api_key_env", "Environment variable with the API key", about="Only the name of the variable. Never enter the key itself here.", example="LLMC_API_KEY"),
        Field("api_key_header", "Header for the API key", about="Usually Authorization. Some servers want api_key, api-key or x-api-key.", example="Authorization"),
    )),
    "certificates": Group("Certificates", "Certificates and host names are always checked.", (
        Field("ca_bundle", "Certificate of your company's CA", about="A .pem, .crt or .cer file. Leave it empty if Windows already trusts the server.", example=r"C:\certs\corp-root.pem"),
        Field("ca_only", "Trust only this one, not those that Windows trusts", "tick"),
        Field("client_cert", "Your client certificate", about="Only if the server asks for one: a .pem, .pfx or .p12 file.", example=r"C:\certs\me.pem"),
        Field("client_key", "Its private key", about="Only if the key is in a file of its own.", example=r"C:\certs\me.key"),
    )),
    "models": Group("Models", "The models you can choose from.", (
        Field("models", "Models", "lines", "One per line. Leave it empty to ask the server. If the address uses another name than the model has, write: gemma = /genai/gemma-4-31B", "gemma-4-31B"),
        Field("model", "Chosen at the start", about="Leave it empty for the first of the list."),
        Field("image_model", "For pictures"),
        Field("audio_model", "For speech"),
        Field("audio_base_url", "Address of the speech server", about="Only if it is another one than the model server.", example="https://speech.example.com/transcribe"),
    )),
}  # fmt: skip
DEFAULTS = {f.name: f.default for f in fields(config.Config) if f.default is not MISSING}


def shown(key: str, cfg: config.Config) -> object:
    """A setting as the form shows it."""
    if key == "models":
        return [name if (real := cfg.model_names.get(name, name)) == name else f"{name} = {real}" for name in cfg.models]
    value = getattr(cfg, key)
    return bool(value) if isinstance(DEFAULTS.get(key), bool) else value or ""


def _given(field: Field, value: object) -> object:
    """What the form says, in the same shape as from shown()."""
    if field.form == "tick":
        return bool(value)
    lines = [" ".join(line.split()) if field.form == "lines" else line.strip().strip('"').strip() for line in str(value or "").splitlines()]
    lines = list(dict.fromkeys(line for line in lines if line))
    if field.form == "lines":
        return lines
    if len(lines) > 1:
        raise LlmcError(f"{field.label}: give one line only")
    return lines[0] if lines else ""


def _stored(key: str, value: object) -> object:
    """What to write in the file, or None to take the setting out."""
    if key != "models":
        return value if value not in ("", False) else None
    pairs = [[part.strip() for part in line.split(" = ", 1)] for line in value]
    if not all(all(pair) for pair in pairs) or len({pair[0] for pair in pairs}) < len(pairs):
        raise LlmcError("Models: each line must be a name, or: short name = name on the server")
    if any(len(pair) == 2 for pair in pairs):
        return {pair[0]: pair[-1] for pair in pairs}
    return [pair[0] for pair in pairs] or None


class ServerSettings:
    def __init__(self, session: Session):
        self.session = session

    def load(self, data: dict | None = None, overrides: bool = True) -> config.Config:
        """The configuration as the file has it now, or as it would be with other contents."""
        used = self.session.cfg
        return config.load(used.given if overrides else None, used.profile, data, overrides)

    def client(self, cfg: config.Config) -> Client:
        """Raises LlmcError if the settings cannot work at all. Never asks for a password:
        the question would wait in a terminal that nobody looks at."""
        cfg = replace(cfg)  # a request that is under way keeps its settings
        old = self.session.client
        try:
            made = Client(cfg, ask=False)
        except tls.PasswordNeeded:
            if not old.context or any(getattr(cfg, key) != getattr(old.cfg, key) for key in config.TLS_SETTINGS):
                raise
            made = Client(cfg, context=old.context)  # typed when llmc was started
        made.for_audio()
        return made

    def show(self, problem: bool) -> list[dict]:
        used, now = self.session.cfg, None
        if not problem:
            try:
                now, in_files = self.load(), self.load(overrides=False)
            except LlmcError as e:
                return [{"problem": f"{e}" + (f" {e.hint}" if e.hint else "")}]
        else:
            in_files = used
        groups = []
        for name, group in GROUPS.items():
            groups.append({
                "kind": name, "title": group.title, "about": group.about, "fields": [vars(f) for f in group.fields],
                "values": {f.key: shown(f.key, in_files) for f in group.fields},
                "over": {f.key: f"Now {shown(f.key, now) or 'empty'}, from {self._from(f.key)}" for f in group.fields
                         if now and shown(f.key, now) != shown(f.key, in_files) and self._from(f.key)},
                "stale": bool(now) and any(shown(f.key, now) != shown(f.key, used) for f in group.fields),
                "notes": self._notes(name, used), "editable": bool(now), "problem": "",
            })  # fmt: skip
        return groups

    def _notes(self, name: str, cfg: config.Config) -> list[str]:
        if name != "server":
            return []
        out = [f"Profile: {cfg.profile}"] if cfg.profile else []
        if cfg.api_key:
            return [*out, f"The API key is set in {cfg.api_key_env}."]
        return [*out, f"No API key is set in {cfg.api_key_env}. If the server wants one, set the variable in Windows and start llmc again."]

    def _from(self, key: str) -> str:
        """What wins over the configuration file, if anything."""
        if self.session.cfg.given.get(key) is not None:
            return "an option that llmc was started with"
        variable = f"LLMC_{key.upper()}"
        return f"the environment variable {variable}" if key in config.FROM_ENVIRONMENT and os.environ.get(variable) else ""

    def changes(self, kind: str, given: dict, data: dict) -> tuple[list, dict]:
        """((table, setting, value) for the file, and what the form wants) for all that differs."""
        in_files, profile = self.load(overrides=False), self.session.cfg.profile
        place = ("profiles", profile) if profile in data.get("profiles", {}) else ()
        out, wanted = [], {}
        for field in GROUPS[kind].fields:
            value = _given(field, given.get(field.key))
            if value == shown(field.key, in_files):
                continue
            if field.key == "base_url" and not value:
                raise LlmcError("Give the address of the server.")
            if field.key == "api_key_env" and value and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", value):
                raise LlmcError(f"{field.label}: this is not the name of a variable", "Never enter the key itself here. Put it in a variable such as LLMC_API_KEY.")
            stored = _stored(field.key, value)
            if field.form == "tick" and stored is None:
                stored = False
            table = (*place, "tls") if field.key in config.TLS_SETTINGS else place
            out.append((table, field.key, stored))
            wanted[field.key] = value
        return out, wanted

    def attempt(self, text: str, wanted: dict) -> dict:
        """Connect with the settings in this text. Raises LlmcError if they cannot be used."""
        s, cfg = self.session, self.load(tomllib.loads(text))
        client = self.client(replace(cfg, read_timeout=min(cfg.read_timeout, 30)))
        notes, lines, problem = [], [], ""
        labels = {f.key: f.label for group in GROUPS.values() for f in group.fields}
        for key, value in wanted.items():
            now = shown(key, cfg)
            if now == value or (not value and (key == "model" or now == (DEFAULTS.get(key) or ""))):
                continue
            why = self._from(key) or "another part of the configuration, such as a profile or the file from IT"
            notes.append(f"{labels[key]}: this will have no effect. It is {now or 'empty'}, from {why}.")
        if cfg.models and cfg.model not in cfg.models:
            notes.append(f"{cfg.model} is chosen at the start, but not in the list of models.")
        if wanted.keys() & config.TLS_SETTINGS.keys() and not client.context:
            tls.build_context(cfg, ask=False)  # finds a wrong file, although the server does not need it
            notes.append("The address begins with http://, so the certificates are not used.")
        if wanted.get("api_key_env") and not cfg.api_key:
            notes.append(f"The variable {cfg.api_key_env} is not set. Set it in Windows, and start llmc again.")
        if wanted.get("audio_base_url"):
            notes.append("The speech server was not tried. Use Speak in a chat to try it.")
        if cfg.base_url != s.cfg.base_url and s.messages:
            notes.append(f"Your next message in the open chat sends all of it to {cfg.base_url}. Choose New chat first if you do not want that.")
        try:
            for line in doctor.connection(client):
                lines.append(line)
        except LlmcError as e:
            problem = f"{e}" + (f" ({e.hint})" if e.hint else "")
            if any(name == "Models" for name, _ in lines):  # it answered, but has other models
                notes.append(f"{problem[0].upper()}{problem[1:]}. Choose another one under Models.")
                problem = ""
        return {"problem": problem, "notes": notes, "lines": lines}

    def models(self) -> str:
        """The names of the models that the server has."""
        names = self.session.client.fresh().models()
        return "\n".join(names) or "(none)"
