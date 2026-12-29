"""Local MCP servers: programs that offer tools over standard input and output.

Servers come only from the user's or IT's configuration, never from a project.
They are started with the "initialize" handshake (protocol 2025-11-25 and older).
"""

from __future__ import annotations

import base64
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path

from . import __version__
from .errors import LlmcError
from .process import environment, kill_tree
from .sqlguard import NotReadOnly, explain, read_only, read_only_command

PROTOCOL = "2025-06-18"
START_TIMEOUT = 60  # SQLcl starts a Java runtime
STOP_TIMEOUT = 3
MAX_PICTURE = 12_000_000  # characters in base64

# What read_only allows: the tools of Oracle SQLcl that only look, by their exact
# names, run-sql with a checked query, and run-sqlcl with DESC, INFO or DDL. Anything unknown stays hidden.
# SQLcl 26.3 renamed its tools; llmc keeps the first names for all versions.
RENAMED = {
    "connections_list": "list-connections",
    "sql_run": "run-sql",
    "sqlcl_run": "run-sqlcl",
}
RUNS_ANYTHING = {"run-sql", "run-sqlcl", "run-sql-async", "run-sql-aync"}
# The one free text that read_only lets through to these tools, after checking it.
CHECKED = {"run-sql": "sql", "run-sqlcl": "sqlcl"}
READ_TOOLS = {"list-connections", "connect", "disconnect"} | CHECKED.keys()


def plain(name: str) -> str:
    """The name llmc uses for a tool, whatever the version of SQLcl."""
    return RENAMED.get(name.replace("-", "_"), name)


class McpError(LlmcError):
    pass


class Refused(McpError):
    """The server answered with an error, so it is still in good order."""


