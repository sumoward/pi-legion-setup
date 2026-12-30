"""Qwen talk lane: a live conversation with the local model (SB-13).

One Lane subclass, ``LocalChatLane`` (the registry auto-selects it for
the ``local_chat`` adapter).  It talks to a local OpenAI-style server
over loopback only, streaming via ``http.client``:

- ``POST <url>/chat/completions`` with ``{model, messages, stream:
  true}``; SSE ``data:`` lines are parsed and the delta text yielded
  as pieces.
- System prompt: short spoken sentences.
- History: the last 20 turns per session, keyed by the session
  object itself (assumed hashable; an unhashable session falls back
  to its identity).
- ``interrupt(session)`` sets the session's stop event and shuts the
  connection down, which wakes a read that is still waiting for the
  model (closing the response would wait for that read instead).
- A stream that ends without ``[DONE]`` is reported as cut off.
- HTTP 429 (or an error payload mentioning "busy") surfaces the exact
  message ``the local model is busy`` as a :class:`LaneError`.
- Only loopback addresses are accepted: 127.0.0.1, ::1 and localhost.
  Any other host makes health report not-ok and ``converse`` refuse.
  The health check does no network call, so the doctor stays fast.

No dispatched work: ``_dispatch``/``_poll`` keep the base defaults
(refuses / ``unknown`` event) since this is a live talk lane only.
Stdlib only (http.client, json, threading); free, local, private.
"""

from __future__ import annotations

import http.client
import json
import os
import socket
import threading
from collections.abc import Iterator
from typing import Any
from urllib.parse import urlparse

from .base import Health, Lane, LaneError

# The contract's words for this lane's system prompt.
SYSTEM_PROMPT = "You are a helpful local voice. Speak in short spoken sentences."

# History cap: at most this many turns (a turn is one user message and
# one assistant reply) are kept and sent per session.
MAX_TURNS = 20

# The exact words when the local model is busy (HTTP 429 or a busy
# engine error payload).
BUSY_MESSAGE = "the local model is busy"

# Hosts accepted as loopback.  Anything else is refused.
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})

# Schemes accepted; a local model server is plain http on loopback.
_ALLOWED_SCHEMES = frozenset({"http", "https"})

_DEFAULT_TIMEOUT = 120.0


def _loopback_problem(url: str) -> str | None:
    """Why ``url`` is not an acceptable loopback URL, or None if ok."""
    try:
        parts = urlparse(url)
        host = parts.hostname
        scheme = (parts.scheme or "").lower()
    except ValueError as exc:
        return f"url {url!r} cannot be parsed: {exc}"
    if scheme not in _ALLOWED_SCHEMES:
        return (
            f"only loopback addresses are accepted, got url {url!r} "
            f"with scheme {scheme!r}"
        )
    if host not in LOOPBACK_HOSTS:
        return (
            f"only loopback addresses are accepted ({', '.join(sorted(LOOPBACK_HOSTS))}), "
            f"got host {host!r} in {url!r}"
        )
    return None


