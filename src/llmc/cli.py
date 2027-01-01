from __future__ import annotations

import argparse
import json
import sys
import textwrap
import time
from pathlib import Path

from . import __version__, activity, agent, agents, checklist, checks, coding, config, context, doctor, documents, evals, installer, library, notes, office, onboard, project, schedule, share, skills, store, symbols, usage
from .client import Client
from .errors import ConfigError, LlmcError
from .mcp import Hub
from .structured import AnswerError, Format
from .text import clean, read_text
from .tools import Toolbox

CHAT_COMMANDS = (
    "/exit", "/quit", "/clear", "/model", "/tools", "/skills", "/agents", "/agent", "/help", "/history",
    "/resume", "/prompts", "/prompt", "/save", "/export", "/compact", "/context",
    "/mode", "/changes", "/undo", "/keep", "/continue",
)  # fmt: skip
CHAT_HELP = """\
/clear         start a new chat
/history       list saved chats; "/history WORDS" finds those with all the words
/resume [ID]   continue a saved chat; without ID the latest
/save NAME     save your last message as a prompt
/export FILE   save the last answer as a Word (.docx) or Excel (.xlsx) file
/prompts       list saved prompts
/prompt NAME [TEXT]  send a saved prompt, followed by TEXT
/compact [TEXT]  replace the chat by a summary, to free space; TEXT: what matters most
/context       show how much of the model's context the chat fills
/model [NAME]  switch model; without NAME list the models
/tools         list tools
/skills        list skills
/agents        list agents
/agent NAME    switch agent, keeping the conversation; "/agent none" for no agent
/mode NAME     switch to chat (no tools), agent (tools) or code (change files after a plan)
/changes       show what was changed in Code mode
/undo [FILE]   undo the changes of one file, or all of them
/keep [FILE]   accept changes, so that /undo leaves them alone
/continue      go on after the limit of steps for one request
/SKILL [TEXT]  use a skill, for example: /code-review src/app.py
/exit          leave (or Ctrl+Z then Enter on Windows, Ctrl+D elsewhere)
Ctrl+C         stop the current reply"""


