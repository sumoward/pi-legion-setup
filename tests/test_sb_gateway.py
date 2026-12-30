"""SB-08 gateway: handshake checks, one call, loopback, idempotent text.

Loopback only, no outside network.  The WebSocket integration tests
need the ``websockets`` package (installed in the build venv, and
per jobs.json in WSL/CI); under a python without it they skip
cleanly and the pure checks below still run.
"""
import asyncio
import http.client
import io
import json
import logging
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path

try:
    import websockets
    from websockets.exceptions import ConnectionClosed, InvalidStatus
except ImportError:  # system python without the package
    websockets = None

from switchboard import gateway as gateway_module
from switchboard.approvals import ApprovalStore
from switchboard.core import Out, Switchboard
from switchboard.gateway import (
    TOKEN_ENV,
    Gateway,
    GatewayError,
    build_gateway,
    ensure_loopback_host,
    main,
    out_to_frame,
    token_from_env,
)
from switchboard.lanes.fake import FakeWorkLane
from switchboard.ledger import Ledger

TOKEN = "test-device-token-0123456789"

# Refusals are logged by category in production; keep test output clean.
logging.getLogger("switchboard.gateway").addHandler(logging.NullHandler())
logging.getLogger("switchboard.gateway").propagate = False


class SpySwitchboard:
    """Counts handle() calls so refusals can prove nothing was read."""

    def __init__(self, inner):
        self.inner = inner
        self.lanes = inner.lanes
        self.ledger = inner.ledger
        self.handled = []

    def handle(self, session, text, client_id=None):
        self.handled.append(text)
        return self.inner.handle(session, text)

    def tick(self, session=None):
        return self.inner.tick(session)


def make_core(tmp):
    ledger = Ledger(str(Path(tmp) / "ledger.db"))
    pi = FakeWorkLane("pi", "Pi")
    # Long dispatch delay: the task is created and confirmed at once,
    # the lane hand-off timer never fires inside a test.
    core = Switchboard(ledger, {"pi": pi}, dispatch_delay=3600)
    return ledger, pi, core


