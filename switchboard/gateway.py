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
SB-11 joins the call loop (``switchboard/call.py``): with a speech
engine configured (``Gateway(..., speech=...)``) the mic direction
feeds the call, speech start while speaking stops the sound at once,
and while speaking and for 300 ms after only stop words act unless
the client reports headphones (``hello {headphones: true}``).  A lost
engine falls back to typing with a plain message.  Without an engine,
``audio_start``/``audio_stop`` are still answered "not available
yet"; binary upload frames are refused either way and are never
stored.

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

from .call import Call
import hmac
import ipaddress
import json
import logging
import mimetypes
import os
import sys
import uuid
from collections import OrderedDict
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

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
    """Adapts an SB-10 speak stream to the call's sink interface.

    ``speak(id, text, lane)`` awaits until the engine's ``done``
    frame for that id; ``cancel(id)`` stops it at once.  A stream
    that gives up fails every pending sentence, so the call loop
    falls back to typing with the engine's plain message.
    """

    def __init__(self, engine):
        self._stream = engine.speak()
        self._pending = {}  # id -> asyncio.Future
        self._stream.on_done = self._finished
        self._stream.on_error = self._failed
        self._task = asyncio.ensure_future(self._stream.run())
        self._task.add_done_callback(self._run_over)

    def _finished(self, id):
        future = self._pending.pop(id, None)
        if future is not None and not future.done():
            future.set_result(None)

    def _failed(self, id, message):
        future = self._pending.pop(id, None)
        if future is not None and not future.done():
            future.set_exception(RuntimeError(str(message)))

    def _run_over(self, task):
        # The stream ended (gave up or cancelled): fail whoever waits.
        if not task.cancelled() and task.exception() is not None:
            error = task.exception()
        else:
            error = RuntimeError("the speech engine stream ended")
        pending, self._pending = self._pending, {}
        for future in pending.values():
            if not future.done():
                future.set_exception(error)

    async def speak(self, id, text, lane=None):
        future = asyncio.get_running_loop().create_future()
        self._pending[id] = future
        await self._stream.speak(id, text, lane)
        await future

    async def cancel(self, id):
        future = self._pending.pop(id, None)
        await self._stream.cancel(id)
        if future is not None and not future.done():
            future.set_result(None)

    async def close(self):
        self._task.cancel()
        await asyncio.gather(self._task, return_exceptions=True)
        leftover, self._pending = self._pending, {}
        for future in leftover.values():  # fail anything still waiting
            if not future.done():
                future.set_exception(
                    RuntimeError("the speech engine stream ended"))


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
        self._server = None
        self._bound_port = None
        self._active = None          # the one connected call, if any
        self._say_counter = 0
        self._replies = OrderedDict()   # client_id -> (text, [frame json])
        self._inflight = {}             # client_id -> (text, asyncio.Task)
        self._owned_ledger = None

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
                self.switchboard.handle, self.session, text)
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
        reply = [*early_frames, *frames, self._state_frame(final_call)]
        encoded = [json.dumps(frame) for frame in reply]
        if remember:
            self._replies[client_id] = (text, encoded)
            self._replies.move_to_end(client_id)
            while len(self._replies) > _REMEMBERED_REPLIES:
                self._replies.popitem(last=False)
        return encoded

    async def _handle_text(self, send, message):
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

    async def _handle_message(self, send, raw, call=None):
        if isinstance(raw, (bytes, bytearray)):
            await send({
                "type": "error",
                "message": "Audio is not available yet; please type.",
            })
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
            if call is not None:
                call.set_headphones(bool(message.get("headphones", False)))
            await send(self._state_frame("listening"))
        elif kind == "text":
            await self._handle_text(send, message)
        elif kind == "stop":
            # Stop speaking only; the core keeps work and reports.
            if call is not None:
                await call.stop_speaking()
            try:
                outs = await asyncio.to_thread(
                    self.switchboard.handle, self.session, "stop")
                frames, _ = self._frames_for_outs(outs)
            except Exception:
                logger.warning("switchboard core failed handling stop")
                frames = []
            for frame in frames:
                await send(frame)
            await send(self._state_frame("listening"))
        elif kind in ("audio_start", "audio_stop"):
            if self.speech is not None:
                # The engine's /listen is the mic; acknowledge the
                # state and let the call loop drive from there.
                await send(self._state_frame("listening"))
            else:
                await send({
                    "type": "error",
                    "message": "Audio is not available yet; please type.",
                })
        else:
            await send({
                "type": "error",
                "message": f"Unknown message type: {kind!r}",
            })

    async def handler(self, connection):
        """Serve the one active call; refuse a second before reading it."""
        if self._active is not None:
            logger.warning("refused websocket request: a call is active")
            await connection.close(code=1013, reason="another call is active")
            return
        self._active = connection
        send_lock = asyncio.Lock()

        async def send(frame):
            payload = frame if isinstance(frame, str) else json.dumps(frame)
            async with send_lock:
                await connection.send(payload)

        async def poll_outbox():
            # Push delayed-dispatch failures etc. while connected.
            tick = getattr(self.switchboard, "tick", None)
            if not callable(tick):
                return
            while True:
                await asyncio.sleep(_POLL_SECONDS)
                try:
                    outs = await asyncio.to_thread(tick, self.session)
                except Exception:
                    logger.warning("switchboard core failed on tick")
                    continue
                if outs:
                    frames, final_call = self._frames_for_outs(outs)
                    for frame in frames:
                        await send(frame)
                    await send(self._state_frame(final_call))

        poller = asyncio.ensure_future(poll_outbox())
        sink = (EngineSpeakSink(self.speech)
                if self.speech is not None else None)
        call = Call(self.switchboard, session=self.session,
                    speak_sink=sink, emit=send)
        if self.speech is not None:
            call.attach_listen(self.speech.listen())
        try:
            await send(self._state_frame("listening"))
            async for raw in connection:
                await self._handle_message(send, raw, call)
        except Exception:
            # A dropped call is ordinary; the slot frees below and
            # the session (focus, held text, report) is kept.
            logger.info("call connection closed")
        finally:
            poller.cancel()
            await call.close()
            if sink is not None:
                await sink.close()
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
        self._server = await websockets.serve(
            self.handler,
            self.host,
            self.port,
            process_request=self.process_request,
            select_subprotocol=self._select_subprotocol,
            max_size=256 * 1024,
            logger=ws_logger,
        )
        sockets = getattr(self._server, "sockets", None) or []
        if sockets:
            self._bound_port = sockets[0].getsockname()[1]
        return self

    async def close(self):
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
    from .core import Switchboard
    from .lanes import registry
    from .ledger import Ledger

    if token is None:
        token = token_from_env(environ)
    configs = registry.load_config(lane_path)
    lanes = registry.load_lanes(configs=configs)
    ledger = Ledger(str(ledger_path) if ledger_path is not None
                    else str(_DEFAULT_LEDGER))
    gateway = Gateway(
        Switchboard(ledger, lanes),
        token=token,
        host=host,
        port=port,
        web_root=web_root,
        allow_hosts=allow_hosts,
        allow_origins=allow_origins,
        lane_configs=configs,
        speech=speech,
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
        )
    except Exception as exc:
        # Configuration errors name the entry at fault; they never
        # contain the token, which is only read from the environment.
        print(f"switchboard gateway: {exc}", file=sys.stderr)
        return 2

    async def run():
        await gateway.start()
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