def note(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


def build_parser() -> argparse.ArgumentParser:
    conn = argparse.ArgumentParser(add_help=False)
    g = conn.add_argument_group("connection")
    g.add_argument("--profile", help="named profile from the config file")
    g.add_argument("--base-url", help="server URL, for example https://llm.corp.example/v1")
    g.add_argument("--api-key-header", metavar="NAME", help="header for the key; default: Authorization")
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
    gen.add_argument("--show-usage", action="store_true", help="print token counts to stderr")

    gen.add_argument("--agent", metavar="NAME", help="use a named agent, with its own tools")
    how = gen.add_mutually_exclusive_group()
    how.add_argument(
        "--mode", choices=coding.MODES,
        help="chat: no tools; agent: tools, the same as --tools; code: change files after you agree to a plan",
    )  # fmt: skip
    how.add_argument(
        "--tools", dest="use_tools", action=argparse.BooleanOptionalAction, default=None,
        help="let the model use tools; it asks before changing or running anything",
    )  # fmt: skip
    gen.add_argument(
        "--allow", action="append", default=[], metavar="TOOL",
        help="let this tool run without asking (repeatable)",
    )  # fmt: skip
    gen.add_argument(
        "--no-history", dest="history", action="store_false", default=None,
        help="do not save this chat",
    )  # fmt: skip

    p = argparse.ArgumentParser(prog="llmc", description="CLI for local and self-hosted LLMs.")
    p.add_argument("--version", action="version", version=f"llmc {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    ask = sub.add_parser("ask", parents=[conn, gen], help="ask one question; piped input is included")
    ask.add_argument("prompt", nargs="*")
    ask.add_argument("-f", "--file", action="append", default=[], help="attach a text, Word, Excel or PDF file")
    ask.add_argument("--skill", help="use a skill")
    ask.add_argument("--prompt", dest="saved_prompt", metavar="NAME", help="start with a saved prompt")
    ask.add_argument("--json", action="store_true", help="answer with JSON only, for scripts")
    ask.add_argument("--schema", metavar="FILE", help="answer with JSON that fits this JSON schema")
    ask.add_argument("--save-as", metavar="TITLE", help="save this as a chat, also when run by a script")
    ask.set_defaults(run=cmd_ask)

    chat = sub.add_parser("chat", parents=[conn, gen], help="interactive chat")
    chat.add_argument(
        "--resume", nargs="?", const="", metavar="ID", help="continue a saved chat; default: the latest"
    )
    chat.set_defaults(run=cmd_chat)
    gui = sub.add_parser("gui", parents=[conn, gen], help="open the graphical interface")
    gui.add_argument("--port", type=int, default=0, help="port on this computer; default: any free one")
    gui.add_argument("--resume", metavar="ID", help="open a saved chat")
    how = gui.add_mutually_exclusive_group()
    how.add_argument("--no-browser", action="store_true", help="print the address, do not open it")
    how.add_argument("--app", action="store_true", help="open a window of its own; closing it quits llmc")
    how.add_argument(
        "--shortcut",
        action="store_true",
        help="put an icon on the Windows desktop that opens this window, with the other options given here",
    )
    gui.set_defaults(run=cmd_gui)
    image = sub.add_parser("image", parents=[conn], help="make a picture with an image model")
    image.add_argument("prompt", nargs="*", help="what to draw; or pipe the text in")
    image.add_argument("-m", "--image-model", "--model", help="default: image_model in the configuration")
    image.add_argument("-o", "--output", metavar="FILE", help="default: image-DATE-TIME in this folder")
    image.add_argument("-n", "--count", type=int, default=1, help="number of pictures; default: 1")
    image.add_argument("--size", metavar="WxH", help="for example 1024x1024; default: the server's")
    image.add_argument("--replace", action="store_true", help="replace existing files")
    image.set_defaults(run=cmd_image)
    audio = sub.add_parser("transcribe", parents=[conn], help="turn a recording into text")
    audio.add_argument("file", help="the recording, such as meeting.mp3")
    audio.add_argument("-m", "--audio-model", "--model", help="default: audio_model in the configuration")
    audio.add_argument("-o", "--output", metavar="FILE", help="save the text; default: print it")
    audio.add_argument("--language", metavar="CODE", help="such as en or de; default: the server detects it")
    audio.add_argument("--replace", action="store_true", help="replace an existing file")
    audio.set_defaults(run=cmd_transcribe)
    meeting = sub.add_parser("notes", parents=[conn], help="write meeting notes from a recording or a transcript")
    meeting.add_argument(
        "files", nargs="+", metavar="FILE",
        help="recordings, or transcripts such as .vtt, .docx or .txt; several are taken as one meeting, in this order",
    )  # fmt: skip
    meeting.add_argument("-o", "--output", metavar="FILE", help="save as .docx, .xlsx, .md or .txt; default: print")
    meeting.add_argument("--transcript", metavar="FILE", help="also save what was said, as text")
    meeting.add_argument("--about", metavar="TEXT", default="", help="what the model should know, such as the date and who took part")
    meeting.add_argument("-m", "--model", help="the model that writes the notes")
    meeting.add_argument("--audio-model", help="the speech model; default: audio_model in the configuration")
    meeting.add_argument("--language", metavar="CODE", help="spoken language, such as en or de; default: the server detects it")
    meeting.add_argument("--max-tokens", type=int)
    meeting.add_argument("--no-history", dest="history", action="store_false", default=None, help="do not save this as a chat")
    meeting.add_argument("--replace", action="store_true", help="replace existing files")
    meeting.set_defaults(run=cmd_notes)
    models = sub.add_parser("models", parents=[conn], help="list models")
    models.add_argument("--all", action="store_true", help="ask the server, even if you configured a list")
    models.set_defaults(run=cmd_models)
    sub.add_parser("tools", parents=[conn], help="list tools").set_defaults(run=cmd_tools)
    sub.add_parser("mcp", parents=[conn], help="check MCP servers").set_defaults(run=cmd_mcp)
    sub.add_parser("agents", parents=[conn], help="list agents").set_defaults(run=cmd_agents)
    sub.add_parser("skills", parents=[conn], help="list skills").set_defaults(run=cmd_skills)
    add = sub.add_parser("add", help="install or update ready-made agents")
    add.add_argument("names", nargs="*", metavar="AGENT", help="default: list them")
    add.add_argument("--update", action="store_true", help="update every ready-made agent you have")
    add.add_argument(
        "--replace", action="store_true",
        help="take the new files also where you changed them; keeps your settings and a copy of the old file",
    )  # fmt: skip
    add.set_defaults(run=cmd_add)
    give = sub.add_parser("share", parents=[conn], help="put agents and skills into one file for a colleague")
    give.add_argument("names", nargs="*", metavar="NAME", help="agents and skills; default: list them")
    give.add_argument("-o", "--output", type=Path, metavar="FILE", help="default: llmc-NAME.zip in the current folder")
    give.set_defaults(run=cmd_share)
    take = sub.add_parser("import", parents=[conn], help="look at a file with shared agents and skills, and install them")
    take.add_argument("file", type=Path)
    take.set_defaults(run=cmd_import)
    begin = sub.add_parser("setup", parents=[conn], help="set up llmc from a file of a colleague, or make such a file")
    begin.add_argument("file", nargs="?", type=Path, help="the file you got")
    begin.add_argument("--make", nargs="*", metavar="NAME", help="make a file from your own settings, with these agents and skills")
    begin.add_argument("-o", "--output", type=Path, metavar="FILE", help="with --make; default: llmc-setup.zip in the current folder")
    begin.set_defaults(run=cmd_setup)
    timed = sub.add_parser("schedule", parents=[conn], help="let an agent run at fixed times")
    timed.add_argument("action", nargs="?", default="list", choices=["list", "add", "show", "run", "pause", "resume", "remove"])
    timed.add_argument("name", nargs="?", help="a name for the schedule")
    timed.add_argument("--agent", metavar="NAME", help="the agent that does the work")
    timed.add_argument("--task", metavar="TEXT", help="what it should do")
    timed.add_argument("--at", nargs="+", metavar="HH:MM", help="one or more times")
    timed.add_argument("--days", default="workdays", help="workdays, daily, or a list such as mon,thu; default: workdays")
    timed.add_argument(
        "--allow", action="append", default=[], metavar="TOOL",
        help="let it use this tool without asking (repeatable); it cannot use others that need approval",
    )  # fmt: skip
    timed.add_argument(
        "--notify", choices=schedule.NOTIFY, default="always",
        help="when to show a message: always, only if the agent has something to report (needed), or never; default: always",
    )  # fmt: skip
    timed.add_argument("-m", "--model")
    timed.add_argument("--replace", action="store_true", help="replace an existing schedule")
    timed.set_defaults(run=cmd_schedule)
    test = sub.add_parser("test", parents=[conn], help="ask an agent your saved questions and check the answers")
    test.add_argument("names", nargs="*", metavar="AGENT", help="default: list the tests")
    test.add_argument("--all", action="store_true", help="test every agent that has tests")
    test.add_argument("--init", action="store_true", help="make a file with an example to fill in")
    test.add_argument("--only", metavar="TEXT", help="only tests with this text in their name")
    test.add_argument("--times", type=int, default=1, metavar="N", help="ask each question N times; every answer must pass")
    test.add_argument("--show", action="store_true", help="print the answers of tests that passed too")
    test.add_argument(
        "--allow", action="append", default=[], metavar="TOOL",
        help="let the agent really use this tool (repeatable); others that need approval are refused",
    )  # fmt: skip
    test.add_argument("-m", "--model")
    test.add_argument("-t", "--temperature", type=float)
    test.add_argument("--max-tokens", type=int)
    test.set_defaults(run=cmd_test)
    evaluate = sub.add_parser("eval", parents=[conn], help="measure what a skill adds, by doing tasks with and without it")
    evaluate.add_argument("name", nargs="?", metavar="SKILL", help="default: list the skills that have evals")
    evaluate.add_argument("--init", action="store_true", help="make a file with an example to fill in")
    evaluate.add_argument("--previous", action="store_true", help="compare with the skill as it was before your last changes")
    evaluate.add_argument("--find", action="store_true", help="do not name the skill, to see whether the model loads it by itself")
    evaluate.add_argument("--only", metavar="TEXT", help="only evals with this text in their id")
    evaluate.add_argument("--times", type=int, default=1, metavar="N", help="do each task N times on each side")
    evaluate.add_argument("--agent", metavar="NAME", help="the agent that does the tasks, with its tools; default: none")
    evaluate.add_argument("--grader", metavar="MODEL", help="the model that checks the results; default: the same model")
    evaluate.add_argument(
        "--allow", action="append", default=[], metavar="TOOL",
        help="let the model really use this tool (repeatable). Writing files in the temporary folder is always allowed",
    )  # fmt: skip
    evaluate.add_argument("-m", "--model")
    evaluate.add_argument("-t", "--temperature", type=float)
    evaluate.add_argument("--max-tokens", type=int)
    evaluate.set_defaults(run=cmd_eval)
    past = sub.add_parser("history", help="list, show or delete saved chats")
    past.add_argument("action", nargs="?", default="list", choices=["list", "show", "delete"])
    past.add_argument("words", nargs="*", metavar="ID", help="chats; for list: words to search for")
    past.add_argument("--all", action="store_true", help="with delete: delete every saved chat")
    past.set_defaults(run=cmd_history)
    used = sub.add_parser("usage", help="show how many tokens you used")
    used.add_argument("--days", type=int, default=30, help="how far back; default: 30")
    used.add_argument("--by", choices=["model", "agent", "day"], default="model", help="default: model")
    used.add_argument("--delete", action="store_true", help="delete the record")
    used.set_defaults(run=cmd_usage)
    done = sub.add_parser("activity", help="show which tools were used, and who approved them")
    done.add_argument("text", nargs="*", help="only calls that contain this text, such as a tool or file name")
    done.add_argument("--days", type=int, default=7, help="how far back; default: 7")
    done.add_argument("--agent", metavar="NAME", help="only calls of this agent")
    done.add_argument("--problems", action="store_true", help="only calls that failed, or were declined or stopped")
    done.add_argument("-n", "--count", type=int, default=50, help="the latest calls to show; default: 50")
    done.add_argument("--csv", metavar="FILE", help="write all of them to a file for Excel instead")
    done.add_argument("--delete", action="store_true", help="delete the record")
    done.set_defaults(run=cmd_activity)
    index = sub.add_parser("index", parents=[conn], help="prepare a folder of documents for searching")
    index.add_argument("folder", nargs="?", default=".", help="default: this folder")
    index.add_argument("--delete", action="store_true", help="delete the index of every folder, or of the one given")
    index.set_defaults(run=cmd_index)
    saved = sub.add_parser("prompts", help="list, show, save or delete saved prompts, or get the templates")
    saved.add_argument(
        "action", nargs="?", default="list", choices=["list", "show", "save", "delete", "update"],
        help="update: copy the templates that come with llmc to your saved prompts, or update them",
    )  # fmt: skip
    saved.add_argument("name", nargs="?", help="for update: a template, or several with a pattern such as db-*; default: all")
    saved.add_argument("text", nargs="*", help="for save; or pipe the text in. For update: more names")
    saved.add_argument("--replace", action="store_true", help="with save: replace an existing prompt; with update: also those you changed")
    saved.set_defaults(run=cmd_prompts)
    sub.add_parser(
        "doctor", parents=[conn], help="check config, certificates and connection"
    ).set_defaults(run=cmd_doctor)

    cfg = sub.add_parser("config", parents=[conn], help="create or show the configuration")
    cfg.add_argument("action", choices=["init", "show", "path"])
    cfg.set_defaults(run=cmd_config)
    return p


def load_config(args: argparse.Namespace) -> config.Config:
    mode = getattr(args, "mode", None)
    if mode:
        args.use_tools = mode != "chat"
        if mode == "code" and args.agent:
            raise ConfigError("Code mode has its own instructions and tools, so it cannot be used with --agent")
    keys = (
        "base_url", "ca_bundle", "ca_only", "client_cert", "client_key", "model", "system",
        "use_tools", "api_key_header", "history", "image_model", "audio_model",
    )  # fmt: skip
    return config.load({k: getattr(args, k, None) for k in keys}, args.profile)


def find_skills() -> dict[str, skills.Skill]:
    found, warnings = skills.discover()
    for warning in warnings:
        note(clean(f"warning: {warning}"))
    return found


def find_agents() -> dict[str, agents.Agent]:
    found, warnings = agents.discover()
    for warning in warnings:
        note(clean(f"warning: {warning}"))
    return found


_hub: Hub | None = None  # started when first needed, closed at the end of main


def get_hub(cfg: config.Config, persona: agents.Agent | None = None) -> Hub | None:
    """Start the MCP servers, unless the agent has no use for them."""
    global _hub
    if not cfg.mcp_servers:
        return None
    if persona and "run_agent" not in persona.tools:
        prefixes = tuple(f"{name}_" for name in cfg.mcp_servers)
        if not any(t.startswith(prefixes) for t in persona.tools):
            return None
    if not _hub:
        if sys.stderr.isatty():
            note(f"Starting MCP servers: {', '.join(cfg.mcp_servers)}")
        _hub = Hub(cfg)
        _hub.start()
        for warning in _hub.warnings():
            note(clean(f"warning: {warning}"))
    return _hub


def make_toolbox(cfg: config.Config, found: dict, args, crew: dict, persona=None, changes=None) -> Toolbox | None:
    """changes: for Code mode, where to keep what the model changes."""
    if changes:
        crew, absent = coding.helpers(cfg.code_agents, crew)
        if absent:
            note(clean(f"warning: {coding.missing(absent)}"))
        hub = None
        if "run_agent" not in cfg.disabled_tools:
            for helper in crew.values():  # starts the servers only if one of them needs them
                hub = hub or get_hub(cfg, helper)
        return Toolbox(cfg, found, tuple(args.allow), changes=changes, crew=crew, hub=hub)
    if persona:  # an agent cannot hand work to itself
        crew = {name: a for name, a in crew.items() if name != persona.name}
    if persona and args.use_tools is not False:  # an agent brings its own tools
        return Toolbox(
            cfg,
            found,
            tuple(args.allow),
            only=persona.tools,
            crew=crew,
            hub=get_hub(cfg, persona),
            folder=persona.folder,
            owner=persona.name,
        )
    if not persona and cfg.use_tools:
        return Toolbox(cfg, found, tuple(args.allow), crew=crew, hub=get_hub(cfg))
    if args.allow:
        raise ConfigError("--allow has no effect without --tools")
    return None


def show_tool(kind: str, value, prefix: str = "") -> None:
    if kind == "tool":
        summary = " ".join(value["arguments"].split())
        summary = summary[:100] + ("..." if len(summary) > 100 else "")
        note(clean(f"{prefix}[{value['name']} {summary}]"))
    else:
        _, outcome, result = value
        if outcome != "ok":
            note(clean(f"{prefix}[{outcome}] {result[:300]}"))


class Keeper:
    """Records the turns of a chat, and saves them unless saving is off."""

    def __init__(self, cfg: config.Config, on: bool, chat: store.Chat | None = None):
        self.cfg, self.on, self.chat = cfg, on, chat or store.Chat()
        self.model: str | None = None
        self.agent: str | None = None

    def begin(self, model: str, agent_name: str | None, text: str, files=(), skill=None) -> None:
        self.model, self.agent = model, agent_name
        self.chat.add({"type": "user", "text": text, "files": list(files), "skill": skill})
        self.save()  # now, so the prompt is kept even if the reply never comes

    def failed(self, e: LlmcError) -> None:
        self.chat.add({"type": "error", "text": str(e), "hint": e.hint})
        self.save()

    def save(self) -> None:
        if not self.on:
            return
        try:
            self.chat.save(self.cfg.base_url, self.model, self.agent)
        except OSError as e:
            self.on = False
            note(clean(f"warning: this chat is not being saved: {e}"))


def respond(
    client: Client, model: str, messages: list[dict], args, box: Toolbox | None, keep: Keeper,
    gauge: context.Gauge | None = None, quiet: bool = False, response_format: dict | None = None,
    pause: bool = False,
) -> bool:
    """Run one turn and print it. Return whether the model gave an answer.

    With a gauge, as in a chat, also say how full the context is.
    quiet: do not print the answer, and do not accept one that was cut off.
    pause: at the limit of steps, keep the work so far, so that it can be continued."""
    interactive = sys.stdout.isatty() and sys.stderr.isatty()
    status = thinking = answered = False
    last = ""
    steps = None  # of the checklist, as printed last
    total = usage.Total()

    def tidy() -> None:
        """Remove the status text and end an unfinished line."""
        nonlocal status, last
        if status:
            print("\r             \r", end="", file=sys.stderr, flush=True)
            status = False
        if last and not last.endswith("\n"):
            print(flush=True)
        last = ""

    events = agent.turn(
        client, model, messages, box, gauge, temperature=args.temperature, max_tokens=args.max_tokens,
        response_format=response_format, pause=pause,
    )  # fmt: skip
    if sys.stdout.isatty() and not response_format:  # scripts get exactly what the model wrote
        events = symbols.readable(events)
    try:
        for kind, value in events:
            if kind == "waiting":
                tidy()
                thinking = answered = False
                if interactive:
                    print("(working...)", end="", file=sys.stderr, flush=True)
                    status = True
            elif kind == "thinking":
                if args.show_thinking:
                    tidy()
                    thinking = True
                    print(clean(value), end="", file=sys.stderr, flush=True)
            elif kind == "text":
                if status or thinking:
                    tidy()
                if thinking:
                    note("\n---")
                    thinking = False
                answered = True
                keep.chat.add({"type": "text", "text": value})
                if quiet:
                    continue
                last = value
                print(clean(value) if sys.stdout.isatty() else value, end="", flush=True)
            elif kind == "truncated":
                tidy()
                if quiet:
                    raise AnswerError("the JSON was cut off at the token limit", "Raise --max-tokens, or ask for less.")
                note("\n[reply cut off at the token limit]")
            elif kind == "usage":
                total.add(value)
                usage.record(keep.cfg, value, keep.agent)
            elif kind == "trimmed":
                tidy()
                note(f"[{shortened(value)}]")
                keep.chat.add({"type": "note", "text": shortened(value)})
            elif kind == "paused":
                tidy()
                if quiet:
                    raise AnswerError("the model did not finish within the limit of steps", "Ask for less.")
                answered = True  # the work so far is worth remembering
                text = f"Paused after {value} steps. The work may not be finished."
                note(f"[{text}" + (" /continue goes on]" if gauge else "]"))
                keep.chat.add({"type": "paused", "text": text})
            elif kind == "tests":
                answered = True  # the changes are made, even if the model says nothing about them
                note(f"[{value}]")
                keep.chat.add({"type": "note", "text": value})
            elif kind == "checklist":
                tidy()
                for line in checklist.lines(value, steps):
                    note(clean(line))
                steps = value
                keep.chat.add({"type": kind, "steps": value})
            elif kind == "unticked":
                tidy()
                note(clean(f"[{value}]"))
                keep.chat.add({"type": "note", "text": value})
            elif kind == "tool":
                tidy()
                keep.chat.add(store.tool_event(kind, value))
                show_tool(kind, value)
            elif kind == "tool_done":
                keep.chat.add(store.tool_event(kind, value))
                show_tool(kind, value)
            elif kind == "helper":
                name, inner, detail = value
                keep.chat.add(store.tool_event(inner, detail, name))
                show_tool(inner, detail, f"  {name}: ")
    finally:
        tidy()
    if not answered:
        note("[the model returned no text]")
        keep.chat.add({"type": "note", "text": "The model returned no text."})
    if total and (args.show_usage or (gauge and interactive)):
        note(f"[{total}" + (f"; {fullness(client, model, messages, box, gauge)[0]}]" if gauge else "]"))
    return answered


def shortened(number: int) -> str:
    return f"Shortened {number} old tool result{'s' if number > 1 else ''} to save space."


def fullness(client: Client, model: str, messages, box, gauge: context.Gauge) -> tuple[str, bool]:
    """How full the context is, in words, and whether that is too much."""
    used, limit = gauge.tokens(messages, box.schemas() if box else None), client.known_size(model)
    return context.describe(used, limit), bool(limit and used > context.WARN_AT * limit)


def shorten_chat(client: Client, model: str, messages, args, keep: Keeper, gauge, focus: str) -> list[dict]:
    """The messages after /compact: a summary, or the same ones if that failed."""
    if sys.stderr.isatty():
        note("Writing a summary. Ctrl+C stops it.")
    try:
        for kind, value in context.compact(client, model, messages, gauge, focus, temperature=args.temperature):
            if kind == "usage":
                usage.record(keep.cfg, value, keep.agent)
            elif kind == "summary":
                summary, new = value
                event = {"type": "summary", "text": summary}
                keep.chat.add(event)
                print_log([event])
                before, after = gauge.tokens(messages), gauge.tokens(new)
                note(f"[the chat now takes about {after:,} tokens instead of {before:,}]")
                return new
    except KeyboardInterrupt:
        note("[stopped; the chat was not changed]")
    except LlmcError as e:
        show_error(e)
    return messages


def respond_json(client: Client, model: str, messages: list[dict], args, box, keep: Keeper, form: Format) -> bool:
    """Get an answer in this format and print it, with a second try if the first is wrong."""
    for last in (False, True):
        # Enforcing the format would keep the model from using tools. So it works with them
        # first, and only the second try, without tools, is enforced.
        tools = None if last else box
        option = None if tools and tools.tools else form.option()
        done = respond(client, model, messages, args, tools, keep, quiet=True, response_format=option)
        text = messages[-1]["content"] if done else ""
        value, problems = form.read(text) if done else (None, ["it is empty"])
        if not problems:
            if sys.stdout.isatty():
                print(clean(json.dumps(value, ensure_ascii=False, indent=2)))
            else:  # plain ASCII, which no console or pipe on Windows can garble
                print(json.dumps(value))
            return True
        if last:
            break
        if sys.stderr.isatty():
            note(clean(f"[the answer does not fit, asking again: {problems[0]}]"))
        if done:
            messages.append({"role": "user", "content": form.correction(problems)})
    if text:
        note(clean(f"The answer was: {text[:1000]}"))
    raise AnswerError(f"the model did not answer in the right format: {'; '.join(problems)}")


def cmd_ask(args) -> int:
    form = Format.load(args.schema) if args.schema else Format() if args.json else None
    cfg = load_config(args)
    crew = find_agents() if args.agent or cfg.use_tools else {}
    persona = agents.get(crew, args.agent) if args.agent else None
    found = find_skills() if args.skill or cfg.use_tools or persona else {}
    skill = skills.get(found, args.skill) if args.skill else None
    typed = " ".join(args.prompt)
    if args.saved_prompt:
        typed = store.prompt(args.saved_prompt, typed)
    sections = [typed] if typed else []
    for name in args.file:
        try:
            data = Path(name).read_bytes()
        except OSError as e:
            raise LlmcError(f"cannot read {name}: {e.strerror or e}") from None
        sections.append(f"File {Path(name).name}:\n\n{documents.read(data, name)}")
    if sys.stdin and not sys.stdin.isatty():
        piped = read_text(sys.stdin.buffer.read(), "piped input")
        if piped.strip():
            sections.append(piped)
    text = "\n\n".join(sections)
    if skill:
        text = skill.prompt(text)
    if not text:
        raise ConfigError("nothing to ask", 'Try: llmc ask "your question"')
    if form:
        text += f"\n\n{form.instructions()}"

    client = Client(cfg)
    changes = coding.Changes(Path.cwd()) if args.mode == "code" else None
    box = make_toolbox(cfg, found, args, crew, persona, changes)
    if sys.stderr.isatty():
        project_note(box)
    messages = agent.system_messages(cfg, box, persona) + [{"role": "user", "content": text}]
    model = args.model or (persona and persona.model) or client.pick_model()
    # Scripts would fill the history, so only questions asked by a person are saved.
    keep = Keeper(cfg, cfg.history and (is_person() or bool(args.save_as)))
    keep.chat.info.title = " ".join((args.save_as or "").split())[:80]
    names = [Path(name).name for name in args.file]
    keep.begin(model, persona and persona.name, typed, names, args.skill)
    if args.save_as and keep.chat.info.id:
        note(f"Saved as chat {keep.chat.info.id}")
    try:
        if form:
            done = respond_json(client, model, messages, args, box, keep, form)
        else:
            done = respond(client, model, messages, args, box, keep, pause=keep.on and is_person())
    except LlmcError as e:
        keep.failed(e)
        raise
    if done:
        keep.chat.messages = [m for m in messages if m["role"] != "system"]
    keep.save()
    if changes and (changed := changes.show()):
        note(clean(f"Changed files:\n{coding.summary(changed)}{tests_line(box)}"))
    paused = messages[-1].get("content") == coding.PAUSED
    if paused and keep.chat.info.id:
        mode = "" if persona or changes else " --mode agent"  # a chat does not remember that tools were on
        note(f"Go on with: llmc chat --resume {keep.chat.info.id}{mode}, then /continue")
    return 0 if done and (changes or not paused) else 1


def cmd_image(args) -> int:
    cfg = load_config(args)
    text = " ".join(args.prompt)
    if not text and sys.stdin and not sys.stdin.isatty():
        text = read_text(sys.stdin.buffer.read(), "piped input").strip()
    if not text:
        raise ConfigError("nothing to draw", 'Try: llmc image "a red bicycle" -m MODEL')
    if not cfg.image_model:
        raise ConfigError(
            "which image model?",
            'Name it with -m, or set image_model = "NAME" in the configuration file.',
        )
    if args.count < 1:
        raise ConfigError("--count must be at least 1")
    base = Path(args.output or time.strftime("image-%Y%m%d-%H%M%S"))

    def target(number: int, kind: str) -> Path:
        several = f"-{number}" if args.count > 1 or number > 1 else ""
        return base.with_name(f"{base.stem}{several}{base.suffix or kind}")

    # Checked first: making a picture can take minutes.
    if not base.parent.is_dir():
        raise ConfigError(f"the folder {base.parent} does not exist")
    if base.is_dir():
        raise ConfigError(f"{base} is a folder", "Give a file name, such as picture.png")
    if base.suffix and not args.replace:
        for number in range(1, args.count + 1):
            if target(number, "").exists():
                raise ConfigError(f"{target(number, '')} already exists", "Use --replace to replace it.")

    if sys.stderr.isatty():
        note("Making the picture. This can take minutes; Ctrl+C stops waiting.")
    number = 0
    for kind, value in Client(cfg).images(cfg.image_model, text, n=args.count, size=args.size):
        if kind != "image":
            continue
        number += 1
        found, data = value
        found = "." + found.replace("jpeg", "jpg")
        path = target(number, found)
        try:
            with path.open("wb" if args.replace else "xb") as f:
                f.write(data)
        except OSError as e:
            raise LlmcError(f"cannot write {path}: {e.strerror or e}") from None
        print(path)
        if path.suffix.lower().replace("jpeg", "jpg") != found:
            note(f"warning: the content of {path} is {found[1:].upper()}, whatever its name says")
    return 0


def check_target(name: str | None, replace: bool) -> Path | None:
    """The file to write, checked before work that can take minutes."""
    if not name:
        return None
    target = Path(name)
    if target.is_dir() or not target.parent.is_dir():
        raise ConfigError(f"cannot write {target}", "Give a file name in an existing folder.")
    if target.exists() and not replace:
        raise ConfigError(f"{target} already exists", "Use --replace to replace it.")
    return target


def save_result(target: Path, data: bytes, replace: bool) -> None:
    try:
        with target.open("wb" if replace else "xb") as f:
            f.write(data)
    except OSError as e:
        raise LlmcError(f"cannot write {target}: {e.strerror or e}") from None
    print(target)


def transcribed(client: Client, cfg: config.Config, name: str, data: bytes, language: str | None) -> str:
    """What is said in a recording."""
    text = ""
    for kind, value in notes.hear(client.for_audio(), cfg.audio_model, name, data, language=language):
        if kind == "text":
            text = value
        elif kind == "part" and sys.stderr.isatty():
            note(f"[part {value[0]} of {value[1]}]")
    return text


def cmd_notes(args) -> int:
    cfg = load_config(args)
    sounds = [name for name in args.files if notes.is_sound(name)]
    if sounds and not cfg.audio_model:
        raise ConfigError(
            "which speech model?",
            'Name it with --audio-model, or set audio_model = "NAME" in the configuration file.',
        )
    target, words = check_target(args.output, args.replace), check_target(args.transcript, args.replace)
    if target and words and target.resolve() == words.resolve():
        raise ConfigError("the notes and the transcript need different files")
    if target and target.suffix.lower() not in (".docx", ".xlsx", ".md", ".txt"):
        raise ConfigError(f"{target} must end with .docx, .xlsx, .md or .txt")
    if words and office.is_office(words.name):
        raise ConfigError("the transcript is saved as text", "Give it a name such as transcript.txt")
    contents = []
    for name in args.files:  # all of them first, to notice a wrong name at once
        try:
            data = Path(name).read_bytes()
        except OSError as e:
            raise LlmcError(f"cannot read {name}: {e.strerror or e}") from None
        if not data:
            raise ConfigError(f"{name} is empty")
        contents.append(data if name in sounds else documents.read(data, name))
    client = Client(cfg)
    model = args.model or client.pick_model()
    says = note if sys.stderr.isatty() else lambda text: None

    keep = Keeper(cfg, cfg.history)
    names = [Path(name).name for name in args.files]
    keep.chat.info.title = f"Notes: {', '.join(names)}"[:80]
    keep.begin(model, None, args.about or "Write meeting notes.", names)
    try:
        sources = []
        for name, content in zip(names, contents):
            if isinstance(content, bytes):
                says(f"Transcribing {name}. This can take minutes; Ctrl+C stops waiting.")
                content = transcribed(client, cfg, name, content, args.language)
                if not content:
                    note(clean(f"warning: no speech was found in {name}"))
                keep.chat.add({"type": "transcript", "name": name, "text": content or "(no speech found)"})
                keep.save()  # now, so a problem with the model does not cost the transcript
            sources.append((name, content))
        text = notes.join(sources)
        if words and text:
            save_result(words, f"{text}\n".encode("utf-8", "replace"), args.replace)
        says("Writing the notes")
        for kind, value in notes.write(client, model, text, args.about, max_tokens=args.max_tokens):
            if kind == "usage":
                usage.record(cfg, value, None)
            elif kind == "part":
                says(f"[reading part {value[0]} of {value[1]}]")
            elif kind == "notes":
                written = value
    except LlmcError as e:
        keep.failed(e)
        if keep.on and any(event["type"] == "transcript" for event in keep.chat.log):
            e.hint = f"{e.hint or ''} The transcript is kept: llmc history show {keep.chat.info.id}".strip()
        raise
    keep.chat.add({"type": "text", "text": written})
    keep.chat.messages = notes.memory(client, model, f"Write notes of the meeting in {', '.join(names)}.", text, written)
    keep.save()
    if not target:
        print(clean(written) if sys.stdout.isatty() else written)
    else:
        data = office.write(written, target.name) if office.is_office(target.name) else f"{written}\n".encode("utf-8", "replace")
        save_result(target, data, args.replace)
    if keep.on:
        says(f"To ask about the meeting: llmc chat --resume {keep.chat.info.id}")
    return 0


def cmd_transcribe(args) -> int:
    cfg = load_config(args)
    if not cfg.audio_model:
        raise ConfigError(
            "which speech model?",
            'Name it with -m, or set audio_model = "NAME" in the configuration file.',
        )
    source, target = Path(args.file), check_target(args.output, args.replace)
    try:
        data = source.read_bytes()
    except OSError as e:
        raise LlmcError(f"cannot read {source}: {e.strerror or e}") from None
    if not data:
        raise ConfigError(f"{source} is empty")
    if sys.stderr.isatty():
        note("Transcribing. This can take minutes; Ctrl+C stops waiting.")
    if args.base_url:  # names the server for this command
        cfg.audio_base_url = None
    text = transcribed(Client(cfg), cfg, source.name, data, args.language)
    if not text:
        note("[no speech found]")
        return 1
    if not target:
        print(clean(text) if sys.stdout.isatty() else text)
        return 0
    save_result(target, f"{text}\n".encode("utf-8", "replace"), args.replace)
    return 0


def is_person() -> bool:
    return bool(sys.stdin and sys.stdin.isatty() and sys.stdout.isatty())


def show_resumed(chat: store.Chat, cfg: config.Config) -> None:
    note(clean(f"Continuing {chat.info.id}: {chat.info.title}"))
    if warning := other_server(chat, cfg):
        note(f"warning: {warning}")
    start = max((i for i, e in enumerate(chat.log) if e["type"] == "user"), default=0)
    print_log(chat.log[start:])


def other_server(chat: store.Chat, cfg: config.Config) -> str | None:
    if chat.messages and chat.info.server != cfg.base_url:
        text = f"this chat was held with {chat.info.server}. Your next message sends all of it to {cfg.base_url}"
        return clean(text)
    return None


def print_log(log: list[dict]) -> None:
    steps = None
    for e in log:
        if e["type"] == "user":
            steps = None
            extra = [f"[file: {name}]" for name in e.get("files") or []]
            if e.get("skill"):
                extra.append(f"[skill: {e['skill']}]")
            if e.get("picture"):
                extra.append(f"[picture by {e['picture']}]")
            text = " ".join([e["text"], *extra]).strip()
            print(clean("\n> " + text.replace("\n", "\n  ")))
        elif e["type"] == "text":
            print(clean(f"\n{e['text'].strip()}"))
        elif e["type"] == "tool":
            print(clean(f"[{e['name']} {' '.join(e['arguments'].split())[:100]}]"))
        elif e["type"] == "checklist":
            print(clean("\n".join(checklist.lines(e["steps"], steps))))
            steps = e["steps"]
        elif e["type"] == "transcript":
            print(clean(f"\n[transcript of {e['name']}]\n{e['text']}"))
        elif e["type"] == "summary":
            print(clean(f"\n[summary of the chat until here]\n{e['text']}"))
        elif e["type"] == "image":
            print("[a picture: open this chat in llmc gui to see it]")
        elif e["type"] in ("error", "note"):
            print(clean(f"[{e['text']}]"))


def list_history(search: str = "") -> None:
    found = store.search(search) if search else [(info, None) for info in store.recent()]
    for info, place in found:
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(info.updated))
        print(clean(f"{info.id}  {when}  {info.title}" + (f"  [{info.agent}]" if info.agent else "")))
        if place:
            print(clean(f"{'':<10}{''.join(place)}"))
    if not found:
        note("No saved chat contains all of these words." if search else "No saved chats.")
    elif len(found) == store.SHOWN:
        note(f"Only the latest {store.SHOWN} are shown. {'Add a word to find fewer' if search else 'Add words to search in all of them'}.")


def list_prompts() -> None:
    found = store.prompts()
    for name, text in found.items():
        print(clean(f"{name:<20} {' '.join(text[:200].split())[:80]}"))
    if not found:
        note("No saved prompts. Get the templates with: llmc prompts update. Save one with: llmc prompts save NAME TEXT, or /save NAME in chat.")


def cmd_history(args) -> int:
    if args.all and args.action != "delete":
        raise ConfigError("--all works only with delete")
    if args.action == "list":
        list_history(" ".join(args.words))
    elif args.all:
        if args.words:
            raise ConfigError("give either IDs or --all")
        print(f"Deleted {store.delete_all()} chats")
    elif not args.words:
        raise ConfigError("which chat?", f"Try: llmc history {args.action} ID")
    elif args.action == "show":
        for chat_id in args.words:
            print_log(store.load(chat_id).log)
    else:
        for chat_id in args.words:
            store.delete(chat_id)
            print(f"Deleted {chat_id}")
    return 0


def cmd_usage(args) -> int:
    if args.delete:
        usage.delete()
        print("Deleted the record of your token usage")
        return 0
    if args.days < 1:
        raise ConfigError("--days must be at least 1")
    rows = usage.report(args.days, args.by)
    if not rows:
        note(f"Nothing recorded in the last {args.days} days. Servers that count no tokens are not shown.")
        return 0
    width = max(len(name) for name, _, _ in rows)
    width = max(width, len(args.by))
    print(f"{args.by.capitalize():<{width}}  {'Requests':>8}  {'Tokens in':>13}  {'Tokens out':>13}  {'Out/s':>6}")
    for name, requests, total in rows:
        speed = usage.rate(total.completion, total.seconds)
        numbers = f"{requests:>8,}  {total.prompt:>13,}  {total.completion:>13,}  {speed:>6}"
        print(clean(f"{name:<{width}}  {numbers}"))
    return 0


def cmd_activity(args) -> int:
    if args.delete:
        if args.text or args.agent or args.problems or args.csv:
            raise ConfigError("--delete deletes the whole record, so it cannot be combined")
        activity.delete()
        print("Deleted the record of activity")
        return 0
    if args.days < 1 or args.count < 1:
        raise ConfigError("--days and --count must be at least 1")
    found = activity.entries(args.days, " ".join(args.text), args.agent, args.problems)
    if args.csv:
        activity.export(found, Path(args.csv))
        print(f"Wrote {len(found)} calls to {args.csv}")
        return 0
    if not found:
        note(f"No matching tool calls recorded in the last {args.days} days")
        return 0
    if len(found) > args.count:
        note(f"The latest {args.count} of {len(found)} calls; -n shows more")
    for entry in map(activity.readable, found[-args.count :]):
        who = f"{entry['agent']}: " if entry["agent"] else ""
        how = ", ".join(x for x in (entry["status"], entry["approval"], f"{entry['seconds']} s") if x)
        print(clean(f"{entry['time']}  {who}{entry['tool']}  ({how})"))
        for line in (entry["arguments"], entry["detail"]):
            if line:
                print(clean(f"    {' '.join(line.split())}"))
    return 0


def cmd_index(args) -> int:
    if args.delete:
        one = None if args.folder == "." else Path(args.folder).resolve()
        print(f"Deleted {library.delete(one)} search indexes. The documents themselves were not touched")
        return 0
    cfg = load_config(args)
    if not cfg.history:
        raise ConfigError(
            "the index cannot be saved, because history is off",
            "It holds the text of the documents. Agents still search, but read the documents anew each time.",
        )
    box = Toolbox(cfg, {}, folder=Path(args.folder))
    print(f"Reading the documents in {box.root}")
    state, _ = box.index(float("inf"), lambda name: note(clean(f"  {name}")))
    print(f"{state.files} documents can be searched, in {state.passages} passages")
    if state.online:
        print(f"{state.online} files are only online in OneDrive. To include them, right-click the folder in")
        print("Explorer, choose 'Always keep on this device', and run this again")
    if state.too_many:
        print(f"Only the first {library.MAX_FILES} documents were read")
    if state.problems:
        print(f"{len(state.problems)} documents could not be read:")
        for name, why in state.problems:
            print(clean(f"  {name}: {why}"))
    return 0


def update_prompts(names: list[str], replace: bool) -> int:
    results = installer.prompts(names, replace)
    words = {"new": "added", "updated": "updated", "merged": "updated, with your changes", "replaced": "replaced"}
    for r in results:
        if r.state in words:
            print(clean(f"{words[r.state]}: {r.path.stem}" + (f" (the old one is {r.backup.name})" if r.backup else "")))
    changed = any(r.state in words for r in results)
    if kept := [r.path.stem for r in results if r.state == "kept"]:
        print(f"\nNot updated, because you have your own text under these names: {', '.join(kept)}")
        print("Add --replace to take the templates. Your text stays next to them as a .old file.")
    elif not changed:
        print("Everything is up to date")
    if deleted := [r.path.stem for r in results if r.state == "deleted"]:
        print(f"\nLeft out, because you deleted them: {', '.join(deleted)}")
        print("To get one back, name it: llmc prompts update NAME")
    if changed:
        print(clean(f"\nThey are in {store.folder('prompts')}. Reload the page if the GUI is open"))
    return 1 if kept else 0


def cmd_prompts(args) -> int:
    if args.action == "list":
        list_prompts()
        return 0
    if args.action == "update":
        return update_prompts([args.name, *args.text] if args.name else [], args.replace)
    if not args.name:
        raise ConfigError("which prompt?", f"Try: llmc prompts {args.action} NAME")
    if args.action == "show":
        print(clean(store.prompt(args.name)))
    elif args.action == "delete":
        store.delete_prompt(args.name)
        print(f"Deleted {args.name}")
    else:
        text = " ".join(args.text)
        if not text and sys.stdin and not sys.stdin.isatty():
            text = read_text(sys.stdin.buffer.read(), "piped input")
        store.save_prompt(args.name, text, args.replace)
        print(f"Saved {args.name}")
    return 0


def cmd_chat(args) -> int:
    cfg = load_config(args)
    client = Client(cfg)
    found = find_skills()
    crew = find_agents()
    keep = Keeper(cfg, cfg.history, None if args.resume is None else store.load(args.resume))
    wanted = args.agent or keep.chat.info.agent
    if wanted and not args.agent and wanted not in crew:
        note(clean(f"warning: agent {wanted!r} of this chat no longer exists"))
        wanted = None
    persona = agents.get(crew, wanted) if wanted else None
    changes = coding.Changes(Path.cwd())  # kept while other modes are used
    if keep.chat.mode == "code" and not (args.mode or persona or args.allow):
        args.mode = "code"
    box = make_toolbox(cfg, found, args, crew, persona, changes if args.mode == "code" else None)
    model = args.model or (persona and persona.model) or client.pick_model()
    start = agent.system_messages(cfg, box, persona)
    messages = start + keep.chat.messages
    gauge = context.Gauge()
    saving = f"Saved in {store.folder('history')}" if keep.on else "This chat is not saved"
    note(f"{model} at {cfg.base_url}. /help for commands. {saving}.")
    if persona:
        note(describe(persona, box))
    if box:
        note(f"{'Code mode' if box.changes else 'Tools are on'}, in {box.root}")
        if box.changes and "run_agent" in box.tools:
            note(clean(f"It can ask these agents: {', '.join(box.crew)}"))
        if box.changes and coding.RUN_TESTS in box.tools:
            note(clean(f"After its changes it runs: {box.test_command}"))
        project_note(box)
    if args.resume is not None:
        show_resumed(keep.chat, cfg)
    while True:
        try:
            line = input("\n> ").strip()
        except (EOFError, KeyboardInterrupt):
            note("")
            return 0
        if not line:
            continue
        typed, skill, going_on = line, None, False
        if line.startswith("/"):
            command, _, arg = line.partition(" ")
            if command in ("/exit", "/quit"):
                return 0
            if command == "/clear":
                messages = list(start)
                keep = Keeper(cfg, cfg.history)
                note("New chat.")
            elif command == "/compact":
                keep.model, keep.agent = model, persona and persona.name
                messages[len(start) :] = shorten_chat(
                    client, model, messages[len(start) :], args, keep, gauge, arg.strip()
                )
                keep.chat.messages = messages[len(start) :]
                if keep.chat.messages:
                    keep.save()
            elif command == "/context":
                client.context_size(model)
                note(fullness(client, model, messages, box, gauge)[0].capitalize())
                if not client.known_size(model):
                    note("The server does not say how much the model can take in. Set it: context = NUMBER")
            elif command == "/history":
                list_history(arg.strip())
            elif command == "/resume":
                try:
                    keep = Keeper(cfg, cfg.history, store.load(arg.strip()))
                except LlmcError as e:
                    show_error(e)
                    continue
                messages = start + keep.chat.messages
                show_resumed(keep.chat, cfg)
                used = persona and persona.name
                if keep.chat.info.agent != used:
                    note(clean(f"This chat used {keep.chat.info.agent or 'no agent'}; now: {used or 'no agent'}."))
            elif command == "/prompts":
                list_prompts()
            elif command == "/save" and arg.strip():
                try:
                    store.save_prompt(arg.strip(), keep.chat.last_prompt())
                    note(f"Saved. Use it with /prompt {arg.strip()}")
                except LlmcError as e:
                    show_error(e)
            elif command == "/export":
                try:
                    answer = next((e["text"] for e in reversed(keep.chat.log) if e["type"] == "text"), None)
                    if not answer or not arg.strip():
                        raise LlmcError("there is no answer to save" if not answer else "/export needs a name, such as result.xlsx")
                    path = Path(arg.strip().strip("\"'")).expanduser().absolute()
                    note(clean(f"Created {path}, {office.create(path, answer)}"))
                except LlmcError as e:
                    show_error(e)
            elif command == "/prompt" and arg.strip():
                name, _, more = arg.strip().partition(" ")
                try:
                    typed = line = store.prompt(name, more.strip())
                except LlmcError as e:
                    show_error(e)
                    continue
            elif command == "/model" and arg.strip():
                model = arg.strip()
                note(f"Now using {model}.")
            elif command == "/model":
                try:
                    for name in client.choices():
                        print(clean(f"{'*' if name == model else ' '} {name}"))
                except LlmcError as e:
                    show_error(e)
            elif command == "/continue":
                if not (box and box.tools):
                    note("Tools are off, and this work needs them. Turn them on with /mode agent or /agent NAME.")
                    continue
                line, going_on = coding.CONTINUE, True
            elif command in ("/changes", "/undo", "/keep"):
                review_changes(changes, command, arg.strip())
            elif command == "/mode" and arg.strip() in coding.MODES:
                try:
                    if arg.strip() == "chat":
                        new_box = None
                    elif arg.strip() == "code":
                        new_box = make_toolbox(cfg, found, args, crew, None, changes)
                    else:
                        cfg.use_tools = True
                        new_box = make_toolbox(cfg, found, args, crew)
                except LlmcError as e:
                    show_error(e)
                    continue
                persona, box = None, new_box
                fresh = agent.system_messages(cfg, box, None)
                messages[: len(start)] = fresh
                start = fresh
                note(f"Now in {arg.strip().capitalize()} mode" + (f", in {box.root}" if box else ", without tools"))
                project_note(box)
            elif command == "/tools":
                list_tools(box) if box else note("Tools are off. Start with --tools.")
            elif command == "/agents":
                list_agents(crew)
            elif command == "/agent" and arg.strip():
                try:
                    chosen = None if arg.strip() == "none" else agents.get(crew, arg.strip())
                    new_box = make_toolbox(cfg, found, args, crew, chosen)
                except LlmcError as e:
                    show_error(e)
                    continue
                persona, box = chosen, new_box
                model = (persona and persona.model) or model
                fresh = agent.system_messages(cfg, box, persona)
                messages[: len(start)] = fresh
                start = fresh
                note(describe(persona, box) if persona else "No agent.")
            elif command == "/skills":
                list_skills(found)
            elif command[1:] in found:
                typed, skill = arg.strip(), command[1:]
                line = found[skill].prompt(typed)
            else:
                note(CHAT_HELP)
            if not skill and not going_on and not (command == "/prompt" and arg.strip()):
                continue
        fresh = agent.system_messages(cfg, box, persona)  # LLMC.md can be another one by now
        messages[: len(start)] = fresh
        start = fresh
        before = len(messages)
        coded = box is not None and box.changes is not None
        if box and not going_on:
            box.new_task()
        told = changes.told()
        messages.append({"role": "user", "content": line + (changes.news() if coded else "")})
        keep.chat.mode = "code" if coded else ""
        done = False
        keep.begin(model, persona and persona.name, typed, skill=skill)
        try:
            done = respond(client, model, messages, args, box, keep, gauge, pause=True)
        except KeyboardInterrupt:
            note("[stopped; this turn was dropped, but finished actions are not undone]")
            keep.chat.add({"type": "note", "text": "Stopped. The model will not remember this turn."})
        except LlmcError as e:
            show_error(e)
            keep.failed(e)
        if not done:
            del messages[before:]  # keep user and assistant turns alternating
        elif coded:
            changes.heard(told)
        if coded and (changed := changes.show()):
            note(clean(f"Changed files, see /changes and /undo:\n{coding.summary(changed)}{tests_line(box)}"))
        keep.chat.messages = messages[len(start) :]
        keep.save()
        full, too_full = fullness(client, model, messages, box, gauge)
        if too_full:
            note(f"[{full}. The model may soon forget the beginning or refuse. /compact makes room]")


def project_note(box: Toolbox | None) -> None:
    """Say that LLMC.md is used, because it may come from somebody else."""
    if box and (text := project.read(box.root).about()):
        note(clean(text))


def tests_line(box: Toolbox) -> str:
    return f"\nTests: {box.changes.tests()}" if coding.RUN_TESTS in box.tools else ""


def review_changes(changes: coding.Changes, command: str, name: str) -> None:
    """The commands /changes, /undo and /keep."""
    names = [name.replace("\\", "/")] if name else None
    try:
        found = changes.show()
        if not found:
            note("Nothing is changed.")
        elif command == "/changes":
            for f in found:
                if not names or f["name"] in names:
                    print(clean(f"\n--- {f['name']} ({f['kind']}{', an existing test' if f['test'] else ''})\n{f['diff']}"))
        elif command == "/keep":
            note(clean(f"Kept: {', '.join(changes.keep(names))}"))
        else:
            if others := changes.conflicts(names):
                note(clean(f"You or a command also changed: {', '.join(others)}. To undo removes that too."))
                if input("Undo anyway? [y]es / [n]o: ").strip().lower() not in ("y", "yes"):
                    return
            note(clean(f"Undone: {', '.join(changes.undo(names))}"))
    except LlmcError as e:
        show_error(e)


def list_tools(box: Toolbox) -> None:
    for tool in box.tools.values():
        print(f"{tool.name:<14} {clean(tool.description)}")


def list_skills(found: dict[str, skills.Skill]) -> None:
    for s in found.values():
        print(clean(f"{s.name:<20} [{s.source}] {s.description}"))
    if not found:
        places = "\n  ".join(str(path) for _, path in skills.locations())
        note(f"No skills found. Put NAME/SKILL.md folders in one of:\n  {places}")


def list_agents(found: dict[str, agents.Agent]) -> None:
    for a in found.values():
        print(clean(f"{a.name:<20} [{a.source}] {a.description}"))
        print(clean(f"{'':<20} tools: {', '.join(a.tools) or 'none'}"))
        if a.folder:
            missing = "" if a.folder.is_dir() else " (does not exist)"
            print(clean(f"{'':<20} folder: {a.folder}{missing}"))
    if not found:
        places = "\n  ".join(str(path) for _, path in skills.locations("agents"))
        note(f"No agents found. Put NAME.md files in one of:\n  {places}")


def describe(persona: agents.Agent, box: Toolbox | None) -> str:
    text = f"Agent {persona.name}. Tools: {', '.join(box.tools) if box else ''}"
    return clean(text + (f". Folder: {box.root}" if box and box.elsewhere else ""))


def cmd_agents(args) -> int:
    list_agents(find_agents())
    return 0


def cmd_add(args) -> int:
    if not args.names and not args.update:
        if args.replace:
            raise ConfigError("--replace needs the name of an agent, or --update")
        words = {"": "", "installed": "installed", "update": "UPDATE", "changed": "CHANGED"}
        for name, state, about in installer.status():
            print(f"{name:<18}{words[state]:<11}{textwrap.shorten(about, 90, placeholder='...')}")
        print("\nInstall one with: llmc add NAME. Update those you have with: llmc add --update")
        return 0
    names = list(dict.fromkeys(args.names + (installer.installed() if args.update else [])))
    if not names:
        print("You have none of the ready-made agents. See them with: llmc add")
        return 0
    results = installer.install(names, args.replace)
    words = {"new": "installed", "updated": "updated", "merged": "updated, with your changes", "replaced": "replaced"}
    for r in results:
        if r.state in words:
            print(clean(f"{words[r.state]}: {r.path}" + (f" (the old one is {r.backup.name})" if r.backup else "")))
    kept = [r for r in results if r.state == "kept"]
    if kept:
        print("\nNot updated, because they differ and llmc cannot tell which changes are yours:")
        for r in kept:
            print(clean(f"  {r.path}"))
        print("Add --replace to take the new ones. That keeps the settings in the first section of a skill,")
        print("and folder: and model: of an agent. The old file stays next to the new one as a .old file.")
    elif all(r.state == "same" for r in results):
        print("Everything is up to date")
    sections, steps = installer.missing(names)
    if sections:
        print(clean(f"\nAdd this at the end of {config.user_path()}, and replace what is in CAPITALS:\n"))
        print(clean("\n".join(sections)))
    if steps and args.names:
        print("Then:" if sections else "\nStill to do, if you have not yet:")
        for step in steps:
            print(clean(f"- {step}"))
    if any(r.state in words for r in results):
        print("\nRestart llmc if it is open")
    return 1 if kept else 0


def agreed(question: str) -> bool:
    """Only a person at the keyboard can say yes."""
    return sys.stdin.isatty() and input(f"{question} [y]es / [n]o: ").strip().lower() in ("y", "yes")


def cmd_share(args) -> int:
    crew, found = share.offered()
    if not args.names:
        for kind, names in (("agent", crew), ("skill", found)):
            for name, item in names.items():
                print(clean(f"{kind}  {name:<20}{textwrap.shorten(item.description, 90, placeholder='...')}"))
        print("\nShare some with: llmc share NAME NAME. A name takes the agent and the skill that have it.")
        return 0
    for name in args.names:
        if name not in crew and name not in found:
            raise ConfigError(f"there is no agent or skill {name!r} to share", "See them with: llmc share")
    items = share.collect([n for n in args.names if n in crew], [n for n in args.names if n in found])
    private, needs = share.concerns(items, load_config(args))
    for item in items:
        print(clean(f"{item.kind} {item.name}: {len(item.files)} file{'s' if len(item.files) > 1 else ''}"))
    if needs:
        print("\nGood to know:")
        for text in needs:
            print(clean(f"- {text}"))
    if private:
        print("\nLook at these before you share them. This check cannot find everything:")
        for text in private:
            print(clean(f"- {text}"))
        if not agreed("Make the file anyway?"):
            note("Nothing was written.")
            return 1
    path = args.output or Path(f"llmc-{items[0].name}.zip")
    write_new(path, share.pack(items))
    print(clean(f"\nWritten to {path}. Your colleague installs it with: llmc import {path.name}"))
    return 0


def cmd_import(args) -> int:
    cfg = load_config(args)
    try:
        if args.file.stat().st_size > share.MAX_BYTES:
            raise LlmcError("this file is too large")
        items = share.read(args.file.read_bytes())
    except OSError as e:
        raise LlmcError(f"cannot read {args.file}: {e.strerror or e}") from None
    words = {"new": "new", "same": "you have it already", "different": "you have another version", "managed": "comes from IT here"}
    installed = 0
    for item in items:
        place = share.look(item, cfg)
        print(clean(f"\n{item.kind} {item.name} ({words[place.state]})\n  {item.about}"))
        if item.kind == "agent":
            print(clean(f"  Tools: {', '.join(item.tools) or 'none'}"))
        print(clean(f"  Files: {', '.join(item.files)}"))
        for text in place.notes:
            print(clean(f"  - {text}"))
        if place.state in ("same", "managed") or not sys.stdin.isatty():
            continue
        if agreed("Show its instructions?"):
            print(clean(f"\n{item.body}\n"))
        if agreed("Replace yours? The old files are kept as .old files." if place.state == "different" else "Install it?"):
            for path, backup in share.install(item, place.token, cfg):
                print(clean(f"installed: {path}" + (f" (the old one is {backup.name})" if backup else "")))
            installed += 1
    if not sys.stdin.isatty():
        note("Nothing was installed. Run this in a terminal to choose what to install.")
    elif installed:
        print("\nTools that change something still ask you. Restart llmc if it is open")
    return 0


def cmd_setup(args) -> int:
    if (args.file is None) == (args.make is None):
        raise ConfigError("give the setup file you got", "Or make one for a colleague with: llmc setup --make [NAME ...]")
    if args.make is None:
        try:
            if args.file.stat().st_size > share.MAX_BYTES:
                raise LlmcError("this file is too large")
            data = args.file.read_bytes()
        except OSError as e:
            raise LlmcError(f"cannot read {args.file}: {e.strerror or e}") from None
        try:
            return 0 if onboard.Assistant(onboard.read(data), agreed).run() else 1
        except EOFError:
            raise LlmcError("stopped, because there was no answer") from None
    setup, private, notes = onboard.make(args.make, load_config(args))
    print("This goes into the file:")
    for line in onboard.summary(setup):
        print(clean(f"  {line}"))
    print("\nYour API key, passwords and client certificate are not in it.")
    for title, texts in (("Good to know:", notes), ("Look at these before you give it away. This check cannot find everything:", private)):
        if texts:
            print(f"\n{title}")
            for text in texts:
                print(clean(f"- {text}"))
    if private and not agreed("Make the file anyway?"):
        note("Nothing was written.")
        return 1
    path = args.output or Path("llmc-setup.zip")
    write_new(path, onboard.pack(setup))
    print(clean(f"\nWritten to {path}. Your colleague installs llmc, then runs: llmc setup {path.name}"))
    return 0


def write_new(path: Path, data: bytes) -> None:
    try:
        with path.open("xb") as f:
            f.write(data)
    except FileExistsError:
        raise ConfigError(f"{path} already exists", "Choose another name with -o FILE.") from None
    except OSError as e:
        raise LlmcError(f"cannot write {path}: {e.strerror or e}") from None


def when(plan: schedule.Schedule) -> str:
    days = {5: "workdays", 7: "daily"}.get(len(plan.days)) if plan.days == list(schedule.DAYS[: len(plan.days)]) else None
    return f"{days or ', '.join(plan.days)} at {', '.join(plan.times)}"


def show_schedule(plan: schedule.Schedule) -> None:
    print(clean(f"{plan.name:<20} {when(plan)}  [{plan.agent}]"))
    if plan.paused:
        print(f"{'':<20} paused. Go on with: llmc schedule resume {plan.name}")
    elif not schedule.exists(plan.name):
        print(f"{'':<20} does NOT run: its task is missing in the Windows Task Scheduler. Repair it with: llmc schedule resume {plan.name}")
    if done := schedule.runs(plan.name):
        last = done[-1]
        words = {"ok": f"answer in chat {last.chat}", "nothing": "nothing to report", "failed": "FAILED"}
        print(f"{'':<20} last run {time.strftime('%Y-%m-%d %H:%M', time.localtime(last.time))}: {words[last.status]}")
        for line in [last.text] if last.text else []:
            print(clean(f"{'':<20} {' '.join(line.split())}"))
        if last.denied:
            print(clean(f"{'':<20} {schedule.refused(last.denied)}"))
    else:
        print(f"{'':<20} has not run yet")


def connection_given(args) -> bool:
    """Whether options describe the connection, which a schedule would not know."""
    options = ("base_url", "api_key_header", "ca_bundle", "ca_only", "client_cert", "client_key")
    return any(getattr(args, option) is not None for option in options)


def add_schedule(args) -> int:
    schedule.only_windows()
    for option in ("name", "agent", "task", "at"):
        if not getattr(args, option):
            shown = option if option == "name" else f"--{option}"
            raise ConfigError(
                f"{shown} is missing",
                'Try: llmc schedule add NAME --agent AGENT --at 08:30 --task "what it should do"',
            )
    if connection_given(args):
        raise ConfigError("a schedule takes the connection from the configuration file", "Use --profile to choose one.")
    cfg = load_config(args)
    crew = find_agents()
    persona = agents.get(crew, args.agent)
    box = schedule.toolbox(cfg, find_skills(), crew, persona, Path.cwd(), args.allow, get_hub(cfg, persona))
    plan = schedule.Schedule(
        args.name, persona.name, args.task.strip(), sorted({schedule.clock(t) for t in args.at}),
        schedule.weekdays(args.days), str(Path.cwd()), persona.source, args.allow, args.model, args.profile, args.notify,
    )  # fmt: skip
    schedule.add(plan, args.replace)
    free, blocked = schedule.alone(box, args.allow)
    print(clean(f"{plan.name}: {persona.name} runs {when(plan)}, while you are signed in to Windows"))
    print(clean(f"It uses without asking: {', '.join(free) or 'nothing'}"))
    if blocked:
        print(clean(f"It cannot use, because nobody is there to approve: {', '.join(blocked)}"))
        print("To allow one of them, add --allow TOOL and --replace")
    if persona.source == "project":
        print(clean(f"The agent's file is in {Path.cwd()}. Whoever can change that folder can change what it does"))
    if schedule.temporary(cfg.api_key_env):
        note(f"warning: {cfg.api_key_env} is set only in this window, so the schedule will not find it. Make it permanent:")
        note(f'  [Environment]::SetEnvironmentVariable("{cfg.api_key_env}", $env:{cfg.api_key_env}, "User")')
    print(f"Try it now: llmc schedule run {plan.name}")
    return 0


def cmd_schedule(args) -> int:
    if args.action == "add":
        return add_schedule(args)
    if args.action == "list":
        found = schedule.everything()
        for plan in found:
            show_schedule(plan)
        if not found:
            note('No schedules. Make one with: llmc schedule add NAME --agent AGENT --at 08:30 --task "what it should do"')
        return 0
    if not args.name:
        raise ConfigError("which schedule?", f"Try: llmc schedule {args.action} NAME")
    if args.action == "remove":
        schedule.remove(args.name)
        print(f"Removed {args.name}. Its answers stay in your chats")
        return 0
    plan = schedule.load(args.name)
    if args.action in ("pause", "resume"):
        schedule.pause(plan, args.action == "pause")
        print(f"{plan.name} is paused" if plan.paused else f"{plan.name} runs {when(plan)}")
        return 0
    if args.action == "show":
        show_schedule(plan)
        print(clean(f"\nTask: {plan.task}"))
        print(clean(f"Folder: {plan.folder}"))
        print(clean(f"Uses without asking: {', '.join(plan.allow) or 'only tools that never ask'}"))
        print(f"Message: {plan.notify}")
        for past in reversed(schedule.runs(plan.name)):
            print(f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(past.time))}  {past.status}  {past.chat}".rstrip())
        return 0
    note(f"Running {plan.name} as Windows would. This can take minutes")
    result = schedule.run(plan)
    if result.status == "failed":
        raise LlmcError(result.text)
    print(clean(result.text) if sys.stdout.isatty() else result.text)
    if result.denied:
        note(clean(schedule.refused(result.denied)))
    if result.chat:
        note(f"Saved as chat {result.chat}")
    return 0


