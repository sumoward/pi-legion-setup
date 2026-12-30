"""Speech engine client for pi-speech (SB-10, see switchboard/CONTRACT.md).

Two directions, one async class each:

- :class:`ListenStream` on ``WS /listen``: the client sends the
  microphone as binary 16 kHz mono PCM16LE; the engine answers with
  ``speech_start``, ``speech_end`` and ``final {text, ms}`` JSON text
  frames.  The final comes after 0.8 s of silence.
- :class:`SpeakStream` on ``WS /speak/stream``: the client sends
  ``{type: speak, id, text, voice}`` to queue a sentence and
  ``{type: cancel, id}`` to stop one reply.  The engine answers with a
  ``start`` frame, binary chunks (one byte id length, the id, then
  44.1 kHz mono PCM16LE samples), a ``done`` frame per id and an
  ``error`` frame when something went wrong.  Sound is made faster
  than it plays: ``done`` means made, not heard.
- :meth:`PiSpeech.health` on ``GET /health`` answers one JSON object.

Checked against pi-speech 0.2.0.  Both sockets open with a ``ready``
frame.

Voice name per lane: ``PiSpeech(voices={"claude": "..."})`` maps a lane
id to the voice name used for that lane.  Any other lane uses the
engine's own default voice: the engine refuses names it does not know,
so the gateway passes on only the names in ``VOICES``.

Reconnect with a limit: a dropped connection is re-opened up to
``max_reconnects`` times, waiting ``backoff_base * 2**drops`` seconds
(capped at ``backoff_cap``) before every reconnect, so an engine that
sends one good frame and then drops cannot cause a busy loop.  The
drop count is reset only by a frame received cleanly, never by a
reconnect, its ``ready`` frame or an ``error``.  When the limit is reached the stream raises
:class:`SpeechError` with a plain message.

The device token, when one is set, is only ever presented in a
handshake header; it is never part of a URL, an error message or a
log line.  ``websockets`` is imported lazily inside the default
connector, and both the connector and the HTTP fetcher are
injectable, so the tests run on fakes without the package installed.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import urllib.error
import urllib.request
from collections.abc import Mapping

NOT_READY_MESSAGE = "the speech engine is not ready yet"
CONNECT_FAILED_MESSAGE = "cannot reach the speech engine"
GAVE_UP_MESSAGE = "the speech engine connection keeps failing; giving up"
SEND_FAILED_MESSAGE = "could not send to the speech engine"

log = logging.getLogger("switchboard.speech")

# The voices pi-speech 0.2.0 lists at /voices; its default is supertonic-F1.
VOICES = frozenset(f"supertonic-{kind}{n}" for kind in "MF" for n in range(1, 6))
MAX_HEALTH_BYTES = 64 * 1024

SEND_WAIT = 5.0  # seconds a sentence waits for the connection
STABLE_SECONDS = 10.0  # a connection this old was a good one
CLOSE_WAIT = 1.0  # seconds a slow engine may take to say goodbye


class SpeechError(RuntimeError):
    """The speech engine could not be reached, or said no.

    The message is always plain and never contains a token.
    """


class SentenceError(SpeechError):
    """One sentence could not be spoken; the engine is still there."""


class PiSpeech:
    """Client for one pi-speech engine.

    ``connect`` is an async callable ``connect(url) -> socket`` with
    ``recv()``, ``send(data)``, ``close()``; the default lazy-imports
    ``websockets`` and presents the token as a Bearer header.
    ``sleep`` defaults to ``asyncio.sleep`` (tests inject a recorder).
    ``http_get`` is ``async (url, token) -> (status, body)``.
    """

    def __init__(
        self,
        base_url: str,
        token: str | None = None,
        voices: Mapping[str, str] | None = None,
        *,
        connect=None,
        sleep=None,
        http_get=None,
        max_reconnects: int = 3,
        backoff_base: float = 0.5,
        backoff_cap: float = 3.0,
    ) -> None:
        if max_reconnects < 0:
            raise ValueError("max_reconnects must not be negative")
        if backoff_base < 0 or backoff_cap < 0:
            raise ValueError("backoff must not be negative")
        self.base_url = base_url.rstrip("/")
        self.token = token or None
        self.voices = dict(voices or {})
        self.max_reconnects = max_reconnects
        self.backoff_base = backoff_base
        self.backoff_cap = backoff_cap
        self._connect = connect or self._default_connect
        self._sleep = sleep or asyncio.sleep
        self._http_get = http_get or _urllib_get

    # --- voice per lane ---------------------------------------------------

    def voice_for(self, lane: str | None) -> str | None:
        """The voice name for a lane; None means the engine's default."""
        return self.voices.get(lane)

    def backoff(self, drops: int) -> float:
        """Seconds to wait before reconnect number ``drops + 1``."""
        return min(self.backoff_base * (2 ** drops), self.backoff_cap)

    # --- streams -----------------------------------------------------------

    def listen(self, on_start=None, on_end=None, on_final=None) -> "ListenStream":
        return ListenStream(self, on_start=on_start, on_end=on_end, on_final=on_final)

    def speak(self, on_start=None, on_audio=None, on_done=None, on_error=None) -> "SpeakStream":
        return SpeakStream(
            self, on_start=on_start, on_audio=on_audio, on_done=on_done, on_error=on_error
        )

    # --- health -------------------------------------------------------------

    async def health(self) -> dict:
        """GET /health; a 503 gives the plain not-ready message."""
        try:
            status, body = await self._http_get(self.base_url + "/health", self.token)
        except Exception:
            raise SpeechError(CONNECT_FAILED_MESSAGE) from None
        if status == 503:
            raise SpeechError(NOT_READY_MESSAGE)
        if status >= 400:
            raise SpeechError(f"the speech engine health check failed (HTTP {status})")
        try:
            reply = json.loads(body)
        except Exception:
            raise SpeechError("the speech engine health reply is not valid JSON") from None
        if not isinstance(reply, dict):
            raise SpeechError("the speech engine health reply is not valid JSON")
        return reply

    # --- default transport (lazy import; never used by the tests) ------------

    async def _default_connect(self, url: str):
        try:
            import websockets
        except ImportError:
            raise SpeechError(
                "the websockets package is not installed; install it to reach the speech engine"
            ) from None
        headers = {}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        try:
            return await websockets.connect(url, additional_headers=headers)
        except Exception:
            # The exception text may quote request details; keep it plain.
            raise SpeechError(CONNECT_FAILED_MESSAGE) from None


