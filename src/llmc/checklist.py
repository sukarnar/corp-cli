"""The list of steps that the model keeps while it works, so that it and the user see what is left."""

from __future__ import annotations

import re

from . import symbols
from .text import visible

TOOL = "update_checklist"
MOST, LONGEST = 30, 200
REMIND = 6  # tool calls without an update
MARKS = {"x": "done", "✓": "done", "✔": "done", ">": "now", "~": "now", "/": "now", "-": "left out"}
SIGNS = {"done": "x", "now": ">", "left out": "-", "open": " "}
REPEATED = re.compile(r"\s*[(\[](done|completed|in progress|to do|pending)[)\]]$", re.I)  # the mark says it already
LINE = re.compile(r"\s*(?:(?:[-*+]|\d+[.)])\s+)?(?:\[(.?)\])?\s*(.*?)\s*")

Steps = list[list[str]]  # state and text of each

ABOUT = "Show the user a checklist of your steps, and tick them off. Each call replaces the whole list."
FORMAT = (
    "All steps in order, one per line. Begin each with [x] if it is done, [>] for the one you work on now, "
    "[ ] if it is still to do, or [-] if it is not needed any more"
)
PROMPT = f"""\
Before your first tool call for a request, count the steps it needs. If there are four or more, your first call is {TOOL} with all steps. Call it again when you finish a step, together with the next tool. Tick a step off only after you saw that it worked. If one cannot be done, leave it open and say why in your answer. Before your final answer, bring the list up to date.
Do not use it for questions and short tasks. If the user asks for something else, start a new list. It asks for no permission: approvals stay as they are."""


def parse(text: str) -> Steps:
    """Raises ValueError if this is no checklist."""
    if "\n" not in text:
        text = text.replace("\\n", "\n")  # escaped twice
    found = []
    for line in text.splitlines():
        mark, step = LINE.fullmatch(line).groups()
        step = "".join(value for _, value in symbols.readable([("text", step)]))
        step = REPEATED.sub("", " ".join(visible(step).replace("**", "").split()))
        if step:
            found.append((mark, step if len(step) <= LONGEST else f"{step[: LONGEST - 1]}…"))
    if any(mark is not None for mark, _ in found):  # the others are headings
        found = [one for one in found if one[0] is not None]
    if not found:
        raise ValueError(f"the checklist is empty. {FORMAT}")
    if len(found) > MOST:
        raise ValueError(f"the checklist has {len(found)} steps; use at most {MOST}")
    return [[MARKS.get((mark or "").lower(), "open"), step] for mark, step in found]


def count(steps: Steps) -> str:
    needed = [state for state, _ in steps if state != "left out"]
    return f"{needed.count('done')} of {len(needed)} done"


def unfinished(steps: Steps) -> list[str]:
    return [step for state, step in steps if state in ("open", "now")]


def answer(steps: Steps) -> str:
    """For the model, after an update."""
    left = unfinished(steps)
    return f"The user sees the list: {count(steps)}." + (f" Next: {left[0]}" if left else " Now give your final answer.")


def reminder(steps: Steps) -> str:
    return (
        f"\n\n[Automatic message from llmc] Your checklist still says {count(steps)}, next: {unfinished(steps)[0]}. "
        f"If that changed, call {TOOL} together with your next tool."
    )


def warning(steps: Steps) -> str:
    """For the user, when the model ends its work with open steps, or nothing."""
    left = unfinished(steps)
    if not left:
        return ""
    return (
        f"Not ticked off on the checklist: {'; '.join(left[:3])}{f' and {len(left) - 3} more' if len(left) > 3 else ''}. "
        "Check whether this was done."
    )


def lines(steps: Steps, before: Steps | None) -> list[str]:
    """To print: the whole list if its steps are new, otherwise only how far it is."""
    if before and [step for _, step in before] == [step for _, step in steps]:
        now = next((step for state, step in steps if state == "now"), None)
        return [f"[checklist: {count(steps)}{f'; now: {now}' if now else ''}]"]
    return [f"[checklist: {count(steps)}]", *(f"  [{SIGNS[state]}] {step}" for state, step in steps)]