def list_tests() -> None:
    found = checks.available()
    for name in found:
        try:
            path, tests = checks.load(name)
        except LlmcError as e:
            print(clean(f"{name:<20} cannot be used: {e}"))
            continue
        known = checks.past(name, path)
        print(clean(f"{name:<20} {path}"))
        for test in tests:
            last = known.get(test.name)
            print(clean(f"  {verdict(last) if last else 'not run yet':<12} {test.name}"))
    if not found:
        note("No tests. Make a file for an agent with: llmc test AGENT --init")


def verdict(result: checks.Past) -> str:
    if result.passed == result.tries:
        return "ok"
    return "FAILED" if result.tries == 1 else f"FAILED {result.tries - result.passed}/{result.tries}"


def cmd_test(args) -> int:
    if args.times < 1:
        raise ConfigError("--times must be at least 1")
    if args.names and args.all:
        raise ConfigError("give either agents or --all")
    if args.init:
        if not args.names:
            raise ConfigError("which agent?", "Try: llmc test AGENT --init")
        crew = find_agents()
        for name in args.names:
            print(f"Created {checks.create(agents.get(crew, name).name)}")
        print("Fill in your questions, then run: llmc test " + " ".join(args.names))
        return 0
    names = checks.available() if args.all else list(dict.fromkeys(args.names))
    if not names:
        if args.only or args.all:
            raise ConfigError("which agent?" if args.only else "no agent has tests", "See them with: llmc test")
        list_tests()
        return 0
    cfg, crew, found = load_config(args), find_agents(), find_skills()
    client = Client(cfg)
    work = []
    for name in names:  # everything first, to notice a mistake before minutes of waiting
        persona = agents.get(crew, name)
        path, tests = checks.load(name)
        others = {n: a for n, a in crew.items() if n != name}
        allow = tuple(args.allow)
        box = Toolbox(
            cfg, found, allow, checks.nobody, persona.tools, others, hub=get_hub(cfg, persona), folder=persona.folder, owner=name
        )
        checks.check_tools(tests, box)
        tests = [t for t in tests if not args.only or args.only.casefold() in t.name.casefold()]
        if tests:
            work.append((persona, box, path, tests, args.model or persona.model or client.pick_model()))
    if not work:
        raise ConfigError(f"no test has {args.only!r} in its name", "See them with: llmc test")
    total = good = worse = better = 0
    for persona, box, path, tests, model in work:
        print(clean(f"{persona.name}, with {model}  ({path})"))
        known = checks.past(persona.name, path)
        before = [known[t.name] for t in tests if t.name in known]
        changes = []
        if other := sorted({p.model for p in before} - {model}):
            changes.append(f"the model was {', '.join(other)}")
        if any(p.agent != checks.fingerprint(persona) for p in before):
            changes.append("the agent's instructions or tools were different")
        if changes:
            print(clean(f"  Last time, {' and '.join(changes)}"))
        for test in tests:
            tries, began = [], time.monotonic()
            for _ in range(args.times):
                if sys.stdout.isatty():
                    print(clean(f"\r  ...          {test.name}"), end="", flush=True)
                try:
                    options = {"temperature": args.temperature, "max_tokens": args.max_tokens}
                    tries.append(checks.attempt(client, model, persona, box, test, **options))
                except BaseException:
                    if sys.stdout.isatty():
                        print()  # the message gets its own line
                    raise
            result, last = checks.now(model, persona, tries), known.get(test.name)
            known[test.name] = result
            try:  # after each one, so that stopping loses nothing
                checks.remember(persona.name, path, known)
            except OSError as e:
                note(clean(f"warning: the results are not being saved: {e}"))
            ok, was = result.passed == result.tries, last and last.passed == last.tries
            total, good = total + 1, good + ok
            worse, better = worse + bool(last and was and not ok), better + bool(last and ok and not was)
            change = "" if not last or was == ok else "  (failed last time)" if ok else "  (was ok last time)"
            start = "\r" if sys.stdout.isatty() else ""
            print(start + clean(f"  {verdict(result):<12} {test.name}  {time.monotonic() - began:.0f} s{change}"), flush=True)
            show_tries(tries, args.show)
    print(f"{good} of {total} passed" + (f", {worse} got worse" if worse else "") + (f", {better} got better" if better else ""))
    return 0 if good == total else 1


