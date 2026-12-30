"""Switchboard gateway (SB-08, see switchboard/CONTRACT.md).

One safe door into the switchboard: the text page from
``switchboard/web`` (which may not exist yet -- then ``/`` is a plain
404 and everything else still works), ``/health``, and the ``/ws``
text protocol, all on loopback only.

    python3 -m switchboard.gateway [--host 127.0.0.1] [--port 8793]
                                   [--lanes config/switchboard-lanes.json]
                                   [--ledger PATH] [--web-root DIR]
                                   [--allow-host HOST] [--allow-origin ORIGIN]

Device token: read only from the ``SWITCHBOARD_DEVICE_TOKEN``
environment variable, never from an argument (arguments show in
``ps``), never logged and never stored.  If it is unset or empty the
gateway refuses to start: printing a generated token once would put
it in terminal scrollback and any captured log, which the contract
forbids ("never log or store a token").  Set a long random value,
for example one made by ``secrets.token_urlsafe(32)``, in the
service environment, and type the same value into the page once.

Connection checks, all before any message is read (modelled on the
voice page checks in ``swarm-history/server.py``, tightened to exact
matches as the contract requires):

1. Binding beyond loopback is refused outright.  The bind host must
   be ``localhost`` or a loopback IP literal; ``0.0.0.0``, a LAN
   address or another hostname never starts.
2. Exact ``Host``: exactly one header, hostname ``127.0.0.1``,
   ``::1`` or ``localhost`` (or an exact ``--allow-host`` entry, for
   a future Tailscale Serve name), with the bound port when a port
   is present.  This is the DNS-rebinding guard.
3. Exact ``Origin`` on ``/ws``: present, and exactly
   ``http://<loopback>:<bound port>`` (or an exact
   ``--allow-origin`` entry).  On plain HTTP requests an ``Origin``
   is optional, but if sent it must match the same way.
4. Device token on ``/ws``, in the handshake -- never in a message,
   so a bad token is refused before anything is read.  A browser
   page presents it as a WebSocket subprotocol,
   ``new WebSocket(url, ["switchboard", token])`` (the server only
   ever selects ``"switchboard"`` back, never the token); other
   clients may use ``Authorization: Bearer <token>`` or an
   ``X-Switchboard-Token`` header.  ``/ws?token=<token>`` is also
   accepted for clients that can do neither, but is the least
   preferred form because URLs get copied around; the gateway never
   logs request paths, so it does not leak that way here.  If
   several forms are presented, every one must match.
5. One active call: a second ``/ws`` connection is closed with
   code 1013 before any message is read from it.  The slot is
   claimed in the handler (not during the handshake) so a client
   that vanishes mid-handshake cannot wedge the gateway, and it is
   released when the call ends, so reconnecting just works.

The page files and ``/health`` need no token (the page must load
before a token can be typed into it, and it contains no secrets),
but the Host/Origin checks still apply.  ``/health`` answers one
JSON line with no private data.

Text protocol (JSON text frames; see the contract).  Client:
``hello``, ``text {text, client_id}``, ``audio_start``,
``audio_stop``, ``stop``.  Server: ``state {call}``,
``say {id, lane, text}``, ``show {lane, text}``,
``card {approval}``, ``heard {text}``, ``error {message}``.
Voice (``switchboard/call.py``) runs from ``audio_start`` to
``audio_stop`` when a speech engine is set.  Binary frames up are the
microphone and go to the engine; binary frames down are the sentence
being spoken, sent at most ``LEAD_SECONDS`` ahead of playback so that
an interruption is heard at once.  Sound is never stored.  Every answer
is spoken during a call, typed or not.  While speaking and for 300 ms
after only stop words act, unless the client reports headphones
(``hello {headphones: true}``).  A lost engine falls back to typing
with a plain message.  The engine's loopback address comes from
``SWITCHBOARD_SPEECH_URL`` and its token from ``VOICE_TOKEN``; without
an address, audio is answered "not available yet".

``client_id`` is the idempotency key for a ``text`` frame.  The
gateway remembers the reply for recent client_ids: reconnecting
and resending the same ``client_id`` with the same text replays
the original reply and makes no second task, even if the first
connection dropped while the switchboard was still handling it.
The same ``client_id`` with different text is an error and
dispatches nothing.  (The memory is per gateway process; the
ledger is what survives a restart.)  A ``text`` frame without a
``client_id`` is handled once with a generated id and cannot be
deduplicated, so clients should always send one.

One call is one core session, kept across reconnects, so focus, a
held utterance and an unread report survive a dropped connection.
Delayed-dispatch failures that arrive while a call is connected
are pushed to it; ones that arrive while nobody is connected wait
in the core and are delivered with the next utterance.

The gateway never merges, publishes, sends, buys, deletes or
signs in; it only serves files and passes text to the core.
"""

from __future__ import annotations

import argparse
import asyncio
import hmac
import ipaddress
import json
import logging
import mimetypes
import os
import signal
import sys
import time
import uuid
from collections import OrderedDict
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from . import housekeeping
from .call import Call
from .router import parse as parse_route
from .speech import VOICES, PiSpeech, SentenceError

__all__ = [
    "DEFAULT_HOST",
    "DEFAULT_PORT",
    "TOKEN_ENV",
    "EngineSpeakSink",
    "Gateway",
    "GatewayError",
    "build_gateway",
    "ensure_loopback_host",
    "main",
    "out_to_frame",
    "speech_from_env",
    "token_from_env",
]

