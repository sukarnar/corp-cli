"""llmc ask --json and --schema."""

import io
import json

import pytest
from test_context import Counting, srv  # noqa: F401 (fixtures)
from test_llmc import isolated, run  # noqa: F401
from test_tools import work  # noqa: F401

from llmc import cli, store
from llmc.errors import ConfigError
from llmc.structured import Format

SCHEMA = {
    "type": "object",
    "properties": {"kind": {"enum": ["a", "b"]}, "count": {"type": "integer", "minimum": 0}},
    "required": ["kind", "count"],
    "additionalProperties": False,
}
GOOD = '{"kind": "a", "count": 2}'


@pytest.fixture
def ask(srv, run, work):  # noqa: F811
    (work / "s.json").write_text(json.dumps(SCHEMA))

    def go(*script, args=("--schema", "s.json")):
        srv.script = list(script)
        return run("ask", "sort it", "-m", "m", "--base-url", srv.url, *args)

    return go


def test_good_answer(ask, srv):  # noqa: F811
    code, out, err = ask(GOOD)
    assert (code, json.loads(out), err) == (0, {"kind": "a", "count": 2}, "")
    body = srv.seen[0]
    assert body["response_format"]["json_schema"] == {"name": "s", "schema": SCHEMA}
    assert '"enum": ["a", "b"]' in body["messages"][-1]["content"]


def test_json_without_a_schema(ask, srv):  # noqa: F811
    code, out, _ = ask('["é"]', args=("--json",))
    assert code == 0 and out == '["\\u00e9"]\n'
    assert srv.seen[0]["response_format"] == {"type": "json_object"}


def test_second_try(ask, srv):  # noqa: F811
    code, out, _ = ask('{"kind": "z"}', GOOD)
    assert code == 0 and json.loads(out)["count"] == 2
    assert [m["role"] for m in srv.seen[1]["messages"]] == ["user", "assistant", "user"]
    told = srv.seen[1]["messages"][-1]["content"]
    assert "$.kind: must be one of" in told and "'count' is missing" in told


@pytest.mark.parametrize("script", [["no", "still no"], ["", ""], [GOOD[:-1], GOOD[:-1]]])
def test_gives_up_after_the_second_try(ask, srv, script):  # noqa: F811
    code, out, err = ask(*script)
    assert (code, out) == (6, "") and "right format" in err and len(srv.seen) == 2


def test_empty_first_answer_keeps_roles_alternating(ask, srv):  # noqa: F811
    assert ask("", GOOD)[0] == 0
    assert [m["role"] for m in srv.seen[1]["messages"]] == ["user"]


def test_server_that_cannot_enforce(ask, srv):  # noqa: F811
    class Refusing(Counting):
        def do_POST(self):
            size = int(self.headers["Content-Length"])
            raw = self.rfile.read(size)
            if b"response_format" in raw:
                self.server.refused += 1
                return self.reply(400, "application/json", b'{"error":"unsupported"}')
            self.rfile = io.BytesIO(raw)
            super().do_POST()

    srv.refused, srv.RequestHandlerClass = 0, Refusing
    code, out, err = ask("no", GOOD)
    assert code == 0 and json.loads(out)["kind"] == "a", err
    assert srv.refused == 2  # with and without token counts, and not again at the second try