def show_tries(tries: list[checks.Try], everything: bool) -> None:
    for number, one in enumerate(tries, 1):
        if not one.problems and not everything:
            continue
        if len(tries) > 1:
            print(f"      answer {number} of {len(tries)}:")
        for problem in one.problems:
            print(clean(f"      - {problem}"))
        used = [name if status == "ok" else f"{name} ({status})" for name, _, status in one.calls]
        print(clean(f"      tools: {', '.join(used) or 'none'}"))
        if one.answer:
            text = " ".join(one.answer.split())
            print(clean(f"      answer: {text[:600]}" + (" [...]" if len(text) > 600 else "")))


SIDE = {"with_skill": "with", "without_skill": "without", "old_skill": "before"}


def list_evals(found: dict) -> None:
    names = [name for name, skill in found.items() if evals.file_of(skill).is_file()]
    for name in names:
        try:
            number = len(evals.load(found[name]))
        except LlmcError as e:
            print(clean(f"{name:<24} cannot be used: {e}"))
            continue
        last = evals.last(name)
        text = "not run yet"
        if last:
            text = f"{last['new']:.0%} with it, {last['old']:.0%} {SIDE[last['side']]}, on {last['model']}"
        print(clean(f"{name:<24} {number} eval{'s' if number > 1 else ''}  {text}"))
    if not names:
        note("No skill has evals. Make a file for one with: llmc eval SKILL --init")