logger = logging.getLogger("switchboard.gateway")

TOKEN_ENV = "SWITCHBOARD_DEVICE_TOKEN"
DEFAULT_HOST = "127.0.0.1"
# 8790 dashboard, 8791 API, 8792 voice page; the switchboard is next.
DEFAULT_PORT = 8793
LOOPBACK_HOSTNAMES = ("127.0.0.1", "::1", "localhost")
CALL_STATES = ("idle", "listening", "thinking", "speaking")
MAX_TEXT_CHARS = 8000
MAX_CLIENT_ID_CHARS = 128
_REMEMBERED_REPLIES = 256
_POLL_SECONDS = 0.25
_HOUSEKEEPING_SECONDS = 3600.0  # how often to look whether a backup is due
SPEECH_URL_ENV = "SWITCHBOARD_SPEECH_URL"
SPEECH_TOKEN_ENV = "VOICE_TOKEN"  # the name pi-speech itself uses
LEAD_SECONDS = 0.2           # sound sent ahead of playback
_SOUND_BYTES = 44100 * 2     # one second of 44.1 kHz mono PCM16
_PIECE_BYTES = 4410          # 50 ms of it
SOUND_WAIT = 15.0            # longest silence from the engine mid-sentence
_MAX_MIC_BYTES = 64 * 1024   # two seconds of 16 kHz mono PCM16
WATCHER_WAIT = 10.0          # longest the first check may delay the page
_NO_AUDIO = {"type": "error",
             "message": "Audio is not available yet; please type."}
_DEFAULT_WEB_ROOT = Path(__file__).resolve().parent / "web"
_DEFAULT_LEDGER = Path.home() / ".local" / "share" / "switchboard" / "ledger.db"
_CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json",
    ".webmanifest": "application/manifest+json",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".txt": "text/plain; charset=utf-8",
}
_CSP = (
    "default-src 'self'; script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
    "connect-src 'self' ws: wss:; worker-src 'self' blob:; "
    "media-src 'self' blob:; base-uri 'none'; form-action 'none'"
)


class GatewayError(ValueError):
    """The gateway cannot start as configured; message is safe to print."""


def ensure_loopback_host(host):
    """Return ``host`` if it is loopback, else refuse to bind it.

    Only ``localhost`` and loopback IP literals count.  A hostname
    that merely resolves to loopback is refused: the bind must be
    exactly what it claims to be.
    """
    value = str(host or "").strip().lower().strip("[]")
    if value == "localhost":
        return value
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        address = None
    if address is not None and address.is_loopback:
        return value
    raise GatewayError(
        f"refusing to bind {host!r}: the gateway is loopback only "
        "(127.0.0.1, ::1 or localhost); use Tailscale Serve for the phone"
    )


def token_from_env(environ=None):
    """The device token from the environment; refuse to start without it."""
    environ = os.environ if environ is None else environ
    token = environ.get(TOKEN_ENV) or ""
    if not token.strip():
        raise GatewayError(
            f"{TOKEN_ENV} is not set; refusing to start without a device "
            "token. Set it in the environment to a long random value "
            "(for example one made by secrets.token_urlsafe(32)); it is "
            "never logged or stored."
        )
    return token


def _parse_host_header(raw):
    """``(hostname, port|None)`` from a Host header, or ``(None, None)``.

    Same shape as ``swarm-history/server.py``: lowercase hostname,
    bracketed IPv6, optional numeric port, nothing else.
    """
    if not raw:
        return None, None
    value = str(raw).strip().lower()
    if not value or any(ch.isspace() or ch in "/@\\?#" for ch in value):
        return None, None
    if value.startswith("["):
        if "]" not in value:
            return None, None
        hostname, rest = value[1:].split("]", 1)
        if not hostname:
            return None, None
        if not rest:
            return hostname, None
        if not rest.startswith(":") or not rest[1:].isdigit():
            return None, None
        port = int(rest[1:])
        return (hostname, port) if 1 <= port <= 65535 else (None, None)
    if ":" in value:
        hostname, _, port_text = value.partition(":")
        if not hostname or not port_text.isdigit():
            return None, None
        port = int(port_text)
        return (hostname, port) if 1 <= port <= 65535 else (None, None)
    return value, None


def _normalise_allow_hosts(allow_hosts):
    """Exact extra Host entries as ``(hostname, port|None)`` pairs."""
    entries = []
    for raw in allow_hosts or ():
        for part in str(raw).split(","):
            token = part.strip()
            if not token:
                continue
            hostname, port = _parse_host_header(token)
            if hostname is None or "*" in hostname:
                raise GatewayError(f"invalid --allow-host entry: {token!r}")
            entries.append((hostname, port))
    return tuple(entries)


def _normalise_allow_origins(allow_origins):
    """Exact extra Origin strings (no wildcards, no paths)."""
    entries = []
    for raw in allow_origins or ():
        for part in str(raw).split(","):
            token = part.strip()
            if not token:
                continue
            parsed = urlsplit(token)
            if (
                parsed.scheme not in ("http", "https")
                or not parsed.hostname
                or parsed.path not in ("", "/")
                or parsed.query
                or parsed.fragment
                or "@" in parsed.netloc
                or "*" in token
            ):
                raise GatewayError(f"invalid --allow-origin entry: {token!r}")
            entries.append(token.rstrip("/"))
    return tuple(entries)