def test_cut_off_answer_is_an_error(ask, srv):  # noqa: F811
    class Cutting(Counting):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            event = {"choices": [{"delta": {"content": "{}"}, "finish_reason": "length"}]}
            self.reply(200, "text/event-stream", b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n")

    srv.RequestHandlerClass = Cutting
    code, out, err = ask(args=("--json",))
    assert (code, out) == (6, "") and "--max-tokens" in err


def test_with_tools_the_format_comes_last(ask, srv):  # noqa: F811
    code, out, err = ask([("read_file", {"path": "a.txt"})], "It is a.", GOOD, args=("--schema", "s.json", "--tools"))
    assert code == 0 and json.loads(out)["kind"] == "a", err
    assert ["response_format" in b for b in srv.seen] == [False, False, True]
    assert ["tools" in b for b in srv.seen] == [True, True, False]


def test_saved_as_a_chat(ask, monkeypatch):
    monkeypatch.setattr(cli, "is_person", lambda: True)
    ask(GOOD)
    (info,) = store.recent()
    chat = store.load(info.id)
    assert chat.last_prompt() == "sort it" and chat.messages[-1]["content"] == GOOD


@pytest.mark.parametrize(
    "text,why",
    [("{", "not valid JSON"), ("[]", "JSON object"), ('{"typo": 1}', "cannot check 'typo'"), (None, "cannot read")],
)
def test_bad_schema_is_found_before_anything_is_sent(ask, srv, work, text, why):  # noqa: F811
    (work / "s.json").unlink() if text is None else (work / "s.json").write_text(text)
    code, _, err = ask(GOOD)
    assert code == 2 and why in err and srv.seen == []


@pytest.mark.parametrize(
    "text",
    ["[1]", "```json\n[1]\n```", "Here it is:\n```\n[1]\n```\nDone.", "<think>[2]</think>\n[1]", "  [1]\n"],
)
def test_wrapping_is_removed(text):
    assert Format().read(text) == ([1], [])


@pytest.mark.parametrize("text", ["", "x", "[1] [2]", "[NaN]", "[Infinity]", "1e999", "{'a': 1}", "[" * 100_000])
def test_not_json(text):
    assert Format().read(text)[1]


# (schema, values that fit, values that do not)
CASES = [
    ({"type": "integer"}, [1, 1.0, -3], [1.5, True, "1", None]),
    ({"type": "number"}, [1, 1.5], [True, "1"]),
    ({"type": ["string", "null"]}, ["", None], [0, False]),
    ({"enum": [1, "a"]}, [1, "a"], [True, "b"]),
    ({"const": False}, [False], [0, None]),
    ({"const": [1]}, [[1]], [[True]]),
    ({"minLength": 2, "maxLength": 3}, ["ab", "äöü", 5], ["a", "abcd"]),
    ({"pattern": "^[A-Z]+-\\d+$"}, ["ABC-1"], ["abc-1", "ABC"]),
    ({"minimum": 0, "exclusiveMaximum": 10}, [0, 9.9], [-1, 10]),
    ({"maximum": 1, "exclusiveMinimum": 0}, [1, 0.1], [0, 2]),
    ({"multipleOf": 0.1}, [0.3, 1], [0.35, 10**400]),
    ({"multipleOf": 3}, [9, 3 * 10**400], [10, 10**400]),
    ({"items": {"type": "string"}, "minItems": 1, "maxItems": 2}, [["a"]], [[], [1], ["a", "b", "c"]]),
    ({"uniqueItems": True}, [[1, True, "1"]], [[1, 1], [{"a": 1}, {"a": 1}]]),
    ({"prefixItems": [{"type": "string"}], "items": False}, [["a"], []], [[1], ["a", 1]]),
    ({"properties": {"a": {"type": "string"}}}, [{}, {"a": "x", "b": 1}], [{"a": 1}]),
    ({"additionalProperties": {"type": "integer"}}, [{"x": 1}], [{"x": "1"}]),
    ({"minProperties": 1, "maxProperties": 1}, [{"a": 1}], [{}, {"a": 1, "b": 2}]),
    ({"anyOf": [{"type": "string"}, {"minimum": 5, "type": "integer"}]}, ["a", 5], [4, None]),
    ({"oneOf": [{"type": "integer"}, {"type": "number"}]}, [1.5], [1, "a"]),
    ({"allOf": [{"minimum": 1}, {"maximum": 2}]}, [1], [0, 3]),
    ({"not": {"type": "null"}}, [1], [None]),
    ({"if": {"type": "string"}, "then": {"minLength": 2}, "else": {"minimum": 2}}, ["ab", 2], ["a", 1]),
    ({"if": {"type": "string"}, "then": {"minLength": 2}}, ["ab", 1], ["a"]),
    (
        {"$ref": "#/$defs/tree", "$defs": {"tree": {"type": "object", "additionalProperties": {"$ref": "#/$defs/tree"}}}},
        [{}, {"a": {"b": {}}}],
        [{"a": {"b": 1}}],
    ),
    ({"$defs": {"a/b": {"type": "null"}}, "$ref": "#/$defs/a~1b"}, [None], [1]),
]


@pytest.mark.parametrize("schema,right,wrong", CASES)
def test_checks(schema, right, wrong):
    form = Format(schema)
    for value in right:
        assert form.read(json.dumps(value))[1] == [], value
    for value in wrong:
        assert form.read(json.dumps(value))[1], value


@pytest.mark.parametrize(
    "schema",
    [
        {"type": "text"}, {"type": []}, {"type": [[]]}, {"properties": []}, {"required": "a"}, {"enum": []}, {"anyOf": []},
        {"minLength": -1}, {"minimum": "1"}, {"multipleOf": 0}, {"pattern": "("}, {"pattern": 1}, {"items": 1},
        {"$ref": "other.json"}, {"$ref": "#/$defs/x"}, {"$ref": "#"}, {"$ref": 1}, {"properties": {"a": {"nullable": True}}},
        {"$defs": {"a": {"$ref": "#/$defs/b"}, "b": {"$ref": "#/$defs/a"}}},
    ],
)  # fmt: skip
def test_unusable_schemas_are_refused(schema):
    with pytest.raises(ConfigError):
        Format(schema)


def test_loops_through_anyof_do_not_crash():
    form = Format({"$defs": {"a": {"anyOf": [{"$ref": "#/$defs/a"}]}}, "$ref": "#/$defs/a"})
    assert form.read("1")[1]
