"""Token counts, the limit of the model, shortening and /compact."""

import json
import threading

import pytest
from test_gui import Page, kinds, start  # noqa: F401
from test_llmc import Handler, Server, isolated, run  # noqa: F401 (fixtures)
from test_store import _exact_clock  # noqa: F401
from test_tools import work  # noqa: F401

from llmc import config, context, store, usage
from llmc.errors import ConfigError, LlmcError


class Counting(Handler):
    """Like vLLM: counts tokens if asked, and says how much a model can take in."""

    def do_GET(self):
        self.server.asked += 1
        model = {"id": "m"} | ({"max_model_len": self.server.limit} if self.server.limit else {})
        self.reply(200, "application/json", json.dumps({"data": [model]}).encode())

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.seen.append(body)
        if self.server.mode == "old" and "stream_options" in body:
            return self.reply(400, "application/json", b'{"error":"Extra inputs are not permitted"}')
        if self.server.mode == "too long":
            text = b'{"error":{"message":"This model\'s maximum context length is 4096 tokens."}}'
            return self.reply(400, "application/json", text)
        step = self.server.script.pop(0)
        if isinstance(step, str):
            choice = {"delta": {"content": step}}
        else:
            calls = [
                {"index": i, "id": f"c{i}", "function": {"name": name, "arguments": json.dumps(args)}}
                for i, (name, args) in enumerate(step)
            ]
            choice = {"delta": {"tool_calls": calls}}
        events = [{"choices": [choice]}]
        if "stream_options" in body:
            size = len(json.dumps(body["messages"])) // 4
            events.append({"choices": [], "usage": {"prompt_tokens": size, "completion_tokens": 7}})
        out = b"".join(b"data: " + json.dumps(e).encode() + b"\n\n" for e in events)
        self.reply(200, "text/event-stream", out + b"data: [DONE]\n\n")


@pytest.fixture
def srv():
    s = Server(("127.0.0.1", 0), Counting)
    s.seen, s.mode, s.script, s.limit, s.asked = [], "", [], None, 0
    threading.Thread(target=s.serve_forever, args=(0.02,), daemon=True).start()
    s.url = f"http://127.0.0.1:{s.server_port}/v1"
    yield s
    s.shutdown()
    s.server_close()


@pytest.fixture
def talk(srv, run, work, monkeypatch):  # noqa: F811
    def go(*lines, script=(), args=()):
        typed = iter(lines)

        def fake_input(_):
            try:
                return next(typed)
            except StopIteration:
                raise EOFError from None

        monkeypatch.setattr("builtins.input", fake_input)
        srv.script = list(script)
        return run("chat", "-m", "m", "--base-url", srv.url, *args)

    return go


def conversation(tool_text="x" * 5000, name="read_file", rounds=3):
    messages = [{"role": "user", "content": "go"}]
    for _ in range(rounds):  # the same ID each time, as some servers do
        call = {"id": "c0", "type": "function", "function": {"name": name, "arguments": "{}"}}
        messages.append({"role": "assistant", "content": "", "tool_calls": [call]})
        messages.append({"role": "tool", "tool_call_id": "c0", "content": tool_text})
    return messages


# --- counting ---------------------------------------------------------------


def test_usage_is_shown_and_recorded(srv, run):  # noqa: F811
    srv.script = ["hello"]
    _, out, err = run("ask", "hi", "-m", "m", "--base-url", srv.url, "--show-usage")
    assert out.strip() == "hello" and "7 out" in err
    (line,) = usage.path().read_text().splitlines()
    entry = json.loads(line)
    assert (entry["model"], entry["completion"], entry["agent"]) == ("m", 7, None)
    assert "hi" not in line and "hello" not in line
    _, out, _ = run("usage")
    assert out.splitlines()[-1].split()[:2] == ["Total", "1"]


def test_server_that_refuses_to_count(talk, srv):
    srv.mode = "old"
    _, out, err = talk("a", "b", script=["one", "two"])
    assert "one" in out and "two" in out, err
    # Asked once, then never again
    assert ["stream_options" in body for body in srv.seen] == [True, False, False]
    assert not usage.path().exists()


def test_no_record_without_history(talk):
    talk("a", script=["one"], args=("--no-history",))
    assert not usage.path().exists()