def out_to_frame(out, say_id=None):
    """Map one core ``Out`` to a contract server frame (a dict)."""
    kind = getattr(out, "kind", "")
    text = getattr(out, "text", "") or ""
    lane = getattr(out, "lane", None)
    data = getattr(out, "data", None)
    if kind == "say":
        frame = {"type": "say", "id": say_id, "lane": lane, "text": text}
    elif kind == "show":
        frame = {"type": "show", "lane": lane, "text": text}
    elif kind == "card":
        approval = data.get("approval") if isinstance(data, dict) else None
        frame = {"type": "card", "approval": approval, "text": text}
    elif kind == "state":
        call = data.get("call") if isinstance(data, dict) else None
        frame = {
            "type": "state",
            "call": call if call in CALL_STATES else "listening",
            "action": text,
        }
    else:  # an Out kind this gateway does not know: show, never drop
        frame = {"type": "show", "lane": lane, "text": text}
    if isinstance(data, dict) and data:
        frame["data"] = data
    return frame


class EngineSpeakSink:
    """Plays sentences from an SB-10 speak stream on the page.

    ``speak(id, text, lane)`` sends the sound through ``send_sound``
    and returns when the page has *played* it: the engine makes sound
    much faster than it is heard.  ``cancel(id)`` stops it at once.  A
    lost connection ends the sentence (its text is on the page); a
    stream that gives up raises the engine's plain message.
    """

    def __init__(self, engine, send_sound):
        self._send_sound = send_sound
        self._playing = {}  # id -> queue of pcm, None (end) or an error
        self._stream = engine.speak(
            on_audio=self._put, on_done=self._put,
            on_error=lambda id, message: self._put(id, SentenceError(message)))
        self._stream.on_drop = self._end_all
        self._task = asyncio.ensure_future(self._stream.run())
        self._task.add_done_callback(self._run_over)

    def _put(self, id, item=None):
        if id is None:  # an error that names no sentence: the current one
            self._end_all(item)
            return
        queue = self._playing.get(id)
        if queue is not None:
            queue.put_nowait(item)

    def _end_all(self, item=None):
        for id in list(self._playing):
            self._put(id, item)

    def _run_over(self, task):
        error = None if task.cancelled() else task.exception()
        self._end_all(error)

    async def speak(self, id, text, lane=None):
        queue = self._playing[id] = asyncio.Queue()
        now = asyncio.get_running_loop().time
        ends = 0.0  # when the page will have played everything sent
        try:
            await self._stream.speak(id, text, lane)
            while True:
                try:
                    item = await asyncio.wait_for(queue.get(), SOUND_WAIT)
                except TimeoutError:
                    raise SentenceError("the speech engine did not finish") from None
                if item is None:
                    break
                if isinstance(item, BaseException):
                    raise item
                for at in range(0, len(item), _PIECE_BYTES):
                    piece = item[at:at + _PIECE_BYTES]
                    await asyncio.sleep(max(0.0, ends - now() - LEAD_SECONDS))
                    if id not in self._playing:
                        return
                    await self._send_sound(piece)
                    ends = max(ends, now()) + len(piece) / _SOUND_BYTES
            await asyncio.sleep(max(0.0, ends - now()))
        finally:
            self._playing.pop(id, None)

    async def cancel(self, id):
        self._put(id)
        self._playing.pop(id, None)
        await self._stream.cancel(id)

    async def close(self):
        self._task.cancel()
        await asyncio.gather(self._task, return_exceptions=True)


def _speech_priority(out):
    """News that needs Brian (a question, a failure) goes first and
    survives "stop"; it carries the ledger event it came from."""
    data = getattr(out, "data", None)
    return "interrupt" if isinstance(data, dict) and "event_id" in data else "reply"


class _Voice:
    """The spoken half of one connection, from audio_start to audio_stop."""

    def __init__(self, gateway, send):
        self._gateway = gateway
        self._send = send
        self._listen = self._sink = None
        self._told = False
        self.call = None
        self.headphones = False

    @property
    def state(self):
        return "listening" if self.call is None else self.call.state

    async def _emit(self, frame):
        if frame.get("type") == "state":  # add the lanes and tasks
            frame = {**self._gateway._state_frame(frame["call"]), **frame}
        await self._send(frame)

    async def start(self):
        speech = self._gateway.speech
        if speech is None:
            await self._send(_NO_AUDIO)
            await self._emit({"type": "state", "call": "idle"})  # mic off
            return
        await self.stop()
        self._listen = speech.listen()
        self._sink = EngineSpeakSink(speech, self._send)
        self.call = Call(
            self._gateway.switchboard, session=self._gateway.session,
            speak_sink=self._sink, emit=self._emit,
            priority_for=_speech_priority,
            frame_for=lambda out: self._gateway._frames_for_outs([out])[0][0])
        self.call.set_headphones(self.headphones)
        self.call.attach_listen(self._listen)
        await self._send(self._gateway._state_frame("listening"))

    async def stop(self):
        call, self.call = self.call, None
        if call is not None:
            await call.close()
            await self._sink.close()

    async def feed(self, pcm):
        """One piece of microphone sound; never stored."""
        if self.call is None:
            if not self._told:  # once, not for every piece
                self._told = True
                await self._send(_NO_AUDIO)
        elif (self.call.state != "idle" and len(pcm) % 2 == 0
                and len(pcm) <= _MAX_MIC_BYTES):
            await self._listen.send_audio(bytes(pcm))


