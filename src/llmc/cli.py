from __future__ import annotations

import argparse
import re
import ssl
import sys
import time
from pathlib import Path

from . import __version__, config
from .client import Client
from .errors import ConfigError, LlmcError

# Model output is untrusted: drop control characters that could drive the terminal.
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")

CHAT_HELP = """\
/clear         forget the conversation
/model NAME    switch model
/exit          leave (or Ctrl+Z then Enter on Windows, Ctrl+D elsewhere)
Ctrl+C         stop the current reply"""


def note(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


def build_parser() -> argparse.ArgumentParser:
    conn = argparse.ArgumentParser(add_help=False)
    g = conn.add_argument_group("connection")
    g.add_argument("--profile", help="named profile from the config file")
    g.add_argument("--base-url", help="server URL, for example https://llm.corp.example/v1")
    g.add_argument("--ca", dest="ca_bundle", metavar="FILE", help="extra CA certificate to trust")
    g.add_argument("--ca-only", action="store_true", default=None, help="trust only --ca")
    g.add_argument("--cert", dest="client_cert", metavar="FILE", help="client certificate (PEM/PFX)")
    g.add_argument("--key", dest="client_key", metavar="FILE", help="client private key (PEM)")

    gen = argparse.ArgumentParser(add_help=False)
    gen.add_argument("-m", "--model")
    gen.add_argument("-s", "--system", help="system prompt")
    gen.add_argument("-t", "--temperature", type=float)
    gen.add_argument("--max-tokens", type=int)
    gen.add_argument("--show-thinking", action="store_true", help="print model reasoning to stderr")

    p = argparse.ArgumentParser(prog="llmc", description="CLI for local and self-hosted LLMs.")
    p.add_argument("--version", action="version", version=f"llmc {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    ask = sub.add_parser("ask", parents=[conn, gen], help="ask one question; piped input is included")
    ask.add_argument("prompt", nargs="*")
    ask.add_argument("-f", "--file", action="append", default=[], help="attach a text file")
    ask.set_defaults(run=cmd_ask)

    sub.add_parser("chat", parents=[conn, gen], help="interactive chat").set_defaults(run=cmd_chat)
    sub.add_parser("models", parents=[conn], help="list models").set_defaults(run=cmd_models)
    sub.add_parser(
        "doctor", parents=[conn], help="check config, certificates and connection"
    ).set_defaults(run=cmd_doctor)

    cfg = sub.add_parser("config", parents=[conn], help="create or show the configuration")
    cfg.add_argument("action", choices=["init", "show", "path"])
    cfg.set_defaults(run=cmd_config)
    return p


def load_config(args: argparse.Namespace) -> config.Config:
    keys = ("base_url", "ca_bundle", "ca_only", "client_cert", "client_key", "model", "system")
    return config.load({k: getattr(args, k, None) for k in keys}, args.profile)


def read_text(data: bytes, name: str) -> str:
    # PowerShell's ">" writes UTF-16 with a byte order mark.
    encoding = "utf-16" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig"
    try:
        return data.decode(encoding)
    except UnicodeDecodeError:
        raise LlmcError(f"{name} is not a UTF-8 or UTF-16 text file") from None


def print_reply(client: Client, model: str, messages: list[dict], args) -> str:
    parts: list[str] = []
    status = False
    thinking = False
    interactive = sys.stdout.isatty() and sys.stderr.isatty()

    def clear_status() -> None:
        nonlocal status
        if status:
            print("\r             \r", end="", file=sys.stderr, flush=True)
            status = False

    if interactive:
        print("(working...)", end="", file=sys.stderr, flush=True)
        status = True
    try:
        stream = client.chat(
            model, messages, temperature=args.temperature, max_tokens=args.max_tokens
        )
        for kind, text in stream:
            shown = CONTROL.sub("", text) if sys.stdout.isatty() else text
            if kind == "thinking":
                if args.show_thinking:
                    clear_status()
                    thinking = True
                    print(CONTROL.sub("", text), end="", file=sys.stderr, flush=True)
            elif kind == "truncated":
                clear_status()
                note("\n[reply cut off at the token limit]")
            else:
                clear_status()
                if thinking:
                    note("\n---")
                    thinking = False
                parts.append(text)
                print(shown, end="", flush=True)
    finally:
        clear_status()
        if parts and not parts[-1].endswith("\n"):
            print(flush=True)
    if not parts:
        note("[the model returned no text]")
    return "".join(parts)


def cmd_ask(args) -> int:
    sections = [" ".join(args.prompt)] if args.prompt else []
    for name in args.file:
        try:
            data = Path(name).read_bytes()
        except OSError as e:
            raise LlmcError(f"cannot read {name}: {e.strerror or e}") from None
        sections.append(f"File {Path(name).name}:\n\n{read_text(data, name)}")
    if sys.stdin and not sys.stdin.isatty():
        piped = read_text(sys.stdin.buffer.read(), "piped input")
        if piped.strip():
            sections.append(piped)
    if not sections:
        raise ConfigError("nothing to ask", 'Try: llmc ask "your question"')

    cfg = load_config(args)
    client = Client(cfg)
    messages = [{"role": "system", "content": cfg.system}] if cfg.system else []
    messages.append({"role": "user", "content": "\n\n".join(sections)})
    return 0 if print_reply(client, client.pick_model(), messages, args) else 1


def cmd_chat(args) -> int:
    cfg = load_config(args)
    client = Client(cfg)
    model = client.pick_model()
    start = [{"role": "system", "content": cfg.system}] if cfg.system else []
    messages = list(start)
    note(f"{model} at {cfg.base_url}. /help for commands. Nothing is saved to disk.")
    while True:
        try:
            line = input("\n> ").strip()
        except (EOFError, KeyboardInterrupt):
            note("")
            return 0
        if not line:
            continue
        if line.startswith("/"):
            command, _, arg = line.partition(" ")
            if command in ("/exit", "/quit"):
                return 0
            if command == "/clear":
                messages = list(start)
                note("Conversation cleared.")
            elif command == "/model" and arg.strip():
                model = arg.strip()
                note(f"Now using {model}.")
            else:
                note(CHAT_HELP)
            continue
        messages.append({"role": "user", "content": line})
        try:
            reply = print_reply(client, model, messages, args)
        except KeyboardInterrupt:
            note("[stopped; this turn was dropped]")
            reply = ""
        except LlmcError as e:
            show_error(e)
            reply = ""
        if reply:
            messages.append({"role": "assistant", "content": reply})
        else:
            messages.pop()  # keep user and assistant turns alternating


def cmd_models(args) -> int:
    for name in Client(load_config(args)).models():
        print(name)
    return 0


def cmd_config(args) -> int:
    path = config.user_path()
    if args.action == "path":
        print(path)
    elif args.action == "init":
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with path.open("x", encoding="utf-8") as f:
                f.write(config.TEMPLATE)
        except FileExistsError:
            raise ConfigError(f"{path} already exists; not overwriting it") from None
        print(f"Created {path}")
    else:
        cfg = load_config(args)
        for key, value in vars(cfg).items():
            print(f"{key} = {value!r}")
        print(f"api_key = {'(set)' if cfg.api_key else '(not set)'}")
    return 0


def _name(rdns) -> str:
    parts = dict(pair for rdn in rdns for pair in rdn)
    return parts.get("commonName") or parts.get("organizationName") or "(no name)"


def cmd_doctor(args) -> int:
    cfg = load_config(args)
    print(f"Config       {', '.join(cfg.sources) or 'built-in defaults'}")
    print(f"Profile      {cfg.profile or '(none)'}")
    print(f"Server       {cfg.base_url}")
    print(f"API key      {'set' if cfg.api_key else 'not set'} ({cfg.api_key_env})")
    if cfg.is_tls:
        trust = [] if cfg.ca_only else ["system store"]
        print(f"Trusted CAs  {' + '.join(trust + ([cfg.ca_bundle] if cfg.ca_bundle else []))}")
        print(f"Client cert  {cfg.client_cert or '(none)'}")
    client = Client(cfg)
    try:
        models = client.models()
    finally:
        if info := client.tls_info:
            cert = info["cert"]
            expires = ssl.cert_time_to_seconds(cert["notAfter"])
            days = int((expires - time.time()) // 86400)
            print(f"TLS          {info['version']}, certificate and host name verified")
            print(f"Server cert  {_name(cert['subject'])}, issued by {_name(cert['issuer'])}")
            print(f"Expires      {cert['notAfter']} ({days} days)" + (" - RENEW SOON" if days < 30 else ""))
        elif not cfg.is_tls:
            print("TLS          not used (plain http)")
    print(f"Models       {', '.join(models) or '(none)'}")
    if cfg.model and cfg.model not in models:
        raise LlmcError(f"configured model {cfg.model!r} is not on this server")
    print("OK")
    return 0


def show_error(e: LlmcError) -> None:
    sys.stdout.flush()  # keep the order right when output is piped
    note(f"error: {CONTROL.sub('', str(e))}")
    if e.hint:
        note(f"  hint: {CONTROL.sub('', e.hint)}")


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    args = build_parser().parse_args(argv)
    try:
        return args.run(args)
    except LlmcError as e:
        show_error(e)
        return e.exit_code
    except KeyboardInterrupt:
        note("\ninterrupted")
        return 130


if __name__ == "__main__":
    sys.exit(main())