class PureChecksTest(unittest.TestCase):
    """Checks that need no websockets package and no socket."""

    def test_binding_beyond_loopback_is_refused(self):
        for host in ("0.0.0.0", "::", "", "192.168.1.5", "10.0.0.2",
                     "example.com", "gaming-1"):
            with self.assertRaises(GatewayError, msg=host):
                ensure_loopback_host(host)
        for host in ("127.0.0.1", "127.0.0.2", "::1", "[::1]", "localhost"):
            self.assertTrue(ensure_loopback_host(host))

    def test_gateway_constructor_refuses_non_loopback(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger, _pi, core = make_core(tmp)
            try:
                with self.assertRaises(GatewayError):
                    Gateway(core, token=TOKEN, host="0.0.0.0", port=0)
                with self.assertRaises(GatewayError):
                    Gateway(core, token="", port=0)
            finally:
                ledger.close()

    def test_token_comes_from_env_and_unset_refuses(self):
        self.assertEqual(token_from_env({TOKEN_ENV: TOKEN}), TOKEN)
        for environ in ({}, {TOKEN_ENV: ""}, {TOKEN_ENV: "   "}):
            with self.assertRaises(GatewayError) as caught:
                token_from_env(environ)
            self.assertIn(TOKEN_ENV, str(caught.exception))
            self.assertNotIn(TOKEN, str(caught.exception))

    def test_main_without_token_refuses_and_names_the_variable(self):
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            code = main([], environ={})
        self.assertEqual(code, 2)
        self.assertIn(TOKEN_ENV, stderr.getvalue())

    def test_main_refuses_non_loopback_bind(self):
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            code = main(["--host", "0.0.0.0"], environ={TOKEN_ENV: TOKEN})
        self.assertEqual(code, 2)
        self.assertIn("loopback", stderr.getvalue())
        self.assertNotIn(TOKEN, stderr.getvalue())

    def test_health_is_one_line_with_no_private_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger, _pi, core = make_core(tmp)
            try:
                gateway = Gateway(core, token=TOKEN, port=0)
                body = gateway.health_body()
                self.assertEqual(body.count(b"\n"), 1)
                self.assertTrue(json.loads(body)["ok"])
                self.assertNotIn(TOKEN.encode(), body)
                self.assertNotIn(tmp.encode(), body)
            finally:
                ledger.close()

    def test_missing_page_folder_is_a_plain_404(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger, _pi, core = make_core(tmp)
            try:
                gateway = Gateway(core, token=TOKEN, port=0,
                                  web_root=Path(tmp) / "no-such-web")
                status, _ctype, body = gateway.static_file("/")
                self.assertEqual(status, 404)
                self.assertIn(b"not built yet", body)
                self.assertEqual(gateway.static_file("/app.js")[0], 404)
            finally:
                ledger.close()

    def test_static_files_cannot_escape_the_page_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger, _pi, core = make_core(tmp)
            try:
                web = Path(tmp) / "web"
                web.mkdir()
                (web / "index.html").write_text("<h1>Switchboard</h1>")
                (Path(tmp) / "secret.txt").write_text("secret")
                gateway = Gateway(core, token=TOKEN, port=0, web_root=web)
                status, ctype, body = gateway.static_file("/")
                self.assertEqual((status, body), (200, b"<h1>Switchboard</h1>"))
                self.assertIn("text/html", ctype)
                for path in ("/../secret.txt", "/%2e%2e/secret.txt",
                             "/.hidden", "/..\\secret.txt"):
                    self.assertEqual(gateway.static_file(path)[0], 404, path)
            finally:
                ledger.close()

    def test_out_frames_follow_the_contract(self):
        self.assertEqual(
            out_to_frame(Out("say", "Pi, task 1, check", lane="pi"), 7),
            {"type": "say", "id": 7, "lane": "pi", "text": "Pi, task 1, check"})
        self.assertEqual(
            out_to_frame(Out("card", "Approval 3", data={"approval": 3})),
            {"type": "card", "approval": 3, "text": "Approval 3",
             "data": {"approval": 3}})
        self.assertEqual(
            out_to_frame(Out("state", "hang_up", data={"call": "idle"}))["call"],
            "idle")


@unittest.skipUnless(websockets is not None, "websockets package not installed")
class GatewayWireTest(unittest.IsolatedAsyncioTestCase):
    """Real loopback sockets through the websockets library."""

    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ledger, self.pi, core = make_core(self.tmp.name)
        self.spy = SpySwitchboard(core)
        web = Path(self.tmp.name) / "web"
        web.mkdir()
        (web / "index.html").write_text("<h1>Switchboard</h1>")
        (web / "app.js").write_text("/* app */")
        self.gateway = Gateway(self.spy, token=TOKEN, port=0, web_root=web)
        await self.gateway.start()
        self.port = self.gateway.effective_port
        self.origin = f"http://127.0.0.1:{self.port}"
        self.url = f"ws://127.0.0.1:{self.port}/ws"

    async def asyncTearDown(self):
        await self.gateway.close()
        self.ledger.close()
        self.tmp.cleanup()

    def connect(self, **kwargs):
        kwargs.setdefault("origin", self.origin)
        kwargs.setdefault("additional_headers",
                          {"Authorization": f"Bearer {TOKEN}"})
        return websockets.connect(self.url, **kwargs)

    async def recv_until(self, ws, predicate, limit=20):
        frames = []
        for _ in range(limit):
            frame = json.loads(await asyncio.wait_for(ws.recv(), 5))
            frames.append(frame)
            if predicate(frame):
                return frames
        self.fail(f"no matching frame in {frames!r}")

    async def http_get(self, path, headers=None):
        def fetch():
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
            try:
                conn.request("GET", path, headers=headers or {})
                response = conn.getresponse()
                return response.status, dict(response.getheaders()), response.read()
            finally:
                conn.close()
        return await asyncio.to_thread(fetch)

    # -- the contract criteria -------------------------------------------

    async def test_wrong_origin_is_refused_before_any_message(self):
        with self.assertRaises(InvalidStatus) as caught:
            async with self.connect(origin="http://evil.example"):
                pass
        self.assertEqual(caught.exception.response.status_code, 403)
        self.assertEqual(self.spy.handled, [])

    async def test_missing_origin_is_refused(self):
        with self.assertRaises(InvalidStatus) as caught:
            async with websockets.connect(
                    self.url,
                    additional_headers={"Authorization": f"Bearer {TOKEN}"}):
                pass
        self.assertEqual(caught.exception.response.status_code, 403)
        self.assertEqual(self.spy.handled, [])

    async def test_wrong_or_missing_token_is_refused_before_any_message(self):
        for headers in ({"Authorization": "Bearer wrong-token"},
                        {"X-Switchboard-Token": "wrong-token"},
                        {}):
            with self.assertRaises(InvalidStatus) as caught:
                async with self.connect(additional_headers=headers):
                    pass
            self.assertEqual(caught.exception.response.status_code, 403)
        # A right token alongside a wrong one is still refused.
        with self.assertRaises(InvalidStatus):
            async with self.connect(additional_headers={
                    "Authorization": f"Bearer {TOKEN}",
                    "X-Switchboard-Token": "wrong-token"}):
                pass
        self.assertEqual(self.spy.handled, [])
        self.assertEqual(self.ledger.summary()["tasks"], 0)

    async def test_wrong_host_is_refused_before_any_message(self):
        # Raw handshake: a single, wrong Host header (the websockets
        # client always adds its own, so it cannot make this request).
        reader, writer = await asyncio.open_connection("127.0.0.1", self.port)
        try:
            writer.write((
                "GET /ws HTTP/1.1\r\n"
                "Host: evil.example:9999\r\n"
                f"Origin: {self.origin}\r\n"
                f"Authorization: Bearer {TOKEN}\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n"
                "Sec-WebSocket-Version: 13\r\n"
                "\r\n"
            ).encode())
            await writer.drain()
            status_line = await asyncio.wait_for(reader.readline(), 5)
            self.assertIn(b" 403 ", status_line)
        finally:
            writer.close()
            await writer.wait_closed()
        self.assertEqual(self.spy.handled, [])

    async def test_second_call_is_refused_and_first_survives(self):
        async with self.connect() as first:
            await self.recv_until(first, lambda f: f["type"] == "state")
            async with self.connect() as second:
                with self.assertRaises(ConnectionClosed) as caught:
                    await asyncio.wait_for(second.recv(), 5)
                self.assertEqual(caught.exception.rcvd.code, 1013)
            await first.send(json.dumps({"type": "hello"}))
            frames = await self.recv_until(first, lambda f: f["type"] == "state")
            self.assertEqual(frames[-1]["call"], "listening")
        # The slot frees when the call ends: reconnecting works.
        async with self.connect() as third:
            frames = await self.recv_until(third, lambda f: f["type"] == "state")
            self.assertEqual(frames[-1]["call"], "listening")

    async def test_reconnect_same_client_id_makes_no_second_task(self):
        message = {"type": "text", "text": "Pi, check the build",
                   "client_id": "phone-1"}
        async with self.connect() as ws:
            await self.recv_until(ws, lambda f: f["type"] == "state")
            await ws.send(json.dumps(message))
            frames = await self.recv_until(
                ws, lambda f: f["type"] == "state" and f["call"] == "listening")
            say = [f for f in frames if f["type"] == "say"]
            self.assertEqual(len(say), 1)
            self.assertIn("task 1", say[0]["text"])
        self.assertEqual(self.ledger.summary()["tasks"], 1)
        handled_once = list(self.spy.handled)

        async with self.connect() as ws:
            await self.recv_until(ws, lambda f: f["type"] == "state")
            await ws.send(json.dumps(message))  # exact resend after reconnect
            frames = await self.recv_until(
                ws, lambda f: f["type"] == "state" and f["call"] == "listening")
            replayed = [f for f in frames if f["type"] == "say"]
            self.assertEqual(replayed, say)  # same reply, same say id
        self.assertEqual(self.ledger.summary()["tasks"], 1)
        self.assertEqual(self.spy.handled, handled_once)  # core not re-run

    async def test_same_client_id_with_different_text_dispatches_nothing(self):
        async with self.connect() as ws:
            await self.recv_until(ws, lambda f: f["type"] == "state")
            await ws.send(json.dumps(
                {"type": "text", "text": "Pi, check the build",
                 "client_id": "phone-2"}))
            await self.recv_until(
                ws, lambda f: f["type"] == "state" and f["call"] == "listening")
            await ws.send(json.dumps(
                {"type": "text", "text": "Pi, delete everything",
                 "client_id": "phone-2"}))
            frames = await self.recv_until(ws, lambda f: f["type"] == "error")
            self.assertIn("client_id", frames[-1]["message"])
        self.assertEqual(self.ledger.summary()["tasks"], 1)

    # -- protocol and HTTP -------------------------------------------------

    async def test_hello_text_stop_and_bad_frames(self):
        async with self.connect() as ws:
            initial = await self.recv_until(ws, lambda f: f["type"] == "state")
            self.assertEqual(initial[-1]["call"], "listening")
            self.assertEqual([lane["id"] for lane in initial[-1]["lanes"]],
                             ["pi"])

            await ws.send(json.dumps({"type": "text", "text": "status",
                                      "client_id": "phone-3"}))
            frames = await self.recv_until(
                ws, lambda f: f["type"] == "state" and f["call"] == "listening")
            types = [f["type"] for f in frames]
            self.assertEqual(types[0], "heard")
            self.assertIn("thinking", [f.get("call") for f in frames])
            self.assertIn("say", types)

            await ws.send(json.dumps({"type": "stop"}))
            frames = await self.recv_until(
                ws, lambda f: f["type"] == "state" and f["call"] == "listening")
            self.assertTrue(frames)

            for raw, note in (("not json", "JSON"),
                              (json.dumps({"type": "audio_start"}), "Audio"),
                              (json.dumps({"type": "mystery"}), "Unknown")):
                await ws.send(raw)
                frames = await self.recv_until(ws, lambda f: f["type"] == "error")
                self.assertIn(note, frames[-1]["message"])
            await ws.send(b"\x00\x01")  # binary audio: refused, not stored
            frames = await self.recv_until(ws, lambda f: f["type"] == "error")
            self.assertIn("Audio", frames[-1]["message"])

    async def test_browser_subprotocol_token_is_accepted_not_echoed(self):
        async with websockets.connect(
                self.url, origin=self.origin,
                subprotocols=["switchboard", TOKEN]) as ws:
            self.assertEqual(ws.subprotocol, "switchboard")
            await self.recv_until(ws, lambda f: f["type"] == "state")
        with self.assertRaises(InvalidStatus):
            async with websockets.connect(
                    self.url, origin=self.origin,
                    subprotocols=["switchboard", "wrong-token"]):
                pass

    async def test_health_and_page_over_http(self):
        status, _headers, body = await self.http_get("/health")
        self.assertEqual(status, 200)
        self.assertEqual(body.count(b"\n"), 1)
        self.assertNotIn(TOKEN.encode(), body)

        status, headers, body = await self.http_get("/")
        self.assertEqual((status, body), (200, b"<h1>Switchboard</h1>"))
        self.assertIn("text/html", headers["Content-Type"])
        status, headers, _body = await self.http_get("/app.js")
        self.assertEqual(status, 200)
        self.assertIn("javascript", headers["Content-Type"])

        status, _headers, _body = await self.http_get("/../secret.txt")
        self.assertEqual(status, 404)
        status, _headers, _body = await self.http_get(
            "/health", headers={"Host": "evil.example"})
        self.assertEqual(status, 403)
        status, _headers, _body = await self.http_get(
            "/health", headers={"Origin": "http://evil.example"})
        self.assertEqual(status, 403)


    async def test_only_a_tap_accepts_and_only_once(self):
        target = "https://github.com/some/repo/pull/7"
        store = ApprovalStore(self.ledger)
        self.spy.approvals = self.spy.inner.approvals = store
        task = self.ledger.create_task("c", "pi", "merge it")
        card = store.request(task["id"], "merge", target)
        async with self.connect() as ws:
            for words in ("accept approval 1", "approve 1", "yes"):
                await ws.send(json.dumps({"type": "text", "text": words}))
                await self.recv_until(ws, lambda f: f["type"] == "heard")
                await self.recv_until(
                    ws, lambda f: f["type"] == "state" and "tasks" in f)
            self.assertEqual(store.get(1)["state"], "pending")

            async def tap(**kwargs):
                await ws.send(json.dumps({"type": "tap", **kwargs}))
                return (await self.recv_until(
                    ws, lambda f: f["type"] == "open"))[-1]

            for bad in ({}, {"approval": 1}, {"approval": "1", "digest": "x"},
                        {"approval": True, "digest": card["digest"]},
                        {"approval": 99, "digest": card["digest"]}):
                self.assertIsNone((await tap(**bad))["target"])
            self.assertEqual(store.get(1)["state"], "pending")
            good = {"approval": 1, "digest": card["digest"]}
            self.assertEqual((await tap(**good))["target"], target)
            second = await tap(**good)
            self.assertIsNone(second["target"])
            self.assertIn("already been used", second["text"])
        self.assertEqual(store.get(1)["decided_by"], "tap")
        self.assertEqual(self.pi.dispatch_calls, [])

    async def test_hang_up_ends_with_an_unnamed_idle(self):
        # The page switches the microphone off at that frame only.
        async with self.connect() as ws:
            await ws.send(json.dumps({"type": "text", "text": "hang up"}))
            frames = await self.recv_until(
                ws, lambda f: f.get("call") == "idle" and "action" not in f)
            self.assertIn("Goodbye.", [f.get("text") for f in frames])
            await ws.send(json.dumps({"type": "audio_stop"}))
            frame = json.loads(await asyncio.wait_for(ws.recv(), 5))
            self.assertEqual(frame["action"], "audio_stop")

    async def test_news_is_marked_spoken_only_once_sent(self):
        task = self.ledger.create_task("c", "pi", "build it")
        self.ledger.add_event(task["id"], "failure", "it broke")
        async with self.connect() as ws:
            await self.recv_until(
                ws, lambda f: "it broke" in (f.get("text") or ""))
            for _ in range(50):
                if not self.ledger.pending_events():
                    break
                await asyncio.sleep(0.05)
        self.assertEqual(self.ledger.pending_events(), [])

    async def test_news_sent_to_a_dead_connection_is_kept(self):
        task = self.ledger.create_task("c", "pi", "build it")
        async with self.connect() as ws:
            await asyncio.wait_for(ws.recv(), 5)
            ws.transport.pause_reading()   # the phone has gone
            self.ledger.add_event(task["id"], "failure", "it broke")
            await asyncio.sleep(3 * gateway_module._POLL_SECONDS)
            self.assertIn("it broke", [
                e["summary"] for e in self.ledger.pending_events()])
            ws.transport.abort()

    async def test_the_real_gateway_has_the_watcher_and_approvals(self):
        gateway = build_gateway(token=TOKEN, port=0,
                                ledger_path=Path(self.tmp.name) / "real.db")
        self.assertIsNotNone(gateway.switchboard.approvals)
        await gateway.start()
        thread = gateway.watcher._thread
        self.assertTrue(thread.is_alive())
        await gateway.close()
        self.assertFalse(thread.is_alive())


if __name__ == "__main__":
    unittest.main()
