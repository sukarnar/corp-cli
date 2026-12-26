"""Answers as JSON, for scripts: "llmc ask --json" and "--schema FILE".

The server is asked to enforce the format, but not every server can, and some
ignore it without a word. So the answer is always checked here as well.
"""

from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from .errors import ConfigError, LlmcError
from .text import read_text

SHOWN = 10  # problems reported at once

TYPES = {
    "string": lambda v: isinstance(v, str),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "integer": lambda v: not isinstance(v, bool) and (isinstance(v, int) or (isinstance(v, float) and v.is_integer())),
    "boolean": lambda v: isinstance(v, bool),
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
    "null": lambda v: v is None,
}

# Keywords, by what their value must be. Unknown ones are refused: a rule that
# is silently not checked would be worse than an error.
NOTES = {
    "$schema", "$id", "$comment", "title", "description", "default", "examples", "deprecated",
    "format", "discriminator",
}  # fmt: skip
ONE = {"additionalProperties", "items", "not", "if", "then", "else"}  # a schema
MANY = {"anyOf", "oneOf", "allOf", "prefixItems"}  # a list of schemas
NAMED = {"properties", "$defs", "definitions"}  # a table of schemas
SIZES = {"minLength", "maxLength", "minItems", "maxItems", "minProperties", "maxProperties"}
NUMBERS = {"minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf"}
OTHER = {"type", "enum", "const", "required", "pattern", "uniqueItems", "$ref"}


class AnswerError(LlmcError):
    """The model answered, but not in the format that was asked for."""

    exit_code = 6


def _same(a: Any, b: Any) -> bool:
    """Equal in JSON, where 1 and true differ."""
    if isinstance(a, bool) or isinstance(b, bool):
        return a is b
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(map(_same, a, b))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_same(a[k], b[k]) for k in a)
    return a == b


def _multiple(value: float, step: float) -> bool:
    if isinstance(value, int) and isinstance(step, int):
        return value % step == 0
    try:
        share = value / step
        return abs(share - round(share)) <= 1e-9 * max(1, abs(share))  # 0.3 is a multiple of 0.1
    except OverflowError:
        return False


def _short(value: Any) -> str:
    text = json.dumps(value, ensure_ascii=False)
    return text if len(text) <= 80 else f"{text[:79]}…"


