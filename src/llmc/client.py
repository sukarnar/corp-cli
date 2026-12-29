"""Minimal client for OpenAI-compatible servers, on the standard library only.

http.client is used on purpose: it follows no redirects and reads no proxy
variables, so prompts go to the configured host and nowhere else.
"""

from __future__ import annotations

import base64
import copy
import http.client
import json
import queue
import re
import secrets
import socket
import ssl
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from typing import Any
from urllib.parse import quote, urljoin, urlsplit

from . import __version__, tls, usage
from .config import Config
from .errors import AuthError, ConfigError, ConnectError, LlmcError


class Client:
    def __init__(self, cfg: Config, ask: bool = True, context: ssl.SSLContext | None = None):
        """ask: whether the password of a key may be asked for. context: certificates that are loaded already."""
        cfg.check_endpoint()
        self.cfg = cfg
        self.url = urlsplit(cfg.base_url)
        self.ask = ask
        self.context = (context or tls.build_context(cfg, ask)) if cfg.is_tls else None
        self.tls_info: dict | None = None
        self._sock: socket.socket | None = None
        self._aborted = False
        self._worker: Client | None = None
        self.for_speech = False
        # What is known about the server, shared by all copies of this client.
        self.sizes: dict[str, int | None] = {}  # tokens a model can take in
        # Whether it accepts being asked for token counts ("usage"), and for a format ("format").
        self.accepts: dict[str, bool] = {}

    def fresh(self) -> Client:
        """A copy for another request. Reuses the loaded certificates and key."""
        other = copy.copy(self)
        other.tls_info, other._sock, other._aborted, other._worker = None, None, False, None
        return other

    def for_audio(self) -> Client:
        """A client for the speech model, which can be on another server."""
        other, cfg = self.fresh(), self.cfg.for_audio()
        other.for_speech = True
        if cfg is not self.cfg:
            cfg.check_endpoint()
            other.cfg, other.url = cfg, urlsplit(cfg.base_url)
            other.context = (self.context or tls.build_context(cfg, self.ask)) if cfg.is_tls else None
        return other

    def abort(self) -> None:
        """Stop the current chat request, from any thread, and hang up on the server."""
        self._aborted = True
        if self._worker:
            self._worker.abort()
        if self._sock:
            try:
                # The plain socket method: SSLSocket's own is not safe during a read.
                socket.socket.shutdown(self._sock, socket.SHUT_RDWR)
            except OSError:
                pass

    def _connect(self) -> http.client.HTTPConnection:
        host, port, timeout = self.url.hostname, self.url.port, self.cfg.connect_timeout
        if self.context:
            conn = http.client.HTTPSConnection(host, port, timeout=timeout, context=self.context)
        else:
            conn = http.client.HTTPConnection(host, port, timeout=timeout)
        conn.connect()
        conn.sock.settimeout(self.cfg.read_timeout)
        self._sock = conn.sock
        if self._aborted:
            conn.close()
            raise ConnectionAbortedError("stopped")
        if self.context:
            self.tls_info = {"version": conn.sock.version(), "cert": conn.sock.getpeercert()}
        return conn

    def _errors(self, e: Exception) -> LlmcError:
        where = f"{self.url.hostname}:{self.url.port or (443 if self.context else 80)}"
        if isinstance(e, ssl.SSLError) and not isinstance(e, TimeoutError):
            return tls.explain(e, self.cfg)
        if isinstance(e, socket.gaierror):
            return ConnectError(f"cannot find host {self.url.hostname}", "Check base_url, DNS and VPN.")
        if isinstance(e, TimeoutError):
            return ConnectError(f"timed out waiting for {where}")
        if isinstance(e, ConnectionRefusedError):
            return ConnectError(f"nothing is listening on {where}", "Is the LLM server running?")
        hint = None
        if self.context and not self.cfg.client_cert:
            # With TLS 1.3 a missing client certificate can surface as a plain reset.
            hint = "The server may require a client certificate: set tls.client_cert (or --cert)."
        return ConnectError(f"connection to {where} failed: {e or type(e).__name__}", hint)

    def real_name(self, model: str) -> str:
        """The name the server expects for a model of the configuration."""
        return self.cfg.model_names.get(model, model)

    def _path(self, model: str | None) -> str:
        base = self.url.path.rstrip("/")
        if self.cfg.per_model:
            if not model or model in (".", ".."):
                raise ConfigError(f"{model!r} cannot be used as {{model}} in base_url")
            if model not in self.cfg.model_names:  # the real name was given: use its alias
                aliases = {real: alias for alias, real in self.cfg.model_names.items()}
                model = aliases.get(model, model)
            base = base.replace("{model}", quote(model, safe=""))
        return base

    def _request(
        self, method: str, path: str, body: dict | Form | None = None, model: str | None = None
    ):
        return self._send(method, self._path(model) + path, body)

    def _send(
        self, method: str, path: str, body: dict | Form | None = None, accept: str = "application/json"
    ):
        headers = {"Accept": accept, "User-Agent": f"llmc/{__version__}"}
        headers |= self.cfg.key_header()
        data = None
        if isinstance(body, Form):
            data = body.data
            headers["Content-Type"] = body.type
        elif body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        conn = self._connect()
        try:
            conn.request(method, path, data, headers)
            resp = conn.getresponse()
            if resp.status != 200:
                raise self._http_error(resp, path)
        except BaseException:
            conn.close()
            raise
        return conn, resp

    def _http_error(self, resp: http.client.HTTPResponse, path: str) -> LlmcError:
        error = self._explain(resp, path)
        error.status = resp.status
        return error

    def _explain(self, resp: http.client.HTTPResponse, path: str) -> LlmcError:
        raw = resp.read(65536).decode("utf-8", "replace")
        detail = raw.strip()
        try:
            err = json.loads(raw)
            err = err.get("error", err) if isinstance(err, dict) else err
            detail = str(err.get("message", err) if isinstance(err, dict) else err)
        except ValueError:
            pass
        message = f"server returned {resp.status} {resp.reason}: {detail[:400]}"
        if "ssl certificate" in raw.lower():  # nginx's wording when mTLS fails
            return AuthError(message, "Set tls.client_cert (or --cert) to a valid certificate.")
        if resp.status in (401, 403):
            if not self.cfg.api_key:
                return AuthError(message, f"Set the API key in {self.cfg.api_key_env}.")
            return AuthError(
                message,
                f"The key in {self.cfg.api_key_env} was sent in the {self.cfg.api_key_header} "
                "header. Check the key, or try another header with --api-key-header, such as "
                "api_key, api-key or x-api-key.",
            )
        if 300 <= resp.status < 400:
            return LlmcError(message, f"Redirects are not followed ({resp.getheader('Location')}).")
        if resp.status in (400, 422) and self.for_speech:
            hint = f"If the server wants another field than {self.cfg.audio_field!r}, set audio_field."
            return LlmcError(message, hint)
        if resp.status == 413:
            return LlmcError(message, "This is more than the server accepts. Split the file or make it smaller.")
        if resp.status == 400 and re.search(r"context.{0,20}(length|size|window)|too many tokens", detail, re.I):
            return LlmcError(message, "The chat is too long for this model. In a chat, /compact shortens it.")
        if resp.status == 400 and "tool" in detail.lower():
            return LlmcError(message, "This model or server may not support tools: use --no-tools.")
        if resp.status == 404 and self.for_speech:
            address = f"{self.url.scheme}://{self.url.netloc}{path}"
            return LlmcError(message, f"Check audio_base_url and the model name. The address was {address}")
        if resp.status == 404 and self.cfg.per_model:
            address = f"{self.url.scheme}://{self.url.netloc}{path}"
            return LlmcError(message, f"Check the model name. The address was {address}")
        if resp.status == 404:
            return LlmcError(message, "Check the model name, and that base_url ends in /v1.")
        return LlmcError(message)

    def models(self) -> list[str]:
        if not self.cfg.per_model:
            return self.models_at(None)
        names = self.cfg.models or [self.cfg.model]
        if not names[0]:
            raise ConfigError(
                "each model has its own address, so llmc cannot ask which models there are",
                'List them in the configuration file: models = ["NAME", "NAME"]',
            )
        return sorted({found for name in names for found in self.models_at(name)})

    def models_at(self, model: str | None) -> list[str]:
        """What the server offers, at the address of this model if each has its own."""
        try:
            conn, resp = self._request("GET", "/models", model=model)
            try:
                payload = json.loads(resp.read())
            finally:
                conn.close()
            found = payload.get("data") or []
            for m in found:
                sizes = (m.get(key) for key in ("max_model_len", "context_length", "context_window"))
                if size := next((n for n in sizes if type(n) is int and n >= 1024), None):
                    self.sizes[m["id"]] = size
            return sorted(m["id"] for m in found)
        except (OSError, http.client.HTTPException) as e:
            raise self._errors(e) from None
        except (ValueError, KeyError, TypeError, AttributeError):
            raise LlmcError("unexpected reply to /models", "Is base_url OpenAI-compatible?") from None

    def known_size(self, model: str) -> int | None:
        """How many tokens the model can take in, if llmc knows it already."""
        real = self.real_name(model)
        if isinstance(self.cfg.context, int):
            return self.cfg.context
        if self.cfg.context:
            aliases = [alias for alias, name in self.cfg.model_names.items() if name == real]
            for name in (model, real, *aliases):
                if name in self.cfg.context:
                    return self.cfg.context[name]
        return self.sizes.get(real)

    def context_size(self, model: str) -> int | None:
        """The same, but asks the server once. vLLM tells it, Ollama does not."""
        real = self.real_name(model)
        if not (size := self.known_size(model)) and real not in self.sizes:
            other = self.fresh()
            quick = {k: min(getattr(self.cfg, k), 5) for k in ("connect_timeout", "read_timeout")}
            other.cfg = replace(self.cfg, **quick)
            try:
                names = other.models_at(model)
                if len(names) == 1 and names[0] in self.sizes:  # it may call itself something else
                    self.sizes.setdefault(real, self.sizes[names[0]])
            except LlmcError:
                pass
            size = self.sizes.setdefault(real, None)
        return size

    def choices(self) -> list[str]:
        """The models in the configuration, or else all that the server has."""
        if self.cfg.per_model and self.cfg.model:
            return self.cfg.models or [self.cfg.model]
        return self.cfg.models or self.models()

    def pick_model(self) -> str:
        if self.cfg.model:
            return self.cfg.model
        models = self.models()
        if len(models) == 1:
            return models[0]
        raise LlmcError("no model selected", f"Use -m with one of: {', '.join(models) or '(none)'}")

    def chat(self, model: str, messages: list[dict], **options) -> Iterator[tuple[str, Any]]:
        """Yield (kind, value) pieces.

        "text" and "thinking" carry text, "truncated" nothing, and "tool_calls",
        sent once at the end, the complete list of calls. "idle" comes about once
        a second while the server is silent. "usage", the last one, has the numbers
        of tokens and the seconds, if the server counts tokens.
        """
        return self._pump(lambda worker: worker._chat(model, messages, **options))

    def images(self, model: str, prompt: str, **options) -> Iterator[tuple[str, Any]]:
        """Yield ("image", (type, bytes)) for each picture, and "idle" while waiting."""
        return self._pump(lambda worker: worker._images(model, prompt, **options))

    def transcribe(self, model: str, name: str, data: bytes, **options) -> Iterator[tuple[str, Any]]:
        """Yield ("text", what is said in the recording), and "idle" while waiting."""
        return self._pump(lambda worker: worker._transcribe(model, name, data, **options))

    def _pump(self, work: Callable[[Client], Iterator[tuple[str, Any]]]) -> Iterator[tuple[str, Any]]:
        """Pass on the pieces of a request, with "idle" about once a second of silence.

        The network is read in another thread: on Windows a blocked read cannot be
        interrupted, neither by Ctrl+C nor by shutting down the socket.
        """
        pieces: queue.SimpleQueue = queue.SimpleQueue()
        self._worker = worker = self.fresh()

        def read() -> None:
            try:
                for piece in work(worker):
                    pieces.put(piece)
                pieces.put(None)
            except BaseException as e:
                pieces.put(e)

        threading.Thread(target=read, daemon=True).start()
        quiet = 0
        try:
            while True:
                if self._aborted:
                    raise ConnectError("stopped")
                try:
                    piece = pieces.get(timeout=0.1)
                except queue.Empty:
                    quiet += 1
                    if quiet % 10 == 0:
                        yield "idle", None
                    continue
                if piece is None:
                    return
                if isinstance(piece, BaseException):
                    raise piece
                yield piece
        finally:
            worker.abort()

    def _chat(self, model: str, messages: list[dict], **options) -> Iterator[tuple[str, Any]]:
        body = {"model": self.real_name(model), "messages": messages, "stream": True}
        body |= {k: v for k, v in options.items() if v is not None}
        count: dict[str, Any] = {}
        began = time.monotonic()
        try:
            conn, resp = self._post_format(body, model)
            try:
                if "text/event-stream" in (resp.getheader("Content-Type") or ""):
                    yield from self._stream(resp, count)
                else:  # some gateways ignore "stream"
                    calls = ToolCalls()
                    reply = json.loads(resp.read())
                    yield from _pieces(reply, "message", calls)
                    yield from calls.done()
                    count |= usage.counts(reply.get("usage"))
            finally:
                conn.close()
            writing = time.monotonic() - count.pop("first", began)
            if count:
                yield "usage", count | {"seconds": writing}
        except (OSError, http.client.HTTPException) as e:
            raise self._errors(e) from None
        except (ValueError, KeyError, TypeError, AttributeError):
            raise LlmcError("the server sent a reply llmc could not understand") from None

    def _post_format(self, body: dict, model: str):
        """Ask the server to enforce the format of the answer, unless it refuses that."""
        plain = {k: v for k, v in body.items() if k != "response_format"}
        if not self.accepts.get("format", True):
            body = plain
        try:
            return self._post_chat(body, model)
        except LlmcError as e:
            if e.status not in (400, 422) or body == plain:
                raise
        answer = self._post_chat(plain, model)
        self.accepts["format"] = False
        return answer

    def _post_chat(self, body: dict, model: str):
        """Ask for token counts too, unless this server refuses that."""
        if self.accepts.get("usage", True):
            try:
                answer = self._request("POST", "/chat/completions", body | {"stream_options": {"include_usage": True}}, model)
                self.accepts["usage"] = True
                return answer
            except LlmcError as e:
                if e.status not in (400, 422) or "usage" in self.accepts:
                    raise
            answer = self._request("POST", "/chat/completions", body, model)
            self.accepts["usage"] = False  # only now it is clear what the server did not like
            return answer
        return self._request("POST", "/chat/completions", body, model)

    def _images(self, model: str, prompt: str, **options) -> Iterator[tuple[str, Any]]:
        body = {"model": self.real_name(model), "prompt": prompt}
        body |= {k: v for k, v in options.items() if v is not None}
        try:
            try:
                reply = self._post_image(body | {"response_format": "b64_json"}, model)
            except LlmcError as e:
                if "response_format" not in str(e):
                    raise
                reply = self._post_image(body, model)  # some models refuse this option
            if not reply["data"]:
                raise LlmcError("the server returned no image")
            for item in reply["data"]:
                encoded = item.get("b64_json")
                data = _decode(encoded) if encoded else self._download(item["url"])
                kind = _image_type(data)
                if not kind:
                    raise LlmcError("the server sent something that is not a PNG, JPEG, WebP or GIF picture")
                yield "image", (kind, data)
        except (OSError, http.client.HTTPException) as e:
            raise self._errors(e) from None
        except (ValueError, KeyError, TypeError, AttributeError):
            raise LlmcError("the server sent a reply llmc could not understand") from None

    def _transcribe(self, model: str, name: str, data: bytes, **options) -> Iterator[tuple[str, Any]]:
        fields = {"model": self.real_name(model)}
        form = Form(fields | {k: v for k, v in options.items() if v is not None}, name, data, self.cfg.audio_field)
        path = "" if self.cfg.audio_base_url else "/audio/transcriptions"
        try:
            conn, resp = self._request("POST", path, form, model)
            try:
                reply = resp.read().decode("utf-8")
                if "text/plain" not in (resp.getheader("Content-Type") or ""):
                    reply = json.loads(reply)
            finally:
                conn.close()
            if isinstance(reply, dict):
                named = [reply.get(key) for key in ("text", "transcription", "transcript")]
                found = next((value for value in named if isinstance(value, str)), None)
                if found is None:
                    raise LlmcError(f"the reply has no text, only: {', '.join(map(str, reply)) or '(nothing)'}")
                reply = found
            yield "text", reply.strip()
        except (OSError, http.client.HTTPException) as e:
            raise self._errors(e) from None
        except (ValueError, KeyError, TypeError, AttributeError):
            raise LlmcError("the server sent a reply llmc could not understand") from None

    def _post_image(self, body: dict, model: str) -> dict:
        conn, resp = self._request("POST", "/images/generations", body, model)
        try:
            return json.loads(resp.read())
        finally:
            conn.close()

    def _download(self, url: str) -> bytes:
        """Fetch a picture, over the configured connection only."""
        if url.startswith("data:"):
            return _decode(url)
        there = urlsplit(urljoin(self.cfg.base_url, url))
        usual = {"https": 443, "http": 80}
        ours = self.url.port or usual[self.url.scheme]
        if there.hostname != self.url.hostname or (there.port or ours) != ours:
            raise LlmcError(
                f"the picture is on another server, which llmc does not contact: {url}",
                "Open the address in your browser, if you trust it.",
            )
        path = quote(there.path or "/", safe="/%:@!$&'()*+,;=~") + (f"?{there.query}" if there.query else "")
        conn, resp = self._send("GET", path, accept="*/*")
        try:
            return resp.read()
        finally:
            conn.close()

    @staticmethod
    def _stream(resp: http.client.HTTPResponse, count: dict[str, Any]) -> Iterator[tuple[str, Any]]:
        finished = False
        calls = ToolCalls()
        for line in resp:
            if not line.startswith(b"data:"):
                continue
            data = line[5:].strip()
            if data == b"[DONE]":
                finished = True
                break
            event = json.loads(data)
            if event.get("error"):
                err = event["error"]
                raise LlmcError(f"server error: {err.get('message') if isinstance(err, dict) else err}")
            count.setdefault("first", time.monotonic())
            count |= usage.counts(event.get("usage"))
            finished = finished or any(c.get("finish_reason") for c in event.get("choices") or [])
            yield from _pieces(event, "delta", calls)
        if not finished:
            raise ConnectError("the server closed the connection before the reply was complete")
        yield from calls.done()


