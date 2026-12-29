"""Meeting notes: from recordings and transcripts, on the command line and in the GUI."""

import io
import json
import math
import struct
import wave

import pytest
from test_gui import Listener, recording, start, wait_idle  # noqa: F401
from test_llmc import isolated, pki, run, serve  # noqa: F401
from test_tools import llm, work  # noqa: F401

from llmc import documents, notes, store
from llmc.client import Client
from llmc.errors import LlmcError

NOTES = "# Release\n\n## Summary\nWe ship.\n\n## Action items\n| Task | Who | By when |\n|---|---|---|\n| Test | Ann | Friday |"
VTT = """WEBVTT

NOTE made by a test

1
00:00:01.000 --> 00:00:03.000 align:start
<v Ann Lee>We ship on Monday &amp; test before.</v>

2
00:00:03.500 --> 00:00:05.000
<v Ann Lee>Is that <i>fine</i>?</v>

3
00:01:03.500 --> 00:01:05.000
<v Bob>Yes.</v>
"""


def sound(seconds, rate=8000, quiet=None):
    """A tone, silent for 0.4 seconds around the time quiet."""
    out = io.BytesIO()
    with wave.open(out, "wb") as f:
        f.setparams((1, 2, rate, 0, "NONE", ""))
        f.writeframes(b"".join(
            struct.pack("<h", 0 if quiet and abs(i / rate - quiet) < 0.2 else int(9000 * math.sin(i / 3)))
            for i in range(int(seconds * rate))
        ))  # fmt: skip
    return out.getvalue()


def frames(data):
    with wave.open(io.BytesIO(data)) as f:
        return f.readframes(f.getnframes())


def test_long_recordings_are_cut_where_it_is_quiet():
    data = sound(10, quiet=4.5)
    first, second = notes.split(data, 6 * 16000)
    assert 4.3 < len(frames(first)) / 16000 < 4.7
    assert frames(first) + frames(second) == frames(data)
    assert notes.split(data) == [data]
    for other in (b"ID3" + bytes(200), b"RIFF" + bytes(200)):  # MP3, and a WAV Python cannot read
        assert notes.split(other, 100) == [other]


def test_subtitles():
    assert notes.subtitles(VTT) == "Ann Lee: We ship on Monday & test before. Is that fine?\nBob: Yes."
    assert notes.subtitles("1\n00:00:01,000 --> 00:00:02,000\nHello\nthere\n\n2\n00:00:03,000 --> 00:00:04,000\n12\n") == "Hello there 12"
    assert notes.subtitles("no cues here") == "no cues here"


def test_pieces_lose_nothing():
    text = "One sentence. " * 300 + "x" * 900
    parts = notes._pieces(text, 500)
    assert "".join(parts) == text and max(map(len, parts)) <= 500 and parts[0].endswith(".")


class Model:
    """Stands in for the client. Answers "point" to parts, and NOTES at the end."""

    def __init__(self, limit, point="point"):
        self.limit, self.point, self.asked = limit, point, []

    def context_size(self, model):
        return self.limit

    known_size = context_size

    def chat(self, model, messages, **options):
        text = messages[0]["content"]
        self.asked.append(text)
        yield "thinking", "hm"
        yield "text", self.point if text.startswith(notes.COLLECT) else f"```markdown\n{NOTES}\n```"
        yield "usage", {"prompt": 1, "completion": 1}


def test_a_long_meeting_is_read_in_parts():
    text = " ".join(f"Fact{i} was said." for i in range(3000))
    model = Model(8000)
    events = list(notes.write(model, "m", text, "Weekly with Ann"))
    assert events[-1] == ("notes", NOTES)
    *parts, last = model.asked
    assert len(parts) == 5 and all("Weekly with Ann" in p for p in model.asked)
    assert all(sum(f"Fact{i} was said." in p for p in parts) == 1 for i in range(3000))
    assert "Part 5 of 5:\npoint" in last and "Fact1 " not in last
    assert all(len(p.encode()) < 8000 * 3 * 0.75 for p in model.asked)
    # The same size in bytes for a language with three bytes per character
    model = Model(8000)
    list(notes.write(model, "m", "会議です。" * 4000))
    assert len(model.asked) == 6


def test_a_model_that_never_gets_shorter():
    with pytest.raises(LlmcError, match="too long"):
        list(notes.write(Model(1000, point="word " * 2000), "m", "word. " * 2000))
    with pytest.raises(LlmcError, match="no speech"):
        list(notes.write(Model(1000), "m", " \n"))


def test_what_is_remembered():
    model = Model(3000)
    [question, answer] = notes.memory(model, "m", "Write notes.", "short", "N")
    assert question["content"].endswith("Transcript:\nshort") and answer["content"] == "N"
    assert "too long to repeat" in notes.memory(model, "m", "Write notes.", "x" * 4000, "N")[0]["content"]


