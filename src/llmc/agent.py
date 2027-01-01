"""One turn of a conversation, shared by the command line and the GUI."""

from __future__ import annotations

import time
from collections.abc import Iterator
from typing import Any

from . import checklist, coding
from .agents import Agent
from .client import Client
from .config import Config
from .context import ASK_FROM, TRIM_AT, TRIM_TO, Gauge, trim
from .errors import LlmcError
from .tools import MAX_OUTPUT, Toolbox, ToolError

MAX_STEPS = 25  # model replies per request, so a confused model cannot loop forever


HELPER = (
    "Another agent gave you this task. It sees only your final answer, and you cannot ask "
    "questions, so finish with a complete answer and say clearly what you could not do."
)


def system_messages(cfg: Config, box: Toolbox | None, persona: Agent | None = None) -> list[dict]:
    parts = [cfg.system, persona.body if persona else None, box.system_prompt() if box and box.tools else None]
    text = "\n\n".join(p for p in parts if p)
    return [{"role": "system", "content": text}] if text else []


def turn(
    client: Client, model: str, messages: list[dict], box: Toolbox | None, gauge: Gauge | None = None,
    pause: bool = False, **options
) -> Iterator[tuple[str, Any]]:
    """Get a reply, running tools as asked, and add everything to messages.

    Yields what the client yields, except "tool_calls", plus:
    "waiting" before each request to the model, "tool" (call) before a tool runs
    and "tool_done" (call, status, result) after it. While another agent works
    on a run_agent call, its tool events come as "helper" (agent name, kind, value).
    "trimmed" (number) says that old tool results were shortened to save space.
    "paused" (number) ends a request after that many rounds, so that the user can let it
    continue. Without pause, as where nobody can do that, Agent mode fails instead.
    "tests" (text) says how a run of the project's tests ended. In Code mode they run
    at the end if files were changed, and the model gets a failure back to correct it.
    "checklist" (steps) comes instead of the tool events when the model updates its checklist,
    and "unticked" (text) at the end if it leaves steps open.
    "usage" also has the model, and the agent if it was a helper's request.
    """
    gauge = gauge or Gauge()
    if box:
        box.model = client.real_name(model)
    careful = box is not None and box.changes is not None
    step, spare = 0, MAX_STEPS  # rounds that only tick off a step do not count, up to a limit
    most = coding.STEPS if careful else MAX_STEPS
    while step < most:
        step += 1
        yield "waiting", None
        parts: list[str] = []
        calls: list[dict] = []
        tools = (box.schemas() if box else None) or None
        size = gauge.tokens(messages, tools)
        limit = client.context_size(model) if size > ASK_FROM else client.known_size(model)
        if limit and size > TRIM_AT * limit:
            if number := trim(messages, (size - TRIM_TO * limit) * gauge.ratio):
                yield "trimmed", number
        sent = gauge.characters(messages, tools)
        for kind, value in client.chat(model, messages, tools=tools, **options):
            if kind == "tool_calls":
                calls = value
                continue
            if kind == "text":
                parts.append(value)
            elif kind == "usage":
                gauge.learn(sent, value.get("prompt", 0))
                value = value | {"model": model}
            yield kind, value
        text = "".join(parts)
        if not calls or not box:
            if text:
                messages.append({"role": "assistant", "content": text})
            if text and box and (left := checklist.warning(box.checklist)):
                yield "unticked", left
            if not careful or not box.tests_due():
                return
            if not text:
                messages.append({"role": "assistant", "content": "The changes are made."})
            call = {"id": f"tests{box.test_runs}", "name": coding.RUN_TESTS, "arguments": "{}"}
            yield "tool", call
            status, result = box.call(call["name"], call["arguments"])
            yield "tool_done", (call, status, result)
            yield "tests", box.tests_note(status)
            if status == "ok" and box.changes.tested is False and box.test_runs <= coding.FIXES:
                messages.append({"role": "user", "content": coding.FAILED.replace("{result}", result)})
                continue
            box.changes.reports.append(
                f"After your last answer, llmc ran the tests. {box.tests_note(status)}"
                + ("" if box.changes.tested else f"\n{coding.shorten(result, 2000)}")
            )
            return
        messages.append(
            {
                "role": "assistant",
                "content": text,
                "tool_calls": [
                    {
                        "id": c["id"],
                        "type": "function",
                        "function": {"name": c["name"], "arguments": c["arguments"] or "{}"},
                    }
                    for c in calls
                ],
            }
        )
        before = box.checklist
        for c in calls:
            if c["name"] == checklist.TOOL:
                status, result = box.call(c["name"], c["arguments"])
                messages.append({"role": "tool", "tool_call_id": c["id"], "content": result})
                if status == "ok":
                    yield "checklist", box.checklist
                else:
                    yield "tool", c
                    yield "tool_done", (c, status, result)
                continue
            yield "tool", c
            if c["name"] == "run_agent" and "run_agent" in box.tools:
                status, result = yield from _delegate(client, model, box, c["arguments"], options)
            else:
                status, result = box.call(c["name"], c["arguments"])
            messages.append({"role": "tool", "tool_call_id": c["id"], "content": result + box.remind()})
            yield "tool_done", (c, status, result)
            if c["name"] == coding.RUN_TESTS and careful:
                yield "tests", box.tests_note(status)
        if spare and box.checklist != before and all(c["name"] == checklist.TOOL for c in calls):
            spare, step = spare - 1, step - 1
    if careful or pause:
        messages.append({"role": "assistant", "content": coding.PAUSED})
        yield "paused", most
        return
    raise LlmcError(f"stopped after {most} rounds of tool calls without a final answer", "Give it less to do at once.")


def _delegate(
    client: Client, model: str, box: Toolbox, arguments: str, options: dict
) -> Iterator[tuple[str, Any]]:
    """Let another agent do a task. Returns (status, text for the calling model)."""
    began, start = time.time(), time.monotonic()
    status = result = "stopped"
    try:
        status, result = yield from _help(client, model, box, arguments, options)
        return status, result
    finally:
        detail = result if status == "failed" else ""
        box.record("run_agent", arguments, began, status, time.monotonic() - start, detail)


def _help(
    client: Client, model: str, box: Toolbox, arguments: str, options: dict
) -> Iterator[tuple[str, Any]]:
    try:
        persona, task, tools = box.helper(arguments)
        messages = system_messages(box.cfg, tools, persona)
        messages[0]["content"] += f"\n\n{HELPER}" + (f" {coding.HELPER}" if box.changes else "")
        messages.append({"role": "user", "content": task})
        for kind, value in turn(client, persona.model or model, messages, tools, **options):
            if kind in ("tool", "tool_done"):
                yield "helper", (persona.name, kind, value)
            elif kind == "usage":
                yield kind, value | {"agent": persona.name}
            else:
                yield "idle", None  # lets the caller notice a stop request
    except (ToolError, LlmcError) as e:
        return "failed", f"Error: {e}"
    if messages[-1]["role"] != "assistant":
        return "failed", f"Error: agent {persona.name} gave no answer"
    answer = messages[-1]["content"]
    if len(answer) > MAX_OUTPUT:
        answer = answer[:MAX_OUTPUT] + "\n[cut off]"
    return "ok", answer