def cmd_eval(args) -> int:
    if args.times < 1:
        raise ConfigError("--times must be at least 1")
    found = find_skills()
    if not args.name:
        if args.init or args.only or args.previous:
            raise ConfigError("which skill?", "See them with: llmc skills")
        list_evals(found)
        return 0
    skill = skills.get(found, args.name)
    if args.init:
        print(f"Created {evals.create(skill)}")
        print(f"Fill in your tasks, then run: llmc eval {skill.name}")
        return 0
    cases = [c for c in evals.load(skill) if not args.only or args.only.casefold() in c.id.casefold()]
    if not cases:
        raise ConfigError(f"no eval has {args.only!r} in its id")
    old, number = evals.previous(skill) if args.previous else (None, 0)
    cfg, persona = load_config(args), agents.get(find_agents(), args.agent) if args.agent else None
    client = Client(cfg)
    model = args.model or (persona and persona.model) or client.pick_model()
    work = evals.Evaluation(
        cfg, client, model, skill, old, persona, get_hub(cfg, persona) if persona else None, tuple(args.allow), args.find,
        args.grader, {"temperature": args.temperature, "max_tokens": args.max_tokens},
    )  # fmt: skip
    print(clean(f"{skill.name}, with {model}" + (f" and agent {persona.name}" if persona else "") + f"  ({evals.file_of(skill)})"))
    against = f"the version of iteration {number}" if old else "no skill"
    print(clean(f"  compared with {against}, graded by {work.grader}"), flush=True)
    try:
        for case in cases:
            print(clean(f"  {case.id}"), flush=True)
            for turn in range(1, args.times + 1):
                for side in work.sides:
                    label = SIDE[side] + (f" {turn}" if args.times > 1 else "")
                    if sys.stdout.isatty():
                        print(f"\r    {label:<10} ...", end="", flush=True)
                    try:
                        run = work.run(case, side, turn)
                    except BaseException:
                        if sys.stdout.isatty():
                            print()  # the message gets its own line
                        raise
                    show_run(run, label, args.find)
    finally:
        if work.folder:
            show_benchmark(work, args)
    summary = work.benchmark()["run_summary"]
    return 1 if summary["delta"]["pass_rate"] < 0 else 0