async def _urllib_get(url: str, token: str | None) -> tuple[int, bytes]:
    # On a thread: a slow engine must not hold up the call's own loop.
    return await asyncio.to_thread(_blocking_get, url, token)


def _blocking_get(url: str, token: str | None) -> tuple[int, bytes]:
    headers = {"Authorization": "Bearer " + token} if token else {}
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, response.read(MAX_HEALTH_BYTES)
    except urllib.error.HTTPError as error:
        return error.code, error.read(MAX_HEALTH_BYTES)


class _Stream:
    """Shared reconnect loop: a clean frame on a connection that has
    lasted resets the drop count, a reconnect never does, and every reconnect waits for a growing
    backoff first."""

    def __init__(self, engine: PiSpeech, path: str) -> None:
        self.engine = engine
        self.path = path
        self.ws = None
        self.on_drop = None  # called whenever the connection is lost
        self._up = asyncio.Event()
        self._over = False

    async def _open(self) -> None:
        try:
            # The address is given as http(s); sockets need ws(s).
            url = re.sub("^http", "ws", self.engine.base_url) + self.path
            self.ws = await self.engine._connect(url)
            self._up.set()
        except SpeechError:
            raise
        except Exception:
            raise SpeechError(CONNECT_FAILED_MESSAGE) from None

    async def _close(self) -> None:
        ws, self.ws = self.ws, None
        if ws is None:
            return
        self._up.clear()
        if self.on_drop is not None:
            self.on_drop()
        try:
            await asyncio.wait_for(ws.close(), CLOSE_WAIT)
        except Exception:
            pass

    async def _send(self, frame: dict) -> None:
        if self.ws is None and not self._over:
            try:
                await asyncio.wait_for(self._up.wait(), SEND_WAIT)
            except TimeoutError:
                pass
        if self.ws is None:
            raise SpeechError(SEND_FAILED_MESSAGE + ": not connected")
        try:
            await self.ws.send(json.dumps(frame))
        except Exception:
            raise SpeechError(SEND_FAILED_MESSAGE) from None

    async def run(self) -> None:
        """Stay connected, dispatch frames, reconnect with a limit."""
        try:
            await self._run()
        finally:
            self._over = True
            self._up.set()  # let go of a sentence waiting to be sent

    async def _run(self) -> None:
        drops = 0
        while True:
            try:
                await self._open()
                opened = time.monotonic()
                while True:
                    frame = await self.ws.recv()
                    # Only a frame received cleanly resets the count; the
                    # "ready" every new connection starts with, or an
                    # error, does not. Nor does one on a connection that
                    # keeps dropping, or the limit would never be reached.
                    if (self._dispatch(frame) not in ("ready", "error")
                            and time.monotonic() - opened >= STABLE_SECONDS):
                        drops = 0
            except asyncio.CancelledError:
                await self._close()
                raise
            except Exception:
                await self._close()
            if drops >= self.engine.max_reconnects:
                log.warning("%s dropped; %s", self.path, GAVE_UP_MESSAGE)
                raise SpeechError(GAVE_UP_MESSAGE)
            await self.engine._sleep(self.engine.backoff(drops))
            drops += 1

    def _dispatch(self, frame) -> str | None:  # pragma: no cover - overridden
        raise NotImplementedError