def test_usage_report(run):  # noqa: F811
    cfg = config.Config()
    for model, agent in (("big", None), ("big", "git"), ("small", None)):
        n = 1000 if model == "big" else 10
        usage.record(cfg, {"model": model, "prompt": n, "completion": n, "seconds": 2.0}, agent)
    with usage.path().open("a") as f:
        f.write('damaged\n{"time": 1}\n[]\n{"time": 1, "model": "ancient", "prompt": 1, "completion": 1, "seconds": 1}\n')
    out = run("usage")[1].splitlines()
    assert [line.split()[0] for line in out] == ["Model", "big", "small", "Total"]
    assert out[1].split()[1:] == ["2", "2,000", "2,000", "500"]
    assert "git" in run("usage", "--by", "agent")[1]
    assert run("usage", "--days", "0")[0] == 2
    assert run("usage", "--delete")[0] == 0 and "Nothing recorded" in run("usage")[2]


@pytest.mark.parametrize("reported", [None, [], {"prompt_tokens": None}, {"prompt_tokens": True}, {"prompt_tokens": -1}])
def test_strange_counts_are_ignored(reported):
    assert usage.counts(reported) == {}


# --- the limit --------------------------------------------------------------


def test_limit_from_the_configuration(tmp_path):
    file = tmp_path / ".llmc" / "config.toml"
    file.parent.mkdir()
    file.write_text('context = { "a.1" = 8192 }\n[profiles.p]\nbase_url = "https://x.test/v1"\n')
    assert config.load().context == {"a.1": 8192}
    assert config.load(profile="p").context is None  # it belongs to the other server
    for bad in ("true", "100", '"8k"', '{ a = "x" }', "{ a = true }"):
        file.write_text(f"context = {bad}\n")
        with pytest.raises(ConfigError, match="context"):
            config.load()


def test_limit_from_the_server(talk, srv):
    srv.limit = 32768
    _, _, err = talk("/context")
    assert "of 32,768 tokens" in err
    srv.limit = None
    _, _, err = talk("/context")
    assert "Set it: context" in err


def test_short_chats_do_not_ask_for_the_limit(talk, srv):
    talk("a", "b", script=["one", "two"])
    assert srv.asked == 0


def test_long_chats_ask_once(talk, srv):
    talk("a" * 20000, "b", "c", script=["1", "2", "3"])
    assert srv.asked == 1


def test_doctor_tells_the_limit(srv, run):  # noqa: F811
    srv.limit = 8192
    out = run("doctor", "--base-url", srv.url)[1]
    assert "m: 8,192 tokens, says the server" in out


def test_error_for_a_chat_that_is_too_long(talk, srv):
    srv.mode = "too long"
    _, _, err = talk("a")
    assert "/compact" in err


# --- shortening -------------------------------------------------------------


def test_trim_spares_the_latest_results_and_skills():
    messages = conversation()
    before = [dict(m) for m in messages]
    originals = list(messages)
    assert context.trim(messages, 1e9) == 2
    assert len(messages[2]["content"]) < 500 and "4700 characters removed" in messages[2]["content"]
    assert messages[-1] == before[-1]
    assert originals == before  # the messages of a turn that fails must stay whole
    assert context.trim(messages, 1e9) == 0
    assert context.trim(conversation(name="load_skill"), 1e9) == 0
    assert context.trim(conversation(), 100) == 1  # no more than needed


def test_long_tool_work_is_shortened(talk, srv, work):  # noqa: F811
    srv.limit = 8192
    (work / "big.txt").write_text("a longer line of text\n" * 1200)
    read = [("read_file", {"path": "big.txt"})]
    _, out, err = talk("read", script=[read] * 4 + ["done"], args=("--tools",))
    assert "done" in out and "old tool result" in err
    results = [m["content"] for m in srv.seen[-1]["messages"] if m["role"] == "tool"]
    assert "characters removed" in results[0] and "characters removed" not in results[-1]
    (info,) = store.recent()
    log = store.load(info.id).log
    assert all(len(e["text"]) > 4000 for e in log if e["type"] == "tool_done")  # still there to read