def show_run(run: evals.Run, label: str, find: bool) -> None:
    passed = sum(g.passed for g in run.grades)
    text = f"    {label:<10} {passed} of {len(run.grades)} passed  {run.seconds:.0f} s"
    text += f"  {run.tokens:,} tokens" if run.tokens else ""
    if find and run.side != "without_skill":
        text += "  loaded the skill" if run.loaded else "  DID NOT LOAD THE SKILL"
    print(("\r" if sys.stdout.isatty() else "") + clean(text), flush=True)
    if run.note:
        print(clean(f"      {run.note}"))
    for grade in run.grades:
        if not grade.passed or grade.doubtful:
            print(clean(f"      {'ok    ' if grade.passed else 'FAILED'} {grade.text}"))
            print(clean(f"             {grade.evidence[:400]}"))
            if grade.doubtful:
                print("             (check this yourself: the grader's quote is not in the result)")


def show_benchmark(work: evals.Evaluation, args) -> None:
    summary = work.benchmark()["run_summary"]
    if summary:
        new, old, delta = summary["with_skill"], summary[work.other], summary["delta"]
        print(f"\n  {'':<12} {'with':>10} {SIDE[work.other]:>10} {'difference':>12}")
        rates = [f"{side['pass_rate']['mean']:.0%}" for side in (new, old)]
        change = f"{delta['pass_rate'] * 100:+.0f} points"
        print(f"  {'passed':<12} {rates[0]:>10} {rates[1]:>10} {change:>12}")
        print(f"  {'seconds':<12} {new['time_seconds']['mean']:>10,.1f} {old['time_seconds']['mean']:>10,.1f} {delta['time_seconds']:>+12,.1f}")
        if new["tokens"]["mean"] or old["tokens"]["mean"]:
            print(f"  {'tokens':<12} {new['tokens']['mean']:>10,.0f} {old['tokens']['mean']:>10,.0f} {delta['tokens']:>+12,.0f}")
        always, never = work.telling()
        for title, items in (
            ("Always passed on both sides, so these do not show what the skill adds:", always),
            ("Never passed on either side. Are they clear, and possible?", never),
        ):
            if items:
                print(f"\n  {title}")
                for case, text in items:
                    print(clean(f"  - {case}: {text}"))
    if args.find:
        runs = [r for r in work.runs if r.side == "with_skill"]
        if missed := sum(not r.loaded for r in runs):
            print(f"\n  The model did not load the skill in {missed} of {len(runs)} runs. Make its description clearer.")
    if args.times == 1 and summary:
        print("\n  Each task was done once, so small differences can be chance. Use --times 3 to be more certain.")
    print(clean(f"\n  Saved in {work.folder}"))