class Format:
    """What the answer must look like: any JSON, or JSON that fits a schema."""

    def __init__(self, schema: dict | None = None, name: str = "answer"):
        self.schema = schema
        self.name = re.sub(r"[^A-Za-z0-9_-]", "_", name)[:64] or "answer"
        if schema is not None:
            try:
                self._inspect(schema, "#")
            except RecursionError:
                raise ConfigError("the schema is nested too deeply") from None

    @classmethod
    def load(cls, name: str) -> Format:
        path = Path(name)
        try:
            schema = json.loads(read_text(path.read_bytes(), name))
        except OSError as e:
            raise ConfigError(f"cannot read the schema {name}: {e.strerror or e}") from None
        except (ValueError, RecursionError) as e:
            raise ConfigError(f"the schema {name} is not valid JSON: {e}") from None
        if not isinstance(schema, dict):
            raise ConfigError(f"the schema {name} must be a JSON object")
        try:
            return cls(schema, path.stem)
        except ConfigError as e:
            raise ConfigError(f"{name}: {e}", e.hint) from None

    # --- the schema itself

    def _inspect(self, schema: Any, where: str) -> None:
        if isinstance(schema, bool):
            return
        if not isinstance(schema, dict):
            raise ConfigError(f"{where} must be a schema")

        def need(right: bool, what: str) -> None:
            if not right:
                raise ConfigError(f"{where}/{key} must be {what}")

        for key, value in schema.items():
            if key in NOTES:
                continue
            if key in ONE:
                self._inspect(value, f"{where}/{key}")
            elif key in MANY:
                need(isinstance(value, list) and bool(value), "a list of schemas")
                for i, part in enumerate(value):
                    self._inspect(part, f"{where}/{key}/{i}")
            elif key in NAMED:
                need(isinstance(value, dict), "an object with schemas")
                for name, part in value.items():
                    self._inspect(part, f"{where}/{key}/{name}")
            elif key in SIZES:
                need(type(value) is int and value >= 0, "a whole number")
            elif key in NUMBERS:
                need(TYPES["number"](value) and (key != "multipleOf" or value > 0), "a number")
            elif key == "type":
                kinds = value if isinstance(value, list) else [value]
                need(bool(kinds) and all(isinstance(k, str) and k in TYPES for k in kinds), f"one of {', '.join(TYPES)}")
            elif key == "enum":
                need(isinstance(value, list) and bool(value), "a list of values")
            elif key == "required":
                need(isinstance(value, list) and all(isinstance(v, str) for v in value), "a list of names")
            elif key == "uniqueItems":
                need(isinstance(value, bool), "true or false")
            elif key == "pattern":
                try:
                    re.compile(value)
                except (re.error, TypeError) as e:
                    raise ConfigError(f"{where}/pattern cannot be used: {e}") from None
            elif key == "$ref":
                self._follow(value, where)
            elif key != "const":
                known = sorted(ONE | MANY | NAMED | SIZES | NUMBERS | OTHER)
                raise ConfigError(f"{where}: llmc cannot check {key!r}", f"It knows: {', '.join(known)}")

    def _target(self, ref: Any, where: str) -> Any:
        if not isinstance(ref, str) or not re.match(r"#(/|$)", ref):
            raise ConfigError(f"{where}/$ref must point into the same file, such as #/$defs/NAME")
        found: Any = self.schema
        for part in ref.split("/")[1:]:
            part = unquote(part).replace("~1", "/").replace("~0", "~")
            if isinstance(found, list) and part.isdecimal() and int(part) < len(found):
                found = found[int(part)]
            elif isinstance(found, dict) and part in found:
                found = found[part]
            else:
                raise ConfigError(f"{where}/$ref points to {ref}, which does not exist")
        if not isinstance(found, (dict, bool)):
            raise ConfigError(f"{where}/$ref points to {ref}, which is not a schema")
        return found

    def _follow(self, ref: Any, where: str) -> None:
        seen = set()
        while True:
            if ref in seen:
                raise ConfigError(f"{where}/$ref leads back to itself")
            found = self._target(ref, where)
            seen.add(ref)
            if not isinstance(found, dict) or "$ref" not in found:
                return
            ref = found["$ref"]

    # --- the request

    def option(self) -> dict:
        """The setting that makes a server enforce the format."""
        if self.schema is None:
            return {"type": "json_object"}
        return {"type": "json_schema", "json_schema": {"name": self.name, "schema": self.schema}}

    def instructions(self) -> str:
        """Said in words too: for servers that cannot enforce it, and because models then do better."""
        text = "Answer with JSON only: no other text and no code fence."
        if self.schema is not None:
            text += f" It must fit this JSON schema:\n{json.dumps(self.schema, ensure_ascii=False)}"
        return text

    def correction(self, problems: list[str]) -> str:
        listing = "\n".join(f"- {p}" for p in problems)
        return f"That answer cannot be used:\n{listing}\n\nGive the whole answer again, corrected. {self.instructions()}"

    # --- the answer

    def read(self, text: str) -> tuple[Any, list[str]]:
        """The value, and what is wrong with it."""
        text = text.rpartition("</think>")[2].strip()  # some servers leave the reasoning in
        fences = re.findall(r"^```(?:json)?[ \t]*\n(.*?)\n[ \t]*```[ \t]*$", text, re.S | re.M | re.I)
        if len(fences) == 1 and text[:1] not in ("{", "["):
            text = fences[0]

        def refuse(name: str) -> None:
            raise ValueError(f"{name} does not exist in JSON")

        def number(digits: str) -> float:
            if math.isinf(found := float(digits)):
                raise ValueError(f"{digits[:40]} is too large")
            return found

        try:
            value = json.loads(text, parse_constant=refuse, parse_float=number)
        except json.JSONDecodeError as e:
            return None, [f"it is not valid JSON: {e.msg}, line {e.lineno}, column {e.colno}"]
        except (ValueError, RecursionError) as e:
            return None, [f"it is not valid JSON: {e}"]
        if self.schema is None:
            return value, []
        try:
            return value, self._check(value, self.schema, "$")[:SHOWN]
        except RecursionError:
            return None, ["it is nested too deeply"]

    def _check(self, value: Any, schema: Any, at: str) -> list[str]:
        if isinstance(schema, bool):
            return [] if schema else [f"{at}: nothing is allowed here"]
        found: list[str] = []
        say = lambda text: found.append(f"{at}: {text}")  # noqa: E731
        check = lambda part: self._check(value, part, at)  # noqa: E731

        if "$ref" in schema:
            found += check(self._target(schema["$ref"], at))
        if "type" in schema:
            kinds = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
            if not any(TYPES[k](value) for k in kinds):
                say(f"must be {' or '.join(kinds)}, not {_short(value)}")
                return found  # the rest would only repeat this
        if "enum" in schema and not any(_same(value, v) for v in schema["enum"]):
            say(f"must be one of {', '.join(map(_short, schema['enum']))}, not {_short(value)}")
        if "const" in schema and not _same(value, schema["const"]):
            say(f"must be {_short(schema['const'])}, not {_short(value)}")

        for part in schema.get("allOf", ()):
            found += check(part)
        if "anyOf" in schema:
            tries = [check(part) for part in schema["anyOf"]]
            if all(tries):
                found += min(tries, key=len)
        if "oneOf" in schema:
            tries = [check(part) for part in schema["oneOf"]]
            fitting = sum(not t for t in tries)
            if not fitting:
                found += min(tries, key=len)
            elif fitting > 1:
                say(f"must fit exactly one of the choices of oneOf, but fits {fitting}")
        if "not" in schema and not check(schema["not"]):
            say("has a form that is ruled out by not")
        if "if" in schema:
            found += check(schema.get("else" if check(schema["if"]) else "then", True))

        if isinstance(value, str):
            self._size(len(value), schema, "Length", "characters", say)
            if "pattern" in schema and not re.search(schema["pattern"], value):
                say(f"must match the pattern {schema['pattern']}, not {_short(value)}")
        elif TYPES["number"](value):
            for key, fits, words in (
                ("minimum", lambda n: value >= n, "at least"),
                ("maximum", lambda n: value <= n, "at most"),
                ("exclusiveMinimum", lambda n: value > n, "more than"),
                ("exclusiveMaximum", lambda n: value < n, "less than"),
            ):
                if key in schema and not fits(schema[key]):
                    say(f"must be {words} {schema[key]}, not {value}")
            if step := schema.get("multipleOf"):
                if not _multiple(value, step):
                    say(f"must be a multiple of {step}, not {value}")
        elif isinstance(value, list):
            self._size(len(value), schema, "Items", "items", say)
            if schema.get("uniqueItems") and any(_same(a, b) for i, a in enumerate(value) for b in value[:i]):
                say("must not have the same item twice")
            first = schema.get("prefixItems", [])
            for i, item in enumerate(value):
                part = first[i] if i < len(first) else schema.get("items", True)
                found += self._check(item, part, f"{at}[{i}]")
        elif isinstance(value, dict):
            self._size(len(value), schema, "Properties", "properties", say)
            known = schema.get("properties", {})
            for name in schema.get("required", ()):
                if name not in value:
                    say(f"{name!r} is missing")
            for name, item in value.items():
                if name in known:
                    found += self._check(item, known[name], f"{at}.{name}")
                elif schema.get("additionalProperties", True) is False:
                    say(f"{name!r} is not allowed")
                else:
                    found += self._check(item, schema.get("additionalProperties", True), f"{at}.{name}")
        return found

    @staticmethod
    def _size(size: int, schema: dict, what: str, unit: str, say) -> None:
        low, high = schema.get(f"min{what}", 0), schema.get(f"max{what}")
        if size < low:
            say(f"must have at least {low} {unit}, not {size}")
        if high is not None and size > high:
            say(f"must have at most {high} {unit}, not {size}")