class ListenStream(_Stream):
    """WS /listen: receives speech_start, speech_end, final {text, ms}."""

    def __init__(self, engine: PiSpeech, on_start=None, on_end=None, on_final=None) -> None:
        super().__init__(engine, "/listen")
        self.on_start = on_start
        self.on_end = on_end
        self.on_final = on_final

    async def send_audio(self, pcm: bytes) -> None:
        """Pass microphone sound on; dropped while not connected."""
        if self.ws is None:
            return
        try:
            await self.ws.send(pcm)
        except Exception:
            pass  # the run loop sees the drop and reconnects

    def _dispatch(self, frame) -> str | None:
        if isinstance(frame, (bytes, bytearray)):
            return None  # the engine answers in text frames only
        message = json.loads(frame)
        if not isinstance(message, dict):
            raise ValueError("listen frame is not a JSON object")
        kind = message.get("type")
        if kind == "speech_start":
            if self.on_start is not None:
                self.on_start()
        elif kind == "speech_end":
            if self.on_end is not None:
                self.on_end()
        elif kind == "final":
            if self.on_final is not None:
                self.on_final(str(message.get("text", "")), message.get("ms", 0))
        return kind


class SpeakStream(_Stream):
    """WS /speak/stream: sends speak/cancel, receives start, binary
    PCM16LE chunks, done and error."""

    def __init__(
        self, engine: PiSpeech, on_start=None, on_audio=None, on_done=None, on_error=None
    ) -> None:
        super().__init__(engine, "/speak/stream")
        self.on_start = on_start
        self.on_audio = on_audio
        self.on_done = on_done
        self.on_error = on_error

    async def speak(self, id: str, text: str, lane: str | None = None) -> None:
        frame = {"type": "speak", "id": id, "text": text}
        voice = self.engine.voice_for(lane)
        if voice:
            frame["voice"] = voice
        await self._send(frame)

    async def cancel(self, id: str) -> None:
        if self.ws is None:
            return  # nothing is being said over a lost connection
        await self._send({"type": "cancel", "id": id})

    def _dispatch(self, frame) -> str | None:
        if isinstance(frame, (bytes, bytearray)):
            self._chunk(bytes(frame))
            return None
        message = json.loads(frame)
        if not isinstance(message, dict):
            raise ValueError("speak frame is not a JSON object")
        kind = message.get("type")
        if kind == "start":
            if self.on_start is not None:
                self.on_start(message.get("id"))
        elif kind == "done":
            if self.on_done is not None:
                self.on_done(message.get("id"))
        elif kind == "error":
            if self.on_error is not None:
                self.on_error(message.get("id"), self._error_message(message))
        return kind

    @staticmethod
    def _error_message(message: dict) -> str:
        raw = str(message.get("error") or message.get("message") or "")
        if message.get("code") == 503 or "not_ready" in raw:
            return NOT_READY_MESSAGE
        return raw or "the speech engine reported an error"

    def _chunk(self, frame: bytes) -> None:
        # One byte id length, the id, then PCM16LE samples.
        if not frame:
            raise ValueError("binary chunk is empty")
        length = frame[0]
        if len(frame) < 1 + length:
            raise ValueError("binary chunk is truncated")
        id_bytes = frame[1 : 1 + length]
        pcm = frame[1 + length :]
        if self.on_audio is not None:
            self.on_audio(id_bytes.decode("utf-8"), pcm)