def cmd_tools(args) -> int:
    cfg = load_config(args)
    list_tools(Toolbox(cfg, find_skills(), crew=find_agents(), hub=get_hub(cfg)))
    return 0


def cmd_mcp(args) -> int:
    cfg = load_config(args)
    if cfg.mcp:
        print(f"Your organization's policy for MCP servers: {cfg.mcp}")
    hub = get_hub(cfg)
    if not hub:
        note("No MCP servers. Add one as [mcp.NAME] in the configuration file; see the README.")
        return 0
    for name, server in hub.servers.items():
        limits = "read-only" if server.spec["read_only"] else "NOT read-only"
        if server.spec["connections"] is not None:
            limits += f", connections: {', '.join(server.spec['connections']) or 'none'}"
        print(clean(f"{name}: {'failed' if name in hub.failed else 'running'}, {limits}"))
    for shown, server, tool in hub.offered():
        asks = "runs without asking" if server.trusts(tool) else "asks first"
        takes = ", ".join(server.schema(tool)["properties"]) or "nothing"
        print(clean(f"  {shown:<28} {asks:<20} takes: {takes}"))
    return 3 if hub.failed else 0


def cmd_skills(args) -> int:
    list_skills(find_skills())
    return 0


def cmd_models(args) -> int:
    client = Client(load_config(args))
    for name in client.models() if args.all else client.choices():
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
        for spec in cfg.mcp_servers.values():
            spec["env"] = dict.fromkeys(spec["env"], "(hidden)")
        for key, value in vars(cfg).items():
            if key != "given":
                print(f"{key} = {value!r}")
        print(f"api_key = {'(set)' if cfg.api_key else '(not set)'}")
    return 0