def speech_from_env(environ=None):
    """The speech engine named in the environment, or None."""
    environ = os.environ if environ is None else environ
    url = environ.get(SPEECH_URL_ENV, "").strip()
    if not url:
        return None
    parts = urlsplit(url)
    here = (parts.scheme == "http"
            and parts.hostname in ("127.0.0.1", "::1", "localhost"))
    # Tailscale Serve gives another of your own machines such a name.
    tailnet = (parts.scheme == "https"
               and (parts.hostname or "").endswith(".ts.net"))
    if not (here or tailnet):
        raise GatewayError(
            f"{SPEECH_URL_ENV} must be an http address on this machine, or "
            "an https address on your tailnet (.ts.net)")
    return PiSpeech(url, token=environ.get(SPEECH_TOKEN_ENV, "").strip())


class Gateway:
    """Loopback HTTP + WebSocket front door for one switchboard core."""

    def __init__(
        self,
        switchboard,
        *,
        token,
        host=DEFAULT_HOST,
        port=DEFAULT_PORT,
        web_root=None,
        allow_hosts=(),
        allow_origins=(),
        lane_configs=None,
        session="gateway",
        speech=None,
        watcher=None,
    ):
        self.switchboard = switchboard
        if not token or not str(token).strip():
            raise GatewayError("a device token is required")
        # Held in memory only: never logged, never written anywhere.
        self._token = str(token)
        self.host = ensure_loopback_host(host)
        port = int(port)
        if not 0 <= port <= 65535:
            raise GatewayError(f"invalid port: {port}")
        self.port = port
        self.web_root = Path(web_root) if web_root is not None else _DEFAULT_WEB_ROOT
        self.allow_hosts = _normalise_allow_hosts(allow_hosts)
        self.allow_origins = _normalise_allow_origins(allow_origins)
        self.lane_configs = list(lane_configs) if lane_configs is not None else None
        self.session = str(session)
        # Optional SB-10 speech engine; None keeps the call text-only.
        self.speech = speech
        self.watcher = watcher       # optional SB-18 watcher
        self._server = None
        self._bound_port = None
        self._active = None          # the one connected call, if any
        # Never repeats after a restart: the page skips ids it has seen.
        self._say_counter = int(time.time() * 1000)
        self._replies = OrderedDict()   # client_id -> (text, [frame json])
        self._inflight = {}             # client_id -> (text, asyncio.Task)
        self._owned_ledger = None
        self._housekeeper = None        # daily backup of the owned ledger

    # -- addresses ---------------------------------------------------------

    @property
    def effective_port(self):
        return self._bound_port if self._bound_port is not None else self.port

    @property
    def url(self):
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"http://{host}:{self.effective_port}/"

    # -- handshake checks (before any message is read) ----------------------

    def _host_ok(self, headers):
        hosts = headers.get_all("Host") or []
        if len(hosts) != 1:
            return False
        hostname, port = _parse_host_header(hosts[0])
        if hostname is None:
            return False
        if hostname in LOOPBACK_HOSTNAMES:
            return port is None or port == self.effective_port
        return any(
            hostname == allowed and (allowed_port is None or allowed_port == port)
            for allowed, allowed_port in self.allow_hosts
        )

    def _origin_ok(self, headers, *, required):
        origins = headers.get_all("Origin") or []
        if not origins:
            return not required
        if len(origins) != 1:
            return False
        origin = origins[0].strip()
        if origin in self.allow_origins:
            return True
        try:
            parsed = urlsplit(origin)
            origin_port = parsed.port
        except ValueError:
            return False
        if parsed.scheme != "http" or "@" in parsed.netloc:
            return False
        if parsed.path or parsed.query or parsed.fragment:
            return False
        hostname = (parsed.hostname or "").lower()
        if hostname not in LOOPBACK_HOSTNAMES:
            return False
        if origin_port is None:
            return self.effective_port == 80
        return origin_port == self.effective_port

    def _presented_tokens(self, headers, query):
        presented = []
        for value in headers.get_all("Authorization") or []:
            scheme, _, credential = value.strip().partition(" ")
            if scheme.lower() == "bearer" and credential.strip():
                presented.append(credential.strip())
            else:
                presented.append("")  # malformed: counts as a wrong token
        for name in ("X-Switchboard-Token", "X-Device-Token"):
            for value in headers.get_all(name) or []:
                presented.append(value.strip())
        for value in headers.get_all("Sec-WebSocket-Protocol") or []:
            for protocol in value.split(","):
                protocol = protocol.strip()
                if protocol and protocol != "switchboard":
                    presented.append(protocol)
        for value in parse_qs(query, keep_blank_values=True).get("token", []):
            presented.append(value)
        return presented

    def _token_ok(self, headers, query):
        presented = self._presented_tokens(headers, query)
        if not presented:
            return False
        expected = self._token.encode("utf-8")
        return all(
            hmac.compare_digest(candidate.encode("utf-8"), expected)
            for candidate in presented
        )

    def check_request(self, request):
        """Refusal category for a handshake/HTTP request, or ``None``.

        Pure header inspection: no message has been read yet when
        this runs, and the category names the failed check without
        echoing any header value (or the token) anywhere.
        """
        path, _, query = str(getattr(request, "path", "") or "").partition("?")
        headers = request.headers
        if not self._host_ok(headers):
            return "host"
        if path == "/ws":
            if not self._origin_ok(headers, required=True):
                return "origin"
            if not self._token_ok(headers, query):
                return "token"
        elif not self._origin_ok(headers, required=False):
            return "origin"
        return None

    # -- HTTP: health and the page folder -----------------------------------

    def health_body(self):
        """One line, no private data: no lanes, tasks, paths or token."""
        return b'{"ok": true, "service": "switchboard"}\n'

    def static_file(self, path):
        """``(status, content_type, body)`` for a page-folder path.

        A missing page folder (SB-09 not built yet) is a plain 404,
        as is anything outside the folder: ``..``, absolute paths,
        dotfiles and symlinks that escape the root are never served.
        """
        relative = unquote(path or "/")
        if "\x00" in relative or "\\" in relative:
            return 404, "text/plain; charset=utf-8", b"not found\n"
        if relative in ("", "/"):
            relative = "/index.html"
        parts = [part for part in relative.split("/") if part not in ("", ".")]
        if not parts or any(part == ".." or part.startswith(".") for part in parts):
            return 404, "text/plain; charset=utf-8", b"not found\n"
        try:
            root = self.web_root.resolve()
            candidate = root.joinpath(*parts).resolve()
        except (OSError, RuntimeError):
            return 404, "text/plain; charset=utf-8", b"not found\n"
        if not candidate.is_relative_to(root) or not candidate.is_file():
            if relative == "/index.html":
                return (
                    404,
                    "text/plain; charset=utf-8",
                    b"switchboard page not built yet\n",
                )
            return 404, "text/plain; charset=utf-8", b"not found\n"
        try:
            body = candidate.read_bytes()
        except OSError:
            return 404, "text/plain; charset=utf-8", b"not found\n"
        content_type = (
            _CONTENT_TYPES.get(candidate.suffix.lower())
            or mimetypes.guess_type(candidate.name)[0]
            or "application/octet-stream"
        )
        return 200, content_type, body

    def _http_response(self, status, content_type, body, *, head=False):
        from websockets.datastructures import Headers
        from websockets.http11 import Response

        reasons = {200: "OK", 403: "Forbidden", 404: "Not Found",
                   405: "Method Not Allowed"}
        headers = Headers([
            ("Content-Type", content_type),
            ("Content-Length", str(len(body))),
            ("Cache-Control", "no-store"),
            ("X-Content-Type-Options", "nosniff"),
            ("Referrer-Policy", "no-referrer"),
            ("Content-Security-Policy", _CSP),
        ])
        return Response(status, reasons.get(status, ""), headers,
                        b"" if head else body)

    def process_request(self, connection, request):
        """websockets hook: checks first, then HTTP or the upgrade.

        Returning a response refuses the request before the
        WebSocket handshake completes, so no message is ever read
        from a refused connection.
        """
        path = str(getattr(request, "path", "") or "").partition("?")[0]
        refusal = self.check_request(request)
        if refusal is not None:
            logger.warning("refused %s request: bad %s",
                           "websocket" if path == "/ws" else "http", refusal)
            return self._http_response(
                403, "text/plain; charset=utf-8", b"forbidden\n")
        if path == "/ws":
            return None  # checks passed: let the upgrade proceed
        method = str(getattr(request, "method", "GET") or "GET").upper()
        if method not in ("GET", "HEAD"):
            return self._http_response(
                405, "text/plain; charset=utf-8", b"method not allowed\n")
        if path == "/health":
            return self._http_response(
                200, "application/json", self.health_body(),
                head=method == "HEAD")
        status, content_type, body = self.static_file(path)
        return self._http_response(status, content_type, body,
                                   head=method == "HEAD")

    @staticmethod
    def _select_subprotocol(connection, offered):
        # Only ever select our own name back, never the device token
        # the page offered alongside it.
        return "switchboard" if "switchboard" in offered else None

    # -- the one call ---------------------------------------------------------

    def _lanes_frame_data(self):
        loaded = getattr(self.switchboard, "lanes", {}) or {}
        if self.lane_configs is not None:
            return [
                {
                    "id": config.id,
                    "name": config.name,
                    "live": bool(config.live),
                    "enabled": config.id in loaded,
                    "cost_class": config.cost_class,
                    "private_ok": bool(config.private_ok),
                }
                for config in self.lane_configs
            ]
        return [
            {
                "id": lane_id,
                "name": getattr(lane, "name", lane_id),
                "live": bool(getattr(lane, "live", False)),
                "enabled": True,
                "cost_class": getattr(lane, "cost_class", "free"),
                "private_ok": bool(getattr(lane, "private_ok", False)),
            }
            for lane_id, lane in loaded.items()
        ]

    def _tasks_frame_data(self):
        ledger = getattr(self.switchboard, "ledger", None)
        open_tasks = getattr(ledger, "open_tasks", None)
        if not callable(open_tasks):
            return []
        try:
            tasks = open_tasks()
        except Exception:
            return []
        return [
            {
                "id": task.get("id"),
                "lane": task.get("lane"),
                "title": task.get("title"),
                "state": task.get("state"),
            }
            for task in tasks
            if isinstance(task, dict)
        ]

    def _state_frame(self, call):
        return {
            "type": "state",
            "call": call,
            "lanes": self._lanes_frame_data(),
            "tasks": self._tasks_frame_data(),
        }

    def _frames_for_outs(self, outs):
        frames = []
        final_call = "listening"
        for out in outs or []:
            say_id = None
            if getattr(out, "kind", "") == "say":
                self._say_counter += 1
                say_id = self._say_counter
            frame = out_to_frame(out, say_id)
            if frame["type"] == "state" and frame.get("call") == "idle":
                final_call = "idle"
            frames.append(frame)
        return frames, final_call

    async def _run_text(self, client_id, text, early_frames, remember):
        """Handle one utterance in the core; return the full reply.

        Runs as its own task so a dropped connection cannot cancel
        work the core has already taken: the reply is remembered
        under ``client_id`` for the reconnect to replay.
        """
        try:
            outs = await asyncio.to_thread(
                self.switchboard.handle, self.session, text,
                client_id if remember else None)
            frames, final_call = self._frames_for_outs(outs)
        except Exception:
            # Never echo exception text: it may carry paths or keys.
            logger.warning("switchboard core failed handling an utterance")
            frames = [{
                "type": "error",
                "message": "Something went wrong handling that. "
                           "Nothing was sent.",
            }]
            final_call = "listening"
        last = self._state_frame(final_call)
        if final_call == "idle":  # named: goodbye is still to be spoken
            last["action"] = "hang_up"
        reply = [*early_frames, *frames, last]
        encoded = [json.dumps(frame) for frame in reply]
        if remember:
            self._replies[client_id] = (text, encoded)
            self._replies.move_to_end(client_id)
            while len(self._replies) > _REMEMBERED_REPLIES:
                self._replies.popitem(last=False)
        return encoded

    async def _handle_text(self, send, message, voice, call, turn):
        text = message.get("text")
        if not isinstance(text, str) or not text.strip():
            await send({"type": "error", "message": "No text was given."})
            return
        if len(text) > MAX_TEXT_CHARS:
            await send({"type": "error", "message": "That text is too long."})
            return
        client_id = message.get("client_id")
        remember = client_id is not None
        if remember and (
            not isinstance(client_id, str)
            or not client_id
            or len(client_id) > MAX_CLIENT_ID_CHARS
            or any(ch.isspace() or ord(ch) < 32 for ch in client_id)
        ):
            await send({"type": "error", "message": "Bad client_id."})
            return
        if not remember:
            client_id = f"gateway-{uuid.uuid4().hex}"

        if remember and client_id in self._replies:
            known_text, encoded = self._replies[client_id]
            if known_text != text:
                await send({
                    "type": "error",
                    "message": "That client_id was already used for "
                               "different text; nothing was sent.",
                })
                return
            self._replies.move_to_end(client_id)
            for frame in encoded:  # replay: no second task
                await send(frame)
            return

        if remember and client_id in self._inflight:
            known_text, task = self._inflight[client_id]
            if known_text != text:
                await send({
                    "type": "error",
                    "message": "That client_id was already used for "
                               "different text; nothing was sent.",
                })
                return
            for frame in await asyncio.shield(task):
                await send(frame)
            return

        early = [
            {"type": "heard", "text": text, "client_id": client_id},
            {"type": "state", "call": "thinking"},
        ]
        for frame in early:
            await send(frame)
        task = asyncio.ensure_future(
            self._run_text(client_id, text, early, remember))
        if remember:
            self._inflight[client_id] = (text, task)

            def _forget(done, client_id=client_id):
                current = self._inflight.get(client_id)
                if current is not None and current[1] is done:
                    del self._inflight[client_id]

            task.add_done_callback(_forget)
        encoded = await asyncio.shield(task)
        for frame in encoded[len(early):]:
            await send(frame)
        if call is not None and call is voice.call:
            await call.speak_frames(
                [json.loads(frame) for frame in encoded[len(early):]], turn)
            await send(self._state_frame(call.state))
        elif json.loads(encoded[-1]).get("call") == "idle":
            await send(self._state_frame("idle"))  # nothing left to say

    async def _handle_message(self, send, raw, voice, texts):
        if isinstance(raw, (bytes, bytearray)):
            await voice.feed(raw)
            return
        try:
            message = json.loads(raw)
        except (ValueError, TypeError):
            await send({"type": "error", "message": "That was not JSON."})
            return
        if not isinstance(message, dict):
            await send({"type": "error", "message": "That was not a message."})
            return
        kind = message.get("type")
        if kind == "hello":
            # Optional additive field: the client reports headphones,
            # which lifts the echo guard (SB-11).
            voice.headphones = bool(message.get("headphones", False))
            if voice.call is not None:
                voice.call.set_headphones(voice.headphones)
            await send(self._state_frame(voice.state))
        elif kind == "text":
            # Taken now, so that a stop also silences the answers to
            # messages still waiting their turn.
            call, text = voice.call, message.get("text")
            if call is not None and isinstance(text, str):
                route = parse_route(text).kind
                if route in ("stop", "hang_up"):
                    await call.stop_speaking(everything=route == "hang_up")
            texts.put_nowait((message, call, call and call.turn))
        elif kind == "stop":
            # Stop speaking only; the core keeps work and reports.
            if voice.call is not None:
                await voice.call.stop_speaking()
            try:
                outs = await asyncio.to_thread(
                    self.switchboard.handle, self.session, "stop")
                frames, _ = self._frames_for_outs(outs)
            except Exception:
                logger.warning("switchboard core failed handling stop")
                frames = []
            for frame in frames:
                await send(frame)
            await send(self._state_frame(voice.state))
        elif kind == "audio_start":
            await voice.start()
        elif kind == "audio_stop":
            await voice.stop()
            # Named, so the page can tell it from a spoken hang up.
            await send({**self._state_frame("idle"), "action": "audio_stop"})
        elif kind == "tap":
            await self._handle_tap(send, message)
        else:
            await send({
                "type": "error",
                "message": f"Unknown message type: {kind!r}",
            })

    async def _handle_tap(self, send, message):
        """A tap on an approval card: the only way one is accepted.

        The answer carries the address for the page to open, or the
        reason there is none. Nothing is executed here.
        """
        ref, digest = message.get("approval"), message.get("digest")
        store = getattr(self.switchboard, "approvals", None)
        url, reason = None, "That approval is not available."
        if store is not None and type(ref) is int and isinstance(digest, str):
            try:
                url, reason = await asyncio.to_thread(
                    store.accept_by_tap, ref, digest)
            except Exception:
                logger.warning("could not record a tap on an approval")
        await send({"type": "open", "approval": ref, "target": url,
                    "text": reason})

    async def handler(self, connection):
        """Serve the one active call; refuse a second before reading it."""
        if self._active is not None:
            logger.warning("refused websocket request: a call is active")
            await connection.close(code=1013, reason="another call is active")
            return
        self._active = connection
        send_lock = asyncio.Lock()

        async def send(frame):
            payload = (frame if isinstance(frame, (str, bytes))
                       else json.dumps(frame))
            async with send_lock:
                await connection.send(payload)

        voice = _Voice(self, send)

        async def poll_outbox():
            # Push delayed-dispatch failures etc. while connected.
            tick = getattr(self.switchboard, "tick", None)
            if not callable(tick):
                return
            while True:
                await asyncio.sleep(_POLL_SECONDS)
                call = voice.call
                turn = call.turn if call is not None else None
                try:
                    outs = await asyncio.to_thread(tick, self.session)
                except Exception:
                    logger.warning("switchboard core failed on tick")
                    continue
                if outs and call is not None:
                    await call.deliver(outs, turn)
                    await send(self._state_frame(call.state))
                elif outs:
                    frames, final_call = self._frames_for_outs(outs)
                    for frame in frames:
                        await send(frame)
                    await send(self._state_frame(final_call))
                told = [out.data["event_id"] for out in outs
                        if isinstance(out.data, dict) and "event_id" in out.data]
                if told:
                    # A dead connection still takes frames: only its
                    # answer to a ping shows the page received them.
                    await (await connection.ping())
                    try:
                        await asyncio.to_thread(
                            self.switchboard.ledger.mark_spoken, told)
                    except Exception:
                        logger.warning("could not mark news as spoken")

        # Typed messages wait for the core one at a time, in order, but
        # never hold up the microphone or the stop button.
        texts = asyncio.Queue()

        async def handle_texts():
            while (item := await texts.get()) is not None:
                message, call, turn = item
                try:
                    await self._handle_text(send, message, voice, call, turn)
                except Exception:
                    # Fails too if the page has gone, which ends this.
                    logger.warning("could not answer a typed message")
                    await send({"type": "error",
                                "message": "Something went wrong answering that."})

        writer = asyncio.ensure_future(handle_texts())
        poller = asyncio.ensure_future(poll_outbox())
        try:
            await send(self._state_frame("listening"))
            async for raw in connection:
                await self._handle_message(send, raw, voice, texts)
        except Exception:
            # A dropped call is ordinary; the slot frees below and
            # the session (focus, held text, report) is kept.
            logger.info("call connection closed")
        finally:
            # Whatever goes wrong while ending the call, the slot is
            # freed, or every later connection would be refused.
            try:
                poller.cancel()
                try:
                    await voice.stop()
                except Exception:
                    logger.warning("the call did not end cleanly")
                texts.put_nowait(None)
                await asyncio.gather(writer, return_exceptions=True)
            finally:
                if self._active is connection:
                    self._active = None

    # -- lifecycle ------------------------------------------------------------

    async def start(self):
        """Bind loopback and start serving; returns ``self``."""
        if self._server is not None:
            return self
        try:
            import websockets
        except ImportError as exc:
            raise GatewayError(
                "the websockets package is not installed; install "
                "python3-websockets (or pip install websockets) and retry"
            ) from exc
        # Keep the library's own logger silent: its handshake logs
        # can carry request paths, and a path may carry a token.
        ws_logger = logging.getLogger("websockets.gateway")
        ws_logger.handlers = [logging.NullHandler()]
        ws_logger.propagate = False
        ws_logger.setLevel(logging.CRITICAL)
        if self.watcher is not None:
            # Open tasks are checked before work is accepted, but a
            # slow service may not keep the page away for long.
            await asyncio.to_thread(self.watcher.start, WATCHER_WAIT)
        self._server = await websockets.serve(
            self.handler,
            self.host,
            self.port,
            process_request=self.process_request,
            select_subprotocol=self._select_subprotocol,
            max_size=256 * 1024,
            # A phone that changed network frees the one call in about 20 s.
            ping_interval=10,
            ping_timeout=10,
            close_timeout=2,
            logger=ws_logger,
        )
        sockets = getattr(self._server, "sockets", None) or []
        if sockets:
            self._bound_port = sockets[0].getsockname()[1]
        # Work confirmed before a restart but never sent. Only once the
        # port is ours: a second gateway must not send it as well.
        recover = getattr(self.switchboard, "recover", None)
        if callable(recover):
            await asyncio.to_thread(recover, self.session)
        if self._owned_ledger is not None:
            self._housekeeper = asyncio.ensure_future(self._keep_house())
        return self

    async def _keep_house(self):
        """A checked copy of the ledger once a day, and clean-up."""
        while True:
            try:
                summary = await asyncio.to_thread(
                    housekeeping.run_if_due, self._owned_ledger)
                if summary is not None and not summary["ok"]:
                    logger.warning("the daily ledger backup failed")
            except Exception:
                logger.warning("ledger housekeeping failed")
            await asyncio.sleep(_HOUSEKEEPING_SECONDS)

    async def close(self):
        if self._housekeeper is not None:
            self._housekeeper.cancel()
            self._housekeeper = None
        if self._active is not None:
            try:
                await self._active.close(code=1001, reason="gateway stopping")
            except Exception:
                pass
            self._active = None
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None
        if self.watcher is not None:
            await asyncio.to_thread(self.watcher.stop, 5)
        if self._owned_ledger is not None:
            self._owned_ledger.close()
            self._owned_ledger = None

    async def serve_forever(self):
        await self.start()
        try:
            await self._server.wait_closed()
        finally:
            await self.close()

    async def __aenter__(self):
        return await self.start()

    async def __aexit__(self, *exc):
        await self.close()