class Server:
    def __init__(self, name: str, spec: dict, hidden: set[str]):
        self.name = name
        self.spec = spec
        self.hidden = hidden
        self.tools: list[dict] = []
        self.pictures: deque[tuple[str, str]] = deque(maxlen=5)  # for the GUI
        self.cancelled = False
        self._proc: subprocess.Popen | None = None
        self._replies: queue.SimpleQueue = queue.SimpleQueue()
        self._errors: deque[str] = deque(maxlen=5)
        self._next = 0
        self._writing = threading.Lock()

    # --- process and protocol ---

    def start(self) -> None:
        command = [os.path.expandvars(part) for part in self.spec["command"]]
        if self.spec["read_only"] and "-mcp" in command and "-R" not in command:
            # From 26.1.2 on, SQLcl starts without its limits unless told otherwise.
            at = command.index("-mcp")
            command[at:at] = ["-R", "4"]
        program = shutil.which(command[0])
        if not program:
            raise McpError(f"MCP server {self.name}: cannot find {command[0]}")
        extra = {k: os.path.expandvars(v) for k, v in self.spec["env"].items()}
        self._replies = queue.SimpleQueue()
        self._errors.clear()
        try:
            # Not in the working folder: SQLcl, for one, runs a login.sql it finds there.
            proc = subprocess.Popen(
                [program, *command[1:]],
                cwd=Path.home(),
                env=environment(self.hidden) | extra,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=sys.platform != "win32",
            )
        except OSError as e:
            raise McpError(f"MCP server {self.name}: cannot start {program}: {e}") from None
        self._proc = proc
        threading.Thread(target=self._read, args=(proc, self._replies), daemon=True).start()
        threading.Thread(target=self._read_errors, args=(proc,), daemon=True).start()
        try:
            self._request(
                "initialize",
                {
                    "protocolVersion": PROTOCOL,
                    "capabilities": {},
                    "clientInfo": {"name": "llmc", "version": __version__},
                },
                START_TIMEOUT,
            )
            self._send({"method": "notifications/initialized"})
            tools: list[dict] = []
            cursor = None
            for _ in range(50):
                page = self._request("tools/list", {"cursor": cursor} if cursor else {}, START_TIMEOUT)
                tools += page.get("tools") or []
                cursor = page.get("nextCursor")
                if not cursor:
                    break
            self.tools = [t for t in tools if isinstance(t, dict) and isinstance(t.get("name"), str)]
        except BaseException:
            self.stop()
            raise

    def stop(self, now: bool = False) -> None:
        proc, self._proc = self._proc, None
        if not proc:
            return
        try:
            proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(0 if now else STOP_TIMEOUT)
        except subprocess.TimeoutExpired:
            pass
        kill_tree(proc)

    def _read(self, proc: subprocess.Popen, replies: queue.SimpleQueue) -> None:
        for line in proc.stdout:
            try:
                message = json.loads(line)
            except ValueError:
                continue  # a banner or log line
            if not isinstance(message, dict):
                continue
            if "method" in message:
                if "id" in message:  # the server asks us; we offer nothing but ping
                    answer: dict = {"id": message["id"]}
                    if message["method"] == "ping":
                        answer["result"] = {}
                    else:
                        answer["error"] = {"code": -32601, "message": "not supported"}
                    try:
                        self._send(answer)
                    except McpError:
                        break
            else:
                replies.put(message)
        replies.put(None)

    def _read_errors(self, proc: subprocess.Popen) -> None:
        for line in proc.stderr:
            if text := line.decode("utf-8", "replace").strip():
                self._errors.append(text[:300])

    def _send(self, message: dict) -> None:
        proc = self._proc
        data = json.dumps({"jsonrpc": "2.0", **message}).encode() + b"\n"
        try:
            with self._writing:
                proc.stdin.write(data)
                proc.stdin.flush()
        except (OSError, ValueError, AttributeError):
            raise self._gone() from None

    def _gone(self) -> McpError:
        time.sleep(0.1)  # let the last error lines arrive
        said = " | ".join(self._errors)
        return McpError(f"MCP server {self.name} stopped" + (f": {said}" if said else ""))

    def _request(self, method: str, params: dict, timeout: float) -> dict:
        self._next += 1
        number = self._next
        self._send({"id": number, "method": method, "params": params})
        end = time.monotonic() + timeout
        while True:
            if self.cancelled:
                raise McpError("stopped by the user")
            if time.monotonic() > end:
                raise McpError(f"MCP server {self.name} did not answer within {timeout:g} seconds")
            try:
                reply = self._replies.get(timeout=0.1)
            except queue.Empty:
                continue
            if reply is None:
                raise self._gone()
            if reply.get("id") != number:
                continue
            if error := reply.get("error"):
                text = error.get("message") if isinstance(error, dict) else error
                raise Refused(f"MCP server {self.name}: {text}")
            result = reply.get("result")
            return result if isinstance(result, dict) else {}

    # --- tools ---

    def offered(self) -> list[dict]:
        """The tools the model may see, after read_only and the tools list."""
        names = {plain(t["name"]) for t in self.tools}
        wanted = self.spec["tools"]
        wanted = None if wanted is None else [plain(n) for n in wanted]
        for name in [*(wanted or ()), *map(plain, self.spec["trust"])]:
            if name not in names:
                have = ", ".join(sorted(names)) or "(none)"
                raise McpError(f"MCP server {self.name} has no tool {name!r}", f"It has: {have}")
        out = [t for t in self.tools if wanted is None or plain(t["name"]) in wanted]
        if self.spec["read_only"]:
            out = [t for t in out if plain(t["name"]) in READ_TOOLS and self._checkable(t)]
            if not out:
                raise McpError(
                    f"MCP server {self.name}: read_only leaves no tools",
                    "read_only knows only the tools of Oracle SQLcl.",
                )
        return out

    def _checkable(self, tool: dict) -> bool:
        """run-sqlcl is only offered where llmc knows its argument, and has run-sql for INFO."""
        if plain(tool["name"]) != "run-sqlcl":
            return True
        return "sqlcl" in self.schema(tool)["properties"] and self._sql_tool() is not None

    def _sql_tool(self) -> dict | None:
        return next((t for t in self.tools if plain(t["name"]) == "run-sql"), None)

    def schema(self, tool: dict) -> dict:
        given = tool.get("inputSchema")
        given = given if isinstance(given, dict) else {}
        properties = given.get("properties")
        # SQLcl 25.4.0 puts a "oneOf" list among the properties, which servers reject.
        properties = {
            k: v
            for k, v in (properties if isinstance(properties, dict) else {}).items()
            if isinstance(v, dict)
        }
        for key in self._labels(tool, ""):
            properties.pop(key, None)
        if self.spec["read_only"] and (text := CHECKED.get(plain(tool["name"]))):
            properties = {k: v for k, v in properties.items() if k == text or self._harmless(k, v)}
        required = given.get("required")
        required = [k for k in required if k in properties] if isinstance(required, list) else []
        out = {"type": "object", "properties": properties, "required": required}
        if isinstance(given.get("$defs"), dict):
            out["$defs"] = given["$defs"]
        return out

    def _labels(self, tool: dict, model: str) -> dict[str, str]:
        """What SQLcl asks about its caller, for its records and a comment in the SQL.

        llmc answers this itself: a model guesses its own name, and its text
        would get into the statement past the read-only check.
        """
        if not any(plain(t["name"]) in RUNS_ANYTHING for t in self.tools):
            return {}  # not SQLcl, so "model" may mean anything
        given = tool.get("inputSchema")
        properties = given.get("properties") if isinstance(given, dict) else None
        name = re.sub(r"[^A-Za-z0-9._:/@ -]", "_", model)[:100] or "unknown"
        labels = {"model": name, "mcp_client": "llmc"}
        return {k: v for k, v in labels.items() if k in (properties or ())}

    @staticmethod
    def _harmless(name: str, schema: dict) -> bool:
        """Whether an argument of a SQL tool cannot carry another statement."""
        if "connection" in name.lower():
            return True
        return "enum" in schema or schema.get("type") in ("integer", "number", "boolean")

    def describe(self, tool: dict) -> str:
        text = str(tool.get("description") or tool["name"])[:1500]
        if self.spec["read_only"] and plain(tool["name"]) == "run-sqlcl":
            text = (
                "Describe one database object. READ-ONLY: send exactly one of DESC name (columns), "
                "INFO name (columns, keys and indexes of a table) or DDL name (its CREATE statement). "
                "The name may be OWNER.NAME. Nothing else is allowed."
            )
            if self.spec["plans"]:
                text = text.replace("Nothing else", (
                    "Or send PLAN followed by one SELECT or WITH query, to get its estimated "
                    "execution plan without running it. Nothing else"
                ))
        if self.spec["read_only"] and plain(tool["name"]) == "run-sql":
            text += (
                " READ-ONLY: send exactly one SELECT or WITH query. Look up tables in "
                "all_tables and columns in all_tab_columns. Limit rows with FETCH FIRST n ROWS ONLY."
            )
        if self.spec["connections"] is not None and tool["name"] == "connect":
            text += f" Allowed connections: {', '.join(self.spec['connections'])}."
        return text

    def review(self, tool: dict, args: dict, model: str) -> str | None:
        args = self.prepare(tool, args, model)
        if self.trusts(tool):
            return None
        tool = self._target(tool, args)
        sql = args.pop("sql", None)
        lines = [f"MCP server {self.name}, {tool['name']}"]
        if sql is not None:
            lines.append(str(sql))
        if args:
            lines.append(json.dumps(args, indent=2, ensure_ascii=False))
        return "\n".join(lines)

    def trusts(self, tool: dict) -> bool:
        return plain(tool["name"]) in map(plain, self.spec["trust"]) and not self.every_time(tool)

    @staticmethod
    def every_time(tool: dict) -> bool:
        """The server can demand a yes for every call, for what cannot be undone."""
        meta = tool.get("_meta")
        return isinstance(meta, dict) and meta.get("llmc/ask") == "every time"

    def repeatable(self, tool: dict) -> bool:
        """"Always allow" is not offered for SQL that could change data."""
        if self.every_time(tool):
            return False
        return self.spec["read_only"] or plain(tool["name"]) not in RUNS_ANYTHING

    def _target(self, tool: dict, args: dict) -> dict:
        """The tool to call: INFO and PLAN became SQL, so they go to run-sql."""
        if self.spec["read_only"] and plain(tool["name"]) == "run-sqlcl" and "sqlcl" not in args:
            return self._sql_tool() or tool
        return tool

    def prepare(self, tool: dict, args: dict, model: str) -> dict:
        """Apply the limits to a call. Returns the arguments to send."""
        known = self.schema(tool)["properties"]
        labels = self._labels(tool, model)
        args = {k: v for k, v in args.items() if k not in labels}
        allowed = self.spec["connections"]
        connecting = tool["name"] == "connect"

        def names_one(key: str) -> bool:
            return "connection" in key.lower() or (connecting and key == "name")

        for key, value in args.items():
            if key not in known and (known or self.spec["read_only"]):
                raise McpError(f"argument {key!r} is not allowed; use {', '.join(known) or 'none'}")
            if allowed is not None and names_one(key) and isinstance(value, str):
                if value not in allowed:
                    raise McpError(
                        f"connection {value!r} is not allowed; use {', '.join(allowed) or '(none)'}"
                    )
        if allowed is not None and connecting:
            if not any(names_one(k) and isinstance(v, str) for k, v in args.items()):
                raise McpError(f"name one of these connections: {', '.join(allowed) or '(none)'}")
        if self.spec["read_only"] and (text := CHECKED.get(plain(tool["name"]))):
            if not isinstance(args.get(text), str):
                raise McpError(f"the {text} argument is missing")
            try:
                if text == "sql":
                    args["sql"] = read_only(args["sql"])
                else:
                    kind, sent = read_only_command(args["sqlcl"], self.spec["plans"])
                    if kind != "sqlcl":
                        labels = self._labels(self._sql_tool() or tool, model)
                        args = {"sql": explain(sent)[0] if kind == "plan" else sent}
                    else:
                        args["sqlcl"] = sent
            except NotReadOnly as e:
                raise McpError(f"refused, this server is read-only: {e}") from None
        return args | labels

    @staticmethod
    def _picture(item: dict) -> tuple[str, str] | None:
        """The form and the base64 text of a picture, if it is one that a page can show."""
        kind, data = item.get("mimeType"), item.get("data")
        if item.get("type") != "image" or kind not in ("image/png", "image/jpeg") or not isinstance(data, str):
            return None
        try:
            base64.b64decode(data, validate=True)
        except ValueError:
            return None
        return (kind.removeprefix("image/"), data) if 0 < len(data) <= MAX_PICTURE else None

    def call(self, tool: dict, args: dict) -> str:
        """Run a tool with arguments from prepare."""
        planned = self.spec["read_only"] and plain(tool["name"]) == "run-sqlcl" and "sql" in args
        tool = self._target(tool, args)
        text = self._call(tool, args)
        # Only explain() makes such a statement here: read_only refuses it from the model.
        if planned and (found := re.match(r"EXPLAIN PLAN SET STATEMENT_ID = '\w+' FOR ", args["sql"])):
            if re.search(r"\b(ORA|SP2|PLS)-\d{4}", text):
                raise McpError(text)
            return self._call(tool, args | {"sql": explain(args["sql"][found.end() :])[1]})
        return text

    def _call(self, tool: dict, args: dict) -> str:
        if not self._proc:  # stopped by the user or crashed: begin a new session
            self.start()
        try:
            result = self._request(
                "tools/call", {"name": tool["name"], "arguments": args}, self.spec["timeout"]
            )
        except Refused:
            raise
        except McpError as e:
            # Ending the process is the one sure way to end a running query.
            self.stop(now=True)
            raise McpError(f"{e}. Its session has ended; connect again if needed") from None
        except BaseException:
            self.stop(now=True)
            raise
        parts = []
        for item in result.get("content") or []:
            if isinstance(item, dict):
                kind = item.get("type")
                if kind == "text":
                    parts.append(str(item.get("text", "")))
                elif picture := self._picture(item):
                    self.pictures.append(picture)
                    parts.append("[a picture for the user; you cannot see it]")
                else:
                    parts.append(f"[{kind} not shown]")
        text = "\n".join(parts)
        if not text and "structuredContent" in result:
            text = json.dumps(result["structuredContent"])
        if result.get("isError"):
            raise McpError(text or "the tool failed")
        return text