def cmd_doctor(args) -> int:
    cfg = load_config(args)
    for label, value in doctor.settings(cfg):
        print(f"{label:<12} {value}")
    for label, value in doctor.connection(Client(cfg)):
        print(f"{label:<12} {value}")
    print("OK")
    return 0


def cmd_gui(args) -> int:
    from . import gui, planner, window

    cfg = load_config(args)
    if args.shortcut:
        options = args.argv[args.argv.index("gui") + 1 :]
        # argparse also accepts the start of an option's name
        options = [o for o in options if not (len(o) > 3 and "--shortcut".startswith(o))]
        print(f"Made {window.make_shortcut(options)}")
        print(f"It opens llmc in the folder {Path.cwd()}")
        return 0
    crew, warnings = agents.discover()
    for warning in warnings:
        note(clean(f"warning: {warning}"))
    options = {"temperature": args.temperature, "max_tokens": args.max_tokens}
    found, hub = find_skills(), get_hub(cfg)
    return gui.serve(
        cfg,
        found,
        tuple(args.allow),
        args.port,
        not args.no_browser,
        options,
        crew,
        args.agent,
        args.model,
        hub,
        warnings,
        args.app,
        args.resume,
        planner.Planner(cfg, found, hub, args.profile, connection_given(args)),
        code=args.mode == "code",
    )


def show_error(e: LlmcError) -> None:
    sys.stdout.flush()  # keep the order right when output is piped
    note(f"error: {clean(str(e))}")
    if e.hint:
        note(f"  hint: {clean(e.hint)}")


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    args = build_parser().parse_args(argv)
    args.argv = sys.argv[1:] if argv is None else argv
    try:
        return args.run(args)
    except LlmcError as e:
        show_error(e)
        return e.exit_code
    except KeyboardInterrupt:
        note("\ninterrupted")
        return 130
    finally:
        global _hub
        if _hub:
            _hub.close()
            _hub = None


if __name__ == "__main__":
    sys.exit(main())