def build_gateway(
    *,
    token=None,
    environ=None,
    host=DEFAULT_HOST,
    port=DEFAULT_PORT,
    lane_path=None,
    ledger_path=None,
    web_root=None,
    allow_hosts=(),
    allow_origins=(),
    speech=None,
):
    """Build a gateway with lanes from the lane file and a real ledger."""
    from .approvals import ApprovalStore
    from .core import Switchboard
    from .lanes import registry
    from .ledger import Ledger
    from .watcher import Watcher

    if token is None:
        token = token_from_env(environ)
    configs = registry.load_config(lane_path)
    lanes = registry.load_lanes(configs=configs)
    if speech is not None:
        speech.voices = {c.id: c.voice for c in configs if c.voice in VOICES}
    ledger = Ledger(str(ledger_path) if ledger_path is not None
                    else str(_DEFAULT_LEDGER))
    gateway = Gateway(
        Switchboard(ledger, lanes, approvals=ApprovalStore(ledger)),
        token=token,
        host=host,
        port=port,
        web_root=web_root,
        allow_hosts=allow_hosts,
        allow_origins=allow_origins,
        lane_configs=configs,
        speech=speech,
        watcher=Watcher(ledger, lanes),
    )
    gateway._owned_ledger = ledger
    return gateway


def main(argv=None, environ=None):
    """``python3 -m switchboard.gateway``; 0 clean, 2 cannot start."""
    environ = os.environ if environ is None else environ
    parser = argparse.ArgumentParser(
        prog="python3 -m switchboard.gateway",
        description="Switchboard gateway: page, /health and /ws on "
                    "loopback only. The device token comes from the "
                    f"{TOKEN_ENV} environment variable, never an argument.",
    )
    parser.add_argument("--host", default=environ.get("SWITCHBOARD_HOST",
                                                       DEFAULT_HOST),
                        help="loopback bind host (default %(default)s)")
    parser.add_argument("--port", type=int,
                        default=None,
                        help=f"bind port (default {DEFAULT_PORT}, or "
                             "SWITCHBOARD_PORT)")
    parser.add_argument("--lanes", default=environ.get("SWITCHBOARD_LANES"),
                        help="lane file (default config/switchboard-lanes.json)")
    parser.add_argument("--ledger", default=environ.get("SWITCHBOARD_LEDGER"),
                        help="ledger database path")
    parser.add_argument("--web-root", default=None,
                        help="page folder (default switchboard/web)")
    parser.add_argument("--allow-host", action="append", default=[],
                        help="exact extra Host hostname[:port], repeatable "
                             "(or SWITCHBOARD_ALLOWED_HOSTS, comma-separated)")
    parser.add_argument("--allow-origin", action="append", default=[],
                        help="exact extra Origin, repeatable "
                             "(or SWITCHBOARD_ALLOWED_ORIGINS, comma-separated)")
    args = parser.parse_args(argv)

    if args.port is None:
        raw_port = environ.get("SWITCHBOARD_PORT")
        try:
            args.port = int(raw_port) if raw_port else DEFAULT_PORT
        except ValueError:
            print(f"SWITCHBOARD_PORT is not a port number: {raw_port!r}",
                  file=sys.stderr)
            return 2
    allow_hosts = [*args.allow_host,
                   environ.get("SWITCHBOARD_ALLOWED_HOSTS", "")]
    allow_origins = [*args.allow_origin,
                     environ.get("SWITCHBOARD_ALLOWED_ORIGINS", "")]

    logging.basicConfig(level=logging.INFO,
                        format="%(levelname)s %(name)s: %(message)s")
    try:
        gateway = build_gateway(
            environ=environ,
            host=args.host,
            port=args.port,
            lane_path=args.lanes,
            ledger_path=args.ledger,
            web_root=args.web_root,
            allow_hosts=allow_hosts,
            allow_origins=allow_origins,
            speech=speech_from_env(environ),
        )
    except Exception as exc:
        # Configuration errors name the entry at fault; they never
        # contain the token, which is only read from the environment.
        print(f"switchboard gateway: {exc}", file=sys.stderr)
        return 2

    async def run():
        await gateway.start()
        # systemd stops a service with SIGTERM: close the call and ledger.
        asyncio.get_running_loop().add_signal_handler(
            signal.SIGTERM, gateway._server.close)
        print(f"switchboard gateway listening on {gateway.url} "
              "(loopback only)", flush=True)
        try:
            await gateway._server.wait_closed()
        finally:
            await gateway.close()

    try:
        asyncio.run(run())
    except GatewayError as exc:
        print(f"switchboard gateway: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