def _decode(text: str) -> bytes:
    return base64.b64decode(text.partition(",")[2] if text.startswith("data:") else text)


def _image_type(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


class Form:
    """A form with one file, the way browsers send it."""

    def __init__(self, fields: dict[str, str], name: str, data: bytes, field: str):
        mark = secrets.token_hex(16)
        self.type = f"multipart/form-data; boundary={mark}"
        head = "".join(
            f'--{mark}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'
            for key, value in fields.items()
        )
        name = name.replace('"', "%22").replace("\r", "%0D").replace("\n", "%0A")
        head += f'--{mark}\r\nContent-Disposition: form-data; name="{field}"; filename="{name}"\r\n'
        head += "Content-Type: application/octet-stream\r\n\r\n"
        self.data = head.encode("utf-8", "replace") + data + f"\r\n--{mark}--\r\n".encode()


class ToolCalls:
    """Puts together tool calls that arrive in fragments."""

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.by_index: dict[int, dict] = {}

    def add(self, parts: list[dict]) -> None:
        for position, part in enumerate(parts):
            index = part.get("index", position)
            call = self.by_index.get(index)
            # Some servers send every call with the same index but a new id.
            if call is None or (part.get("id") and call["id"] and part["id"] != call["id"]):
                call = {"id": "", "name": "", "arguments": ""}
                self.by_index[index] = call
                self.calls.append(call)
            function = part.get("function") or {}
            arguments = function.get("arguments") or ""
            call["id"] = call["id"] or part.get("id") or ""
            call["name"] = call["name"] or function.get("name") or ""
            call["arguments"] += arguments if isinstance(arguments, str) else json.dumps(arguments)

    def done(self) -> Iterator[tuple[str, list[dict]]]:
        if self.calls:
            for number, call in enumerate(self.calls):
                call["id"] = call["id"] or f"call_{number}"
            yield "tool_calls", self.calls


def _text(content: Any) -> str:
    """The text of a reply. Some servers send a list of parts instead of a string."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(map(_text, content))
    if isinstance(content, dict):
        return _text(content.get("text") or content.get("value"))
    return ""


def _pieces(event: dict, field: str, calls: ToolCalls) -> Iterator[tuple[str, str]]:
    for choice in event.get("choices") or []:
        part = choice.get(field) or {}
        if thinking := _text(part.get("reasoning")) or _text(part.get("reasoning_content")):
            yield "thinking", thinking
        if text := _text(part.get("content")):
            yield "text", text
        calls.add(part.get("tool_calls") or [])
        if choice.get("finish_reason") == "length":
            yield "truncated", ""