def test_gauge_learns_within_limits():
    gauge = context.Gauge()
    gauge.learn(9000, 3000)
    assert gauge.ratio == 3
    gauge.learn(9000, 10)  # too short to tell
    assert gauge.ratio == 3
    gauge.learn(100, 3000)
    assert gauge.ratio == 1


# --- /compact ---------------------------------------------------------------


def test_compact_replaces_the_chat(talk, srv):
    long = "tell me " * 300
    _, out, err = talk(long, "second", "/compact the names", "third", script=["one", "two", "THE SUMMARY", "ok"])
    assert "THE SUMMARY" in out and "instead of" in err, err
    request = srv.seen[2]["messages"]
    assert len(request) == 1 and "the names" in request[0]["content"] and "tell me" in request[0]["content"]
    sent = [m["content"] for m in srv.seen[3]["messages"]]
    assert "THE SUMMARY" in sent[0] and sent[1:] == [context.READY, "second", "two", "third"]
    roles = [m["role"] for m in srv.seen[3]["messages"]]
    assert roles == ["user", "assistant"] * 2 + ["user"]
    (info,) = store.recent()
    chat = store.load(info.id)
    assert chat.log[0]["text"].startswith("tell me")  # still there to read
    talk("fourth", script=["ok"], args=("--resume",))
    assert "THE SUMMARY" in srv.seen[-1]["messages"][0]["content"]


@pytest.mark.parametrize("answer,why", [("", "no summary"), ("long " * 2000, "not be shorter")])
def test_failed_compact_changes_nothing(talk, srv, answer, why):
    _, _, err = talk("tell me " * 300, "b", "/compact", "c", script=["one", "two", answer, "ok"])
    assert why in err
    assert [m["content"] for m in srv.seen[-1]["messages"]][1:] == ["one", "b", "two", "c"]


def test_compact_with_nothing_to_do(talk, srv):
    _, _, err = talk("/compact")
    assert "nothing to summarize" in err and srv.seen == [] and store.recent() == []


def test_very_long_chat_is_summarized_in_parts():
    class Fake:
        requests = []

        def context_size(self, model):
            return 4096

        def chat(self, model, messages, **options):
            self.requests.append(messages[0]["content"])
            yield "text", f"summary {len(self.requests)}"

    fake, gauge = Fake(), context.Gauge()
    messages = [{"role": r, "content": f"{i} " * 2000} for i in range(3) for r in ("user", "assistant")]
    *_, (kind, (text, new)) = context.compact(fake, "m", messages, gauge)
    assert kind == "summary" and len(fake.requests) > 2
    assert all(len(r) / gauge.ratio < 4096 for r in fake.requests)
    assert "summary 1" in fake.requests[1] and text == f"summary {len(fake.requests)}"


# --- the GUI ----------------------------------------------------------------


def test_gui_shows_usage_and_compacts(start):  # noqa: F811
    page = start("one", "two", "THE SUMMARY", "ok", handler=Counting, flags={"context": 8192})
    assert page.get("/api/library")["context"] is None
    events = page.chat(text="tell me " * 300)
    assert kinds(events) == ["user", "text", "usage"] and "7 out" in events[-1]["text"]
    before = page.get("/api/library")["context"]
    assert before["limit"] == 8192 and before["used"] > 400 and not before["full"]
    page.chat(text="second")
    assert kinds(page.chat(compact=True)) == ["summary"]
    assert page.get("/api/library")["context"]["used"] < before["used"]
    page.chat(text="third")
    assert "THE SUMMARY" in page.llm.seen[-1]["messages"][0]["content"]
    assert "tell me" in page.get("/api/state")["log"][0]["text"]


def test_gui_failed_compact_changes_nothing(start):  # noqa: F811
    page = start("one", "", handler=Counting, flags={"context": 8192})
    assert page.post("/api/chat", {"compact": True})[0] == 400
    page.chat(text="tell me " * 300)
    before = list(page.server.session.messages)
    assert kinds(page.chat(compact=True)) == ["error"]
    assert page.server.session.messages == before


def test_gui_says_when_it_is_nearly_full(start):  # noqa: F811
    page = start("one", handler=Counting, flags={"context": 1024})
    page.chat(text="word " * 1000)
    assert page.get("/api/library")["context"]["full"]
