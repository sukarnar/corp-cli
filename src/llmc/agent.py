"""One turn of a conversation, shared by the command line and the GUI."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from .agents import Agent
from .client import Client
from .config import Config
from .errors import LlmcError
from .tools import Toolbox

MAX_STEPS = 25  # model replies per request, so a confused model cannot loop forever


def system_messages(cfg: Config, box: Toolbox | None, persona: Agent | None = None) -> list[dict]:
    parts = [cfg.system, persona.body if persona else None, box.system_prompt() if box and box.tools else None]
    text = "\n\n".join(p for p in parts if p)
    return [{"role": "system", "content": text}] if text else []


def turn(
    client: Client, model: str, messages: list[dict], box: Toolbox | None, **options
) -> Iterator[tuple[str, Any]]:
    """Get a reply, running tools as asked, and add everything to messages.

    Yields what the client yields, except "tool_calls", plus:
    "waiting" before each request to the model, "tool" (call) before a tool runs
    and "tool_done" (call, status, result) after it.
    """
    for _ in range(MAX_STEPS):
        yield "waiting", None
        parts: list[str] = []
        calls: list[dict] = []
        tools = (box.schemas() if box else None) or None
        for kind, value in client.chat(model, messages, tools=tools, **options):
            if kind == "tool_calls":
                calls = value
                continue
            if kind == "text":
                parts.append(value)
            yield kind, value
        text = "".join(parts)
        if not calls or not box:
            if text:
                messages.append({"role": "assistant", "content": text})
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
        for c in calls:
            yield "tool", c
            status, result = box.call(c["name"], c["arguments"])
            messages.append({"role": "tool", "tool_call_id": c["id"], "content": result})
            yield "tool_done", (c, status, result)
    raise LlmcError(f"stopped after {MAX_STEPS} rounds of tool calls without a final answer")