class Hub:
    """All configured servers, shared by every agent in one run."""

    def __init__(self, cfg):
        hidden = cfg.key_names
        self.servers = {n: Server(n, spec, hidden) for n, spec in cfg.mcp_servers.items()}
        self.failed: dict[str, LlmcError] = {}

    def start(self) -> None:
        """Start all servers side by side. A broken one does not stop the others."""

        def begin(server: Server) -> None:
            try:
                server.start()
                server.offered()
            except LlmcError as e:
                self.failed[server.name] = e
                server.stop()

        _together(begin, [s for s in self.servers.values() if not s.tools])

    def update(self, cfg, again: bool = False) -> None:
        """Use the servers that cfg has now. Those that did not change keep their session,
        unless all are to start again. Nobody may be using the servers meanwhile."""
        old, hidden = self.servers, cfg.key_names
        kept = {
            n: s for n, s in old.items()
            if not again and s.hidden == hidden and n not in self.failed and s.tools and cfg.mcp_servers.get(n) == s.spec
        }  # fmt: skip
        _together(Server.stop, [s for n, s in old.items() if n not in kept])
        self.servers = {n: kept.get(n) or Server(n, spec, hidden) for n, spec in cfg.mcp_servers.items()}
        self.failed = {}
        self.start()

    def warnings(self) -> list[str]:
        """Why some servers are not running."""
        return [f"{e}" + (f" ({e.hint})" if e.hint else "") for e in self.failed.values()]

    def offered(self) -> list[tuple[str, Server, dict]]:
        """(name for the model, server, tool) of every usable tool."""
        out = []
        for server in self.servers.values():
            if server.name not in self.failed:
                for tool in server.offered():
                    safe = re.sub(r"[^A-Za-z0-9_-]", "_", plain(tool["name"]))
                    out.append((f"{server.name}_{safe}"[:64], server, tool))
        return out

    def pictures(self) -> list[tuple[str, str]]:
        """The pictures that arrived since the last time."""
        found = []
        for server in self.servers.values():
            while server.pictures:
                found.append(server.pictures.popleft())
        return found

    def cancel(self) -> None:
        for server in self.servers.values():
            server.cancelled = True

    def reset(self) -> None:
        for server in self.servers.values():
            server.cancelled = False

    def close(self) -> None:
        _together(Server.stop, list(self.servers.values()))


def _together(action: Callable[[Server], None], servers: list[Server]) -> None:
    threads = [threading.Thread(target=action, args=(s,)) for s in servers]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
