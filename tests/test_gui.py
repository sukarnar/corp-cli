"""The GUI server, driven over HTTP the way the page does it."""

import base64
import email
import http.client
import json
import re
import sys
import threading
import time

import pytest
from test_llmc import PNG, Server as LlmServer
from test_llmc import isolated, pki, serve  # noqa: F401 (fixtures)
from test_tools import Scripted, add_skill, work  # noqa: F401

from llmc import agents, cli, config, gui, manual, skills, store


class Slow(Scripted):
    """Sends a first piece of text, then nothing until the client goes away."""

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.wfile.write(b'data: {"choices":[{"delta":{"content":"start"}}]}\n\n')
        self.wfile.flush()
        self.connection.settimeout(10)
        if self.rfile.read(1) == b"":
            self.server.hung_up.set()


class Page:
    def __init__(self, server):
        self.server, self.port = server, server.server_port

    def raw(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        headers = {"X-Llmc-Token": self.server.token} if headers is None else headers
        conn.request(method, path, None if body is None else json.dumps(body), headers)
        return conn.getresponse()

    def get(self, path):
        return json.loads(self.raw("GET", path).read())

    def post(self, path, body):
        r = self.raw("POST", path, body)
        return r.status, json.loads(r.read())

    def chat(self, on_event=lambda e: None, **body):
        events = []
        for line in self.raw("POST", "/api/chat", body):
            event = json.loads(line)
            if event["type"] not in ("ping", "waiting"):
                events.append(event)
                on_event(event)
        return events

    def answering(self, answer):
        def on_event(e):
            if e["type"] == "approval":
                assert self.post("/api/answer", {"id": e["id"], "answer": answer})[0] == 200

        return on_event


@pytest.fixture
def start(work):  # noqa: F811
    running = []

    def go(*script, handler=Scripted, flags=None, allow=()):
        llm = LlmServer(("127.0.0.1", 0), handler)
        llm.seen, llm.mode, llm.script, llm.hung_up = [], "", list(script), threading.Event()
        flags = {"base_url": f"http://127.0.0.1:{llm.server_port}/v1", "model": "m"} | (flags or {})
        server = gui.Server(gui.Session(
                config.load(flags), skills.discover()[0], allow, {}, agents.discover()[0],
                warnings=agents.discover()[1],
            ))
        for s in (llm, server):
            threading.Thread(target=s.serve_forever, args=(0.02,), daemon=True).start()
            running.append(s)
        page = Page(server)
        page.llm = llm
        return page

    yield go
    for s in running:
        s.shutdown()
        s.server_close()


def kinds(events):
    return [e["type"] for e in events]


def wait_idle(page):
    end = time.monotonic() + 8
    while page.server.session.busy.locked():
        assert time.monotonic() < end, "the turn did not end"
        time.sleep(0.02)


def test_page_is_served_with_strict_policy(start):
    page = start()
    for path in ("/", "/app.js", "/style.css"):
        r = page.raw("GET", path, headers={})
        assert r.status == 200 and "default-src 'none'" in r.getheader("Content-Security-Policy")
        assert page.server.token.encode() not in r.read()


@pytest.mark.parametrize("path", ["/api/state", "/api/models", "/api/check", "/other", "/../gui.py"])
def test_get_needs_token(start, path):
    page = start()
    assert page.raw("GET", path, headers={}).status == 401
    assert page.raw("GET", path, headers={"X-Llmc-Token": "é"}).status == 401


@pytest.mark.parametrize("path", ["chat", "answer", "settings", "stop", "clear"])
def test_post_needs_token(start, path):
    page = start("x")
    assert page.raw("POST", f"/api/{path}", {"text": "x"}, headers={}).status == 401
    assert page.llm.seen == []


def test_models_come_from_the_configuration(start):
    page = start(flags={"models": ["m", "n"]})
    assert page.get("/api/models") == {"models": ["m", "n"], "model": "m", "image_model": None, "audio_model": None}


def test_foreign_host_is_refused(start):
    page = start()
    for path in ("/", "/api/state"):
        headers = {"X-Llmc-Token": page.server.token, "Host": "evil.test"}
        assert page.raw("GET", path, headers=headers).status == 403


def test_only_listens_on_loopback(start):
    assert start().server.server_address[0] == "127.0.0.1"


def test_chat_history_and_reload(start):
    page = start("one", "two")
    assert kinds(page.chat(text="a", files=[{"name": "f.txt", "text": "body"}])) == ["user", "text"]
    page.chat(text="b")
    sent = [m["content"] for m in page.llm.seen[1]["messages"]]
    assert sent == ["a\n\nFile f.txt:\n\nbody", "one", "b"]
    log = page.get("/api/state")["log"]
    assert [e["text"] for e in log] == ["a", "one", "b", "two"]
    assert page.post("/api/clear", {})[0] == 200
    assert page.get("/api/state")["log"] == [] and page.server.session.messages == []


@pytest.mark.parametrize("answer,written", [("yes", True), ("no", False)])
def test_approval(start, work, answer, written):  # noqa: F811
    page = start([("write_file", {"path": "n.txt", "content": "x"})], "done")
    page.post("/api/settings", {"use_tools": True})
    events = page.chat(page.answering(answer), text="go")
    assert kinds(events) == ["user", "tool", "approval", "tool_done", "text"]
    assert (work / "n.txt").exists() is written
    assert page.get("/api/state")["log"][2]["answer"] == answer


def test_always_lasts_for_the_session(start, work):  # noqa: F811
    write = [("write_file", {"path": "n.txt", "content": "x"})]
    page = start(write, "ok", write, "ok", flags={"use_tools": True})
    assert "approval" in kinds(page.chat(page.answering("always"), text="go"))
    assert "approval" not in kinds(page.chat(text="again"))


def test_wrong_or_old_answers_are_refused(start, work):  # noqa: F811
    page = start([("write_file", {"path": "n.txt", "content": "x"})], "ok", flags={"use_tools": True})
    codes = []

    def on_event(e):
        if e["type"] == "approval":
            codes.append(page.post("/api/answer", {"id": "bad", "answer": "yes"})[0])
            codes.append(page.post("/api/answer", {"id": e["id"], "answer": "maybe"})[0])
            page.post("/api/answer", {"id": e["id"], "answer": "no"})

    page.chat(on_event, text="go")
    assert codes == [400, 400] and not (work / "n.txt").exists()


def test_closing_the_page_denies_a_pending_action(start, work):  # noqa: F811
    page = start([("write_file", {"path": "n.txt", "content": "x"})], "ok", flags={"use_tools": True})
    r = page.raw("POST", "/api/chat", {"text": "go"})
    while json.loads(r.readline())["type"] != "approval":
        pass
    r.close()
    wait_idle(page)
    assert not (work / "n.txt").exists() and page.server.session.messages == []


def test_stop_during_approval(start, work):  # noqa: F811
    page = start([("write_file", {"path": "n.txt", "content": "x"})], "ok", flags={"use_tools": True})
    events = page.chat(lambda e: e["type"] == "approval" and page.post("/api/stop", {}), text="go")
    assert events[-1]["type"] == "note" and "Stopped" in events[-1]["text"]
    assert not (work / "n.txt").exists()


def test_stop_a_silent_model_then_continue(start):
    page = start(handler=Slow)
    began = time.monotonic()
    events = page.chat(lambda e: e["type"] == "text" and page.post("/api/stop", {}), text="go")
    assert time.monotonic() - began < 5 and "Stopped" in events[-1]["text"]
    assert page.llm.hung_up.wait(2)  # so the server stops generating
    assert page.server.session.messages == [] and not page.server.session.busy.locked()


def test_closing_the_page_stops_a_silent_model(start):
    page = start(handler=Slow)
    r = page.raw("POST", "/api/chat", {"text": "go"})
    while json.loads(r.readline())["type"] != "text":
        pass
    r.close()
    assert page.llm.hung_up.wait(6)
    wait_idle(page)


def test_stop_kills_running_command(start, work):  # noqa: F811
    (work / "slow.py").write_text("import time,pathlib\ntime.sleep(4)\npathlib.Path('late').touch()")
    call = "& " if sys.platform == "win32" else ""
    command = {"command": f"{call}'{sys.executable}' slow.py"}
    page = start([("run_command", command)], "ok", flags={"use_tools": True}, allow=("run_command",))

    def on_event(e):
        if e["type"] == "tool":
            time.sleep(1.5)
            page.post("/api/stop", {})

    began = time.monotonic()
    assert "Stopped" in page.chat(on_event, text="go")[-1]["text"]
    assert time.monotonic() - began < 4
    time.sleep(3)
    assert not (work / "late").exists()


def test_second_message_while_busy(start):
    page = start(handler=Slow)
    codes = []

    def on_event(e):
        if e["type"] == "text":
            codes.append(page.post("/api/chat", {"text": "x"})[0])
            codes.append(page.post("/api/clear", {})[0])
            page.post("/api/stop", {})

    page.chat(on_event, text="go")
    assert codes == [409, 400]


def test_bad_requests(start):
    page = start()
    assert page.post("/api/chat", {})[0] == 400
    assert page.post("/api/chat", {"text": "x", "skill": "nope"})[0] == 400
    assert page.post("/api/chat", {"files": ["x"]})[0] == 400
    assert not page.server.session.busy.locked()


def test_skill(start, tmp_path):
    add_skill(tmp_path / ".llmc")
    page = start("ahoy")
    page.chat(text="Bob", skill="greet")
    assert "Say ahoy." in page.llm.seen[0]["messages"][-1]["content"]


def test_errors_and_check(start, serve):  # noqa: F811
    page = start(flags={"base_url": serve().url})  # a CA this computer does not trust
    events = page.chat(text="x")
    assert events[-1]["type"] == "error" and "certificate" in events[-1]["text"]
    assert "ca_bundle" in page.get("/api/check")["error"]["hint"]
    assert page.raw("GET", "/api/models").status == 502


def test_attached_files_are_called_copies(start):
    page = start("a", "b", "c")
    file = [{"name": "f.txt", "text": "body"}]
    page.chat(text="fix", files=file)
    assert "copies" not in page.llm.seen[-1]["messages"][-1]["content"]  # no tools, no matter
    page.post("/api/settings", {"use_tools": True})
    events = page.chat(text="fix", files=file)
    assert "copies" in page.llm.seen[-1]["messages"][-1]["content"]
    assert events[0]["text"] == "fix"  # the page shows only what the user wrote
    page.chat(text="hi")
    assert "copies" not in page.llm.seen[-1]["messages"][-1]["content"]


def test_skipped_agents_are_reported(start, tmp_path):
    folder = tmp_path / ".llmc" / "agents"
    folder.mkdir(parents=True)
    (folder / "bad.md").write_text("---\ndescription: x\nfoldr: y\n---\nbody\n")
    state = start().get("/api/state")
    assert state["agents"] == [] and "unknown setting foldr" in state["warnings"][0]


# --- pictures ---------------------------------------------------------------


class Painter(Slow):
    """Makes pictures; goes silent when asked for "slow"."""

    def do_POST(self):
        length = int(self.headers["Content-Length"])
        body = json.loads(self.rfile.peek(length)[:length])
        self.server.seen.append((self.path, body))
        if body["prompt"] == "slow":
            return super().do_POST()
        self.rfile.read(length)
        if body["prompt"] == "bad":
            return self.reply(400, "application/json", b'{"error":"not allowed"}')
        data = {"data": [{"b64_json": base64.b64encode(PNG).decode()}]}
        self.reply(200, "application/json", json.dumps(data).encode())


def test_picture_is_shown_saved_and_not_sent_to_the_chat_model(start):
    page = start(handler=Painter, flags={"image_model": "flux"})
    assert page.get("/api/models")["image_model"] == "flux"
    events = page.chat(text="a bike", picture=True)
    assert kinds(events) == ["user", "image"] and events[0]["picture"] == "flux"
    assert events[1]["kind"] == "png" and base64.b64decode(events[1]["data"]) == PNG
    path, body = page.llm.seen[-1]
    assert path == "/v1/images/generations" and (body["model"], body["prompt"]) == ("flux", "a bike")
    wait_idle(page)
    assert page.server.session.messages == []

    chat = page.get("/api/library")["current"]
    page.post("/api/clear", {})
    assert page.post("/api/open", {"id": chat})[0] == 200
    assert page.get("/api/state")["log"] == events
    assert cli.main(["history", "show", chat]) == 0


def test_picture_model_must_be_chosen(start):
    page = start(handler=Painter)
    events = page.chat(text="x", picture=True)
    assert kinds(events) == ["user", "error"] and "picture model" in events[1]["text"]
    assert page.llm.seen == []
    wait_idle(page)
    page.post("/api/settings", {"image_model": "flux"})
    assert kinds(page.chat(text="x", picture=True)) == ["user", "image"]


def test_picture_errors(start):
    page = start(handler=Painter, flags={"image_model": "flux"})
    events = page.chat(text="bad", picture=True)
    assert kinds(events) == ["user", "error"] and "not allowed" in events[1]["text"]
    wait_idle(page)
    for extra in ({"files": [{"name": "a", "text": "b"}]}, {"skill": "greet"}):
        assert page.post("/api/chat", {"text": "x", "picture": True} | extra)[0] == 400


def test_stop_a_picture(start):
    page = start(handler=Painter, flags={"image_model": "flux"})
    threading.Timer(0.5, page.post, ("/api/stop", {})).start()
    events = page.chat(text="slow", picture=True)
    assert events[-1] == {"type": "note", "text": "Stopped."}
    assert page.llm.hung_up.wait(5)


# --- replies in parts -------------------------------------------------------


@pytest.mark.parametrize(
    "deltas,answer",
    [
        ([{"content": [{"type": "text", "text": "Hel"}]}, {"content": [{"type": "text", "text": "lo"}]}], "Hello"),
        ([{"content": [{"type": "text", "text": "a"}, "b", {"type": "text", "text": {"value": "c"}}]}], "abc"),
        ([{"content": {"type": "text", "text": "one"}}], "one"),
        ([{"reasoning_content": [{"text": "hmm"}]}, {"content": []}, {"content": "plain"}], "plain"),
        ([{"content": [{"type": "refusal", "refusal": "no"}, {"type": "text", "text": None}]}, {"content": "x"}], "x"),
    ],
)
def test_reply_in_parts(start, deltas, answer):
    class Parts(Scripted):
        def do_POST(self):
            self.server.seen.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            lines = [json.dumps({"choices": [{"delta": d}]}) for d in deltas] + ["[DONE]"]
            self.reply(200, "text/event-stream", "".join(f"data: {x}\n\n" for x in lines).encode())

    page = start(handler=Parts)
    events = page.chat(text="hi")
    assert "".join(e["text"] for e in events if e["type"] == "text") == answer
    wait_idle(page)
    assert page.server.session.messages[-1] == {"role": "assistant", "content": answer}


# --- recordings -------------------------------------------------------------


class Listener(Scripted):
    def do_POST(self):
        if not self.path.endswith("/audio/transcriptions"):
            return super().do_POST()
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.seen.append(raw)
        if b"slow" in raw:
            self.server.hung_up.wait(3)
        self.reply(200, "application/json", b'{"text":"We ship on Monday."}')


def recording(data=b"sound", name="meeting.mp3"):
    return {"name": name, "data": base64.b64encode(data).decode()}


def test_recording_alone_can_be_discussed_next(start):
    page = start("Monday.", handler=Listener, flags={"audio_model": "whisper"})
    events = page.chat(text="", audio=[recording()])
    assert kinds(events) == ["user", "transcript"] and events[0]["files"] == ["meeting.mp3"]
    assert events[1]["text"] == "We ship on Monday."
    assert b"whisper" in page.llm.seen[0] and b"sound" in page.llm.seen[0]
    wait_idle(page)
    assert kinds(page.chat(text="When?")) == ["user", "text"]
    sent = [m for m in page.llm.seen[-1]["messages"] if m["role"] != "system"]
    assert [m["role"] for m in sent] == ["user", "assistant", "user"]
    assert sent[1]["content"] == "We ship on Monday."
    wait_idle(page)
    chat = page.get("/api/library")["current"]
    assert cli.main(["history", "show", chat]) == 0
    assert [i.id for i, _ in store.search("ship on")] == [chat]


def test_recording_with_a_question(start):
    page = start("Monday.", handler=Listener, flags={"audio_model": "whisper", "use_tools": True})
    events = page.chat(text="When?", audio=[recording(), recording(name="b.wav")])
    assert kinds(events) == ["user", "transcript", "transcript", "text"]
    question = page.llm.seen[-1]["messages"][-1]["content"]
    assert question.startswith("When?") and question.count("We ship on Monday.") == 2
    assert "b.wav (transcript)" in question and "copies" not in question


def test_recording_errors(start):
    page = start(handler=Listener)
    events = page.chat(text="", audio=[recording()])
    assert kinds(events) == ["user", "error"] and "speech model" in events[1]["text"]
    wait_idle(page)
    for bad in ([{"name": "a"}], ["x"], 3, [recording(b"")], [{"name": "a", "data": "%"}]):
        assert page.post("/api/chat", {"text": "x", "audio": bad})[0] == 400
    assert page.post("/api/chat", {"text": "x", "picture": True, "audio": [recording()]})[0] == 400
    assert page.llm.seen == []


def test_stop_a_transcription(start):
    page = start(handler=Listener, flags={"audio_model": "whisper"})
    threading.Timer(0.5, page.post, ("/api/stop", {})).start()
    events = page.chat(text="", audio=[recording(b"slow")])
    assert kinds(events) == ["user", "note"]
    page.llm.hung_up.set()
    wait_idle(page)
    assert page.server.session.messages == []


def test_dictation_returns_text_and_keeps_nothing(start):
    page = start(handler=Listener)
    status, reply = page.post("/api/dictate", recording(name="speech.wav"))
    assert status == 502 and "speech model" in reply["error"]
    page.post("/api/settings", {"audio_model": "whisper"})
    assert page.post("/api/dictate", recording(name="speech.wav")) == (200, {"text": "We ship on Monday."})
    assert b"whisper" in page.llm.seen[-1] and b"speech.wav" in page.llm.seen[-1]
    assert page.get("/api/state")["log"] == [] and page.get("/api/library")["chats"] == []
    for bad in ({}, {"name": "a"}, recording(b"")):
        assert page.post("/api/dictate", bad)[0] == 400
    assert page.raw("POST", "/api/dictate", recording(), headers={}).status == 401


def test_speech_on_another_server(start, serve):  # noqa: F811
    speech = serve(tls=False)
    speech.item = {"text": "from the other server"}
    page = start("ok", handler=Scripted, flags={"audio_model": "w", "audio_base_url": speech.url})
    assert page.post("/api/dictate", recording()) == (200, {"text": "from the other server"})
    assert page.llm.seen == []
    events = page.chat(text="Sum up", audio=[recording()])
    assert kinds(events) == ["user", "transcript", "text"]
    assert len(speech.seen) == 2 and len(page.llm.seen) == 1


def test_documentation(start, monkeypatch, tmp_path):
    page = start()
    status, found = page.post("/api/manual", {})
    names = [s["slug"] for s in found["sections"]]
    assert status == 200 and {"install", "graphical-interface", "security-behaviour"} <= set(names)
    assert len(names) == len(set(names))  # otherwise a link would lead to the wrong part
    # Every link leads somewhere.
    text = re.sub(r"(?ms)^ *```.*?^ *```|`[^`\n]+`(?!\])", "", manual.readme())
    links = set(re.findall(r"\]\((?!https?:)([^)\s]+)\)", text))
    assert len(links) > 50
    for link in links:
        if link.startswith("#"):
            assert link[1:] in names, link
        else:
            status, other = page.post("/api/manual", {"page": link})
            assert status == 200 and other["page"] == link and other["sections"], link
    # Links are relative to their page.
    status, other = page.post("/api/manual", {"page": "pdr.md", "from": "examples/agents"})
    assert status == 200 and other["page"] == "examples/agents/pdr.md"
    for bad in ("../pyproject.toml", "examples/../pyproject.toml", "examples/../../secret", "C:/Windows/win.ini", "/etc/passwd", "examples/none.md"):
        for origin in ("", "examples/agents"):
            assert page.post("/api/manual", {"page": bad, "from": origin})[0] == 502, bad
    assert page.raw("POST", "/api/manual", {}, headers={}).status == 401
    # An installed llmc has no README file, only the package metadata.
    monkeypatch.setattr(manual, "__file__", str(tmp_path / "site" / "llmc" / "manual.py"))
    monkeypatch.setattr(manual.metadata, "metadata", lambda name: email.message_from_string("Name: llmc\n\n# Title\n\n\u2192 text"))
    assert page.post("/api/manual", {})[1]["sections"] == [{"level": 1, "title": "Title", "slug": "title", "text": "\u2192 text"}]


def test_manual_ignores_headings_in_code():
    found = manual.sections("# A\n```\n# no\n```\n## B `c`\n")
    assert [(s["title"], s["slug"]) for s in found] == [("A", "a"), ("B c", "b-c")]


def test_page_declares_every_name_once():
    """A second "let x" at the top of app.js stops the whole page."""
    names = re.findall(r"^(?:let|const|function|async function) (\w+)", (gui.WEB / "app.js").read_text("utf-8"), re.M)
    assert len(names) > 100 and sorted(names) == sorted(set(names))


def test_theme(start):
    page = start()
    html = lambda: page.raw("GET", "/", headers={}).read().decode()  # noqa: E731
    assert '<html lang="en">' in html()
    store.save_closed_regions(["chats"])
    assert page.post("/api/theme", {"theme": "sepia"})[0] == 200
    assert '<html data-theme="sepia" lang="en">' in html() and store.closed_regions() == ["chats"]
    store.remember_folder("a")
    assert store.theme() == "sepia"
    for bad in ('"><script>', ["dark"], None, ""):
        assert page.post("/api/theme", {"theme": bad})[0] == 200
        assert '<html lang="en">' in html()
    options = re.findall(r'value="(\w*)"', html().split('<select id="theme">')[1].split("</select>")[0])
    assert options == ["", *store.THEMES]


def test_every_theme_is_complete_and_readable():
    css = (gui.WEB / "style.css").read_text("utf-8").split("* { box-sizing")[0]
    blocks = re.findall(r":root([^ {]*) \{(.*?)\}", css, re.S)
    found = {re.sub(r"\[data-theme=(\w+)\]", r"\1", name): dict(re.findall(r"--([\w-]+): #(\w{6});", body)) for name, body in blocks}
    assert found.pop(":not([data-theme])") == found["dark"]
    found["light"] = found.pop("")
    assert set(found) == set(store.THEMES)

    def light(color):
        parts = [int(color[i : i + 2], 16) / 255 for i in (0, 2, 4)]
        r, g, b = (c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in parts)
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    pairs = [(a, b) for a in ("text", "soft", "accent", "bad") for b in ("bg", "side", "field")]
    pairs += [("text", "bubble"), ("text", "code"), ("text", "warn-bg"), ("soft", "bubble"), ("soft", "warn-bg")]
    pairs += [("warn", "bg"), ("warn", "warn-bg"), ("good", "bg"), ("good", "side"), ("on-accent", "accent")]
    for name, colors in found.items():
        assert set(colors) == set(found["dark"]), name
        for a, b in pairs:
            low, high = sorted((light(colors[a]), light(colors[b])))
            assert (high + 0.05) / (low + 0.05) >= 4.5, (name, a, b)