def test_command_with_a_transcript(llm, work):  # noqa: F811
    (work / "meeting.vtt").write_text(VTT, encoding="utf-8")
    (work / "agenda.txt").write_text("Agenda: release", encoding="utf-8")
    (code, out, err), _ = llm(NOTES, args=("notes", "meeting.vtt", "agenda.txt", "-o", "n.docx", "--about", "Weekly"))
    assert (code, out.strip()) == (0, "n.docx"), err
    asked = llm.srv.seen[-1]["messages"][0]["content"]
    assert "Bob: Yes." in asked and "[agenda.txt]\nAgenda: release" in asked and "Weekly" in asked and "-->" not in asked
    assert "Friday" in documents.read((work / "n.docx").read_bytes(), "n.docx")
    (chat,) = store.recent()
    assert chat.title == "Notes: meeting.vtt, agenda.txt"
    assert "Bob: Yes." in store.load(chat.id).messages[0]["content"]
    asked = len(llm.srv.seen)
    for wrong in (["-o", "n.docx"], ["-o", "n.pdf"], ["--transcript", "t.docx"], ["-o", "a.md", "--transcript", "a.md"]):
        assert llm(args=("notes", "meeting.vtt", *wrong))[0][0] == 2
    assert llm(args=("notes", "none.vtt"))[0][0] == 1 and len(llm.srv.seen) == asked
    assert llm(NOTES, args=("notes", "meeting.vtt", "-o", "n.xlsx", "--no-history"))[0][0] == 0
    assert "Ann" in documents.read((work / "n.xlsx").read_bytes(), "n.xlsx") and len(store.recent()) == 1


def test_command_with_recordings(serve, run, work):  # noqa: F811
    srv = serve(tls=False)
    srv.item = {"text": "We ship on Monday."}
    (work / "a.mp3").write_bytes(b"sound")
    (work / "b.wav").write_bytes(sound(0.1))
    base = ["notes", "a.mp3", "b.wav", "--base-url", srv.url, "-m", "m"]
    code, _, err = run(*base)
    assert code == 2 and "--audio-model" in err and not srv.seen
    code, out, err = run(*base, "--audio-model", "w", "--transcript", "t.txt", "--language", "en")
    assert code == 0 and out == "t.txt\nhéllo world\n", err
    assert (work / "t.txt").read_text("utf-8") == "[a.mp3]\nWe ship on Monday.\n\n[b.wav]\nWe ship on Monday.\n"
    assert srv.seen[0][2]["language"].get_payload(decode=True) == b"en"


def test_the_transcript_survives_a_problem_with_the_model(serve, run, work, monkeypatch):  # noqa: F811
    srv = serve(tls=False)
    srv.item = {"text": "We ship on Monday."}
    (work / "a.mp3").write_bytes(b"sound")

    def broken(*args, **kwargs):
        raise LlmcError("the server is gone")
        yield

    monkeypatch.setattr(Client, "chat", broken)
    code, _, err = run("notes", "a.mp3", "--base-url", srv.url, "-m", "m", "--audio-model", "w")
    (chat,) = store.recent()
    assert code == 1 and f"llmc history show {chat.id}" in err
    assert "We ship on Monday." in run("history", "show", chat.id)[1]


def test_silence(serve, run, work):  # noqa: F811
    srv = serve(tls=False)
    srv.item = {"text": " "}
    (work / "a.mp3").write_bytes(b"sound")
    code, _, err = run("notes", "a.mp3", "--base-url", srv.url, "-m", "m", "--audio-model", "w")
    assert code == 1 and "no speech" in err and len(srv.seen) == 1


def test_gui(start):  # noqa: F811
    page = start(NOTES, "Ann.", handler=Listener, flags={"audio_model": "w"})
    events = page.chat(text="Weekly", notes=True, audio=[recording()], files=[{"name": "x.vtt", "text": VTT}])
    assert [e["type"] for e in events] == ["user", "transcript", "text"] and events[-1]["text"] == NOTES
    asked = page.llm.seen[-1]["messages"][-1]["content"]
    assert "Weekly" in asked and "Bob: Yes." in asked and "[meeting.mp3 (transcript)]\nWe ship on Monday." in asked
    wait_idle(page)
    page.chat(text="Who tests?")
    sent = [m for m in page.llm.seen[-1]["messages"] if m["role"] != "system"]
    assert [m["role"] for m in sent] == ["user", "assistant", "user"] and sent[1]["content"] == NOTES
    wait_idle(page)
    assert page.post("/api/chat", {"text": "x", "notes": True})[0] == 400
    wait_idle(page)
    assert page.post("/api/chat", {"text": "x", "notes": True, "picture": True})[0] == 400


def test_gui_silence(start):  # noqa: F811
    class Silent(Listener):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.reply(200, "application/json", json.dumps({"text": ""}).encode())

    page = start(handler=Silent, flags={"audio_model": "w"})
    events = page.chat(text="", notes=True, audio=[recording()])
    assert [e["type"] for e in events] == ["user", "transcript", "error"] and "no speech" in events[-1]["text"]
    wait_idle(page)
    assert page.server.session.messages == [] and isinstance(page.server.session.client, Client)