class LocalChatLane(Lane):
    """A live, free, private talk lane for the local model.

    ``url`` is the OpenAI-style base (e.g. ``http://127.0.0.1:8080/v1``)
    and ``model`` the model name; both come from the lane file.  The
    chat endpoint is ``<url>/chat/completions``.
    """

    def __init__(
        self,
        id: str,
        name: str | None = None,
        *,
        live: bool = True,
        cost_class: str = "free",
        private_ok: bool = True,
        allow_paid: bool = False,
        url: str | None = None,
        model: str | None = None,
        voice: str | None = None,
        timeout: float = _DEFAULT_TIMEOUT,
        max_turns: int = MAX_TURNS,
    ) -> None:
        super().__init__(
            id,
            name,
            live=live,
            cost_class=cost_class,
            private_ok=private_ok,
            allow_paid=allow_paid,
        )
        self.url = url
        self.model = model if model else id
        self.voice = voice
        self.timeout = float(timeout)
        self.max_turns = int(max_turns)
        # A bad URL is a health result, not a crash at construction.
        self._url_problem = (
            _loopback_problem(url) if url else "no url configured"
        )
        self._lock = threading.Lock()
        self._stop: dict[Any, threading.Event] = {}
        self._active: dict[Any, Any] = {}  # session key -> open connection
        self._history: dict[Any, list[dict[str, str]]] = {}

    # -- helpers ----------------------------------------------------------

    @staticmethod
    def _session_key(session: Any) -> Any:
        """Dict key for a session, hashable or not."""
        try:
            hash(session)
        except TypeError:
            return ("id", id(session))
        return ("value", session)

    def _endpoint(self) -> str:
        return (self.url or "").rstrip("/") + "/chat/completions"

    # -- health ----------------------------------------------------------

    def _check_health(self) -> Health:
        if self._url_problem:
            return Health(False, f"{self.name}: {self._url_problem}")
        return Health(True, f"{self.name} is on loopback at {self.url}")

    # -- conversation ------------------------------------------------------

    def _converse(self, session: Any, text: str) -> Iterator[str]:
        self.check_paid()
        if self._url_problem:
            raise LaneError(f"{self.name}: {self._url_problem}")
        if not isinstance(text, str):
            raise LaneError(f"{self.name} needs text to talk about")

        key = self._session_key(session)
        stop = threading.Event()
        # Set up eagerly so an interrupt that lands before the first
        # piece is read still counts.
        with self._lock:
            self._stop[key] = stop
            history = self._history.setdefault(key, [])
            history.append({"role": "user", "content": text})
            # Keep the last max_turns turns (two messages per turn); the
            # drop is rounded to a whole turn so a pair is never split.
            excess = len(history) - 2 * self.max_turns
            if excess > 0:
                del history[: excess + excess % 2]
            messages = [{"role": "system", "content": SYSTEM_PROMPT}, *history]
            payload = json.dumps(
                {
                    "model": self.model,
                    "messages": messages,
                    "stream": True,
                }
            ).encode("utf-8")

        # http.client rather than urllib: the connection is known before the
        # model answers, so interrupt() works then too, and neither proxies
        # nor redirects can carry the talk off loopback.
        conn = wire = None
        try:
            parts = urlparse(self._endpoint())
            connect = (http.client.HTTPSConnection if parts.scheme == "https"
                       else http.client.HTTPConnection)
            conn = connect(parts.hostname, parts.port, timeout=self.timeout)
            conn.connect()
            # A second handle on the connection, for interrupt() to shut down.
            wire = socket.socket(fileno=os.dup(conn.sock.fileno()))
            with self._lock:
                self._active[key] = wire
            conn.request("POST", parts.path, body=payload, headers={
                "Content-Type": "application/json",
                "Accept": "text/event-stream",
                "Connection": "close",
            })
            response = conn.getresponse()
            if conn.sock is not None:
                conn.sock.close()  # the response keeps the connection until it is closed
        except (OSError, ValueError, http.client.HTTPException) as exc:
            if conn is not None:
                conn.close()
            self._finish(key, stop, wire, None, text, "")
            if stop.is_set():
                return iter(())
            raise LaneError(f"{self.name} cannot reach {self.url}: {exc}") from exc
        if response.status != 200:
            error = self._http_error(response)
            self._finish(key, stop, wire, response, text, "")
            raise error
        return self._stream(key, stop, wire, response, text)

    def _http_error(self, response: Any) -> LaneError:
        """429 or a busy engine payload -> the exact busy message."""
        body = b""
        try:
            body = response.read() or b""
        except Exception:
            body = b""
        text = body.decode("utf-8", "replace").lower()
        if response.status == 429 or "busy" in text:
            return LaneError(BUSY_MESSAGE)
        return LaneError(
            f"{self.name} chat endpoint failed with HTTP {response.status}"
        )

    def _stream(
        self,
        key: Any,
        stop: threading.Event,
        wire: socket.socket,
        response: Any,
        text: str,
    ) -> Iterator[str]:
        """Read SSE ``data:`` lines, yielding delta text pieces."""
        reply_parts: list[str] = []
        try:
            while True:
                if stop.is_set():
                    return
                try:
                    raw = response.readline()
                except (OSError, http.client.HTTPException):
                    raw = b""
                if not raw:
                    if stop.is_set():
                        return  # interrupt() shut the connection down
                    raise LaneError(f"{self.name} stopped before finishing")
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                data = line[len("data:"):].strip()
                if data == "[DONE]":
                    return
                try:
                    chunk = json.loads(data)
                except json.JSONDecodeError:
                    continue
                if isinstance(chunk, dict) and "error" in chunk:
                    error = chunk["error"]
                    message = str(error.get("message", "")
                                  if isinstance(error, dict) else error).lower()
                    if "busy" in message:
                        raise LaneError(BUSY_MESSAGE)
                    raise LaneError(f"{self.name} reported: {message or chunk}")
                for choice in chunk.get("choices") or []:
                    piece = (choice.get("delta") or {}).get("content")
                    if piece:
                        reply_parts.append(piece)
                        yield piece
        finally:
            self._finish(key, stop, wire, response, text, "".join(reply_parts))

    def _finish(
        self,
        key: Any,
        stop: threading.Event,
        wire: socket.socket | None,
        response: Any,
        user_text: str,
        reply_text: str,
    ) -> None:
        """Close up and record what was said; an unanswered turn is dropped."""
        if response is not None:
            response.close()
        with self._lock:
            if self._active.get(key) is wire:
                del self._active[key]
            if wire is not None:
                wire.close()
            if self._stop.get(key) is stop:
                del self._stop[key]
            history = self._history[key]
            if reply_text:
                history.append({"role": "assistant", "content": reply_text})
            elif history and history[-1] == {"role": "user", "content": user_text}:
                history.pop()

    def _interrupt(self, session: Any) -> None:
        key = self._session_key(session)
        with self._lock:
            stop = self._stop.get(key)
            wire = self._active.get(key)
            if stop is not None:
                stop.set()
            if wire is not None:
                try:
                    wire.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass  # the other side already closed it
