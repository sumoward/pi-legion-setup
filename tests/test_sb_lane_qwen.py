"""SB-13: Qwen talk lane against a loopback SSE fake.

No real network beyond loopback fakes: an http.server.ThreadingHTTPServer
on 127.0.0.1:0 scripts the chat endpoint (slow SSE stream, 429, busy
error payload) and records requests and disconnects.  Stdlib unittest.
"""

import json
import threading
import time
import unittest
import unittest.mock
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from switchboard.lanes.base import Health, Lane, LaneError
from switchboard.lanes.local_chat import (
    BUSY_MESSAGE,
    MAX_TURNS,
    SYSTEM_PROMPT,
    LocalChatLane,
)

# Pieces the scripted server streams, with a pause between them.
CHUNKS = [f"word{i} " for i in range(40)]
CHUNK_DELAY = 0.01


class _SSEHandler(BaseHTTPRequestHandler):
    """Scripted OpenAI-style chat endpoint."""

    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # keep test output quiet
        pass

    def do_POST(self):  # noqa: N802 - http.server naming
        server = self.server
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length)
        try:
            server.requests.append(json.loads(body))
        except json.JSONDecodeError:
            server.requests.append({"raw": body.decode("utf-8", "replace")})
        server.requested_paths.append(self.path)

        mode = server.mode
        if mode == "busy429":
            payload = json.dumps(
                {"error": {"message": "engine busy: too many requests"}}
            ).encode("utf-8")
            self.send_response(429)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        if mode == "busybody":
            payload = json.dumps(
                {"error": {"message": "the engine is busy right now"}}
            ).encode("utf-8")
            self.send_response(500)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return

        if mode == "thinking":
            server.abort.wait(10)

        # Stream SSE chunks slowly; record if the client disconnects.
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        for piece in server.chunks:
            if server.abort.is_set():
                break
            data = b"data: " + json.dumps(
                {"choices": [{"delta": {"content": piece}}]}
            ).encode("utf-8") + b"\n\n"
            frame = (hex(len(data))[2:].encode("ascii") + b"\r\n" + data + b"\r\n")
            try:
                self.wfile.write(frame)
                self.wfile.flush()
            except OSError:
                server.aborted.set()
                return
            time.sleep(server.chunk_delay)
        if mode == "quiet":
            server.abort.wait(10)
        try:
            if mode != "cutoff":
                done = b"data: [DONE]\n\n"
                self.wfile.write(b"%x\r\n%s\r\n" % (len(done), done))
            tail = b"0\r\n\r\n"
            self.wfile.write(tail)
            self.wfile.flush()
        except OSError:
            server.aborted.set()


class _ServerFixture(unittest.TestCase):
    mode = "stream"
    chunks = None

    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _SSEHandler)
        self.server.requests = []
        self.server.requested_paths = []
        self.server.chunks = CHUNKS if self.chunks is None else self.chunks
        self.server.chunk_delay = CHUNK_DELAY
        self.server.mode = self.mode
        self.server.abort = threading.Event()
        self.server.aborted = threading.Event()
        self.thread = threading.Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": 0.01},
            daemon=True,
        )
        self.thread.start()
        host, port = self.server.server_address
        self.url = f"http://{host}:{port}/v1"
        self.addCleanup(self.shutdown)

    def shutdown(self):
        self.server.shutdown()
        self.thread.join(timeout=5)
        self.server.server_close()

    def lane(self, **kwargs):
        kwargs.setdefault("url", self.url)
        kwargs.setdefault("model", "qwen4")
        return LocalChatLane(id="qwen", name="Qwen", **kwargs)

    def wait_aborted(self, timeout=5.0):
        return self.server.aborted.wait(timeout)


class StreamTest(_ServerFixture):
    def test_converse_streams_pieces_from_sse(self):
        lane = self.lane()
        pieces = list(lane.converse("session-a", "hello there"))
        self.assertEqual("".join(pieces), "".join(CHUNKS))
        self.assertEqual(len(self.server.requests), 1)
        body = self.server.requests[0]
        self.assertEqual(body["model"], "qwen4")
        self.assertTrue(body["stream"])
        self.assertEqual(self.server.requested_paths[0], "/v1/chat/completions")

    def test_system_prompt_and_history_sent(self):
        lane = self.lane()
        list(lane.converse("session-b", "first message"))
        list(lane.converse("session-b", "second message"))
        first, second = self.server.requests
        messages = second["messages"]
        self.assertEqual(messages[0]["role"], "system")
        self.assertIn("short spoken sentences", messages[0]["content"].lower())
        # The second request carries the first turn (user + assistant).
        self.assertEqual(
            [m["content"] for m in messages[1:]],
            ["first message", "".join(CHUNKS), "second message"],
        )

    def test_history_capped_at_twenty_turns(self):
        # One quick piece per reply; the cap is about message count,
        # not stream length.
        self.server.chunks = ["ok "]
        self.server.chunk_delay = 0.0
        lane = self.lane()
        for i in range(MAX_TURNS + 5):
            pieces = list(lane.converse("session-c", f"turn {i}"))
            self.assertTrue(pieces)  # stream completes
        body = self.server.requests[-1]
        messages = body["messages"]
        # system + the last 20 turns: 20 user messages plus the 19
        # completed assistant replies; turn 24's reply is still pending.
        self.assertEqual(len(messages), 1 + 2 * MAX_TURNS - 1)
        self.assertEqual(messages[0]["role"], "system")
        self.assertEqual(messages[1]["role"], "user")
        self.assertEqual(messages[1]["content"], "turn 5")  # turns 0-4 dropped
        self.assertEqual(messages[-1]["content"], f"turn {MAX_TURNS + 4}")
        user_turns = [m["content"] for m in messages if m["role"] == "user"]
        self.assertEqual(len(user_turns), MAX_TURNS)
        self.assertEqual(user_turns[-1], f"turn {MAX_TURNS + 4}")

    def test_sessions_keep_separate_history(self):
        self.server.chunks = ["ok "]
        self.server.chunk_delay = 0.0
        lane = self.lane()
        list(lane.converse("s1", "alpha"))
        list(lane.converse("s2", "beta"))
        first, second = self.server.requests
        self.assertEqual([m["content"] for m in first["messages"][1:]], ["alpha"])
        self.assertEqual([m["content"] for m in second["messages"][1:]], ["beta"])


class InterruptTest(_ServerFixture):
    def test_interrupt_mid_stream_closes_the_request(self):
        lane = self.lane()
        session = "session-i"
        iterator = lane.converse(session, "stop me")
        got = [next(iterator)]
        # Keep the stream alive server-side while we interrupt.
        lane.interrupt(session)
        remaining = list(iterator)
        self.assertEqual(remaining, [])  # the iterator ends at once
        # The server saw the connection close mid-stream.
        self.assertTrue(
            self.wait_aborted(),
            "the fake server never saw the client disconnect",
        )
        # Only the pieces read before the interrupt were delivered.
        self.assertEqual("".join(got), CHUNKS[0])

    def test_interrupt_before_reading_still_closes(self):
        lane = self.lane()
        session = "session-j"
        iterator = lane.converse(session, "never read")
        time.sleep(CHUNK_DELAY * 4)  # let the server stream a couple
        lane.interrupt(session)
        self.assertEqual(list(iterator), [])
        self.assertTrue(self.wait_aborted())


    def test_interrupt_while_the_model_is_quiet_returns_at_once(self):
        self.server.mode = "quiet"
        self.server.chunks = ["one "]
        self.addCleanup(self.server.abort.set)
        lane = self.lane()
        iterator = lane.converse("session-q", "think hard")
        self.assertEqual(next(iterator), "one ")
        rest = []
        reader = threading.Thread(target=lambda: rest.append(list(iterator)))
        reader.start()
        time.sleep(0.2)  # let the reader block waiting for more
        started = time.monotonic()
        lane.interrupt("session-q")
        reader.join(timeout=5)
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(rest, [[]])

    def test_interrupt_before_the_model_answers_returns_at_once(self):
        self.server.mode = "thinking"
        self.addCleanup(self.server.abort.set)
        lane = self.lane()
        rest = []
        talk = threading.Thread(
            target=lambda: rest.append(list(lane.converse("session-t", "first"))))
        talk.start()
        deadline = time.monotonic() + 5
        while not self.server.requests and time.monotonic() < deadline:
            time.sleep(0.01)
        started = time.monotonic()
        lane.interrupt("session-t")
        talk.join(timeout=5)
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(rest, [[]])
        # The abandoned question is not put to the model again.
        self.server.mode = "stream"
        list(lane.converse("session-t", "second"))
        self.assertEqual([m["content"] for m in self.server.requests[-1]["messages"][1:]],
                         ["second"])

    def test_a_reply_that_is_cut_off_is_not_a_finished_one(self):
        self.server.mode = "cutoff"
        with self.assertRaises(LaneError):
            list(self.lane().converse("session-k", "hello"))

    def test_proxy_settings_are_ignored(self):
        with unittest.mock.patch.dict(
                "os.environ", {"http_proxy": "http://127.0.0.1:1", "no_proxy": ""}):
            self.assertTrue(list(self.lane().converse("session-p", "hello")))


class BusyTest(_ServerFixture):
    mode = "busy429"

    def test_http_429_says_the_local_model_is_busy(self):
        lane = self.lane()
        with self.assertRaises(LaneError) as caught:
            lane.converse("session-busy", "are you busy?")
        self.assertIn(BUSY_MESSAGE, str(caught.exception))

    def test_busy_engine_error_payload_says_the_local_model_is_busy(self):
        self.server.mode = "busybody"
        lane = self.lane()
        with self.assertRaises(LaneError) as caught:
            lane.converse("session-busy2", "are you busy?")
        self.assertIn(BUSY_MESSAGE, str(caught.exception))


class LoopbackTest(unittest.TestCase):
    def test_non_loopback_url_is_refused_without_network(self):
        for url in (
            "http://example.com/v1",
            "http://192.168.1.5:8080/v1",
            "https://qwen.internal:8080/v1",
            "ftp://127.0.0.1:8080/v1",
        ):
            lane = LocalChatLane(id="qwen", name="Qwen", url=url, model="qwen4")
            health = lane.health()
            self.assertFalse(health.ok, url)
            self.assertIn("loopback", health.detail)
            with self.assertRaises(LaneError) as caught:
                lane.converse("session-x", "hello")
            self.assertIn("loopback", str(caught.exception))

    def test_loopback_forms_are_accepted(self):
        for host in ("127.0.0.1", "[::1]", "localhost"):
            lane = LocalChatLane(
                id="qwen", name="Qwen", url=f"http://{host}:8080/v1", model="qwen4"
            )
            self.assertTrue(lane.health().ok, host)

    def test_missing_url_is_unhealthy_not_a_crash(self):
        lane = LocalChatLane(id="qwen", name="Qwen", url=None, model="qwen4")
        health = lane.health()
        self.assertFalse(health.ok)
        with self.assertRaises(LaneError):
            lane.converse("session-y", "hello")

    def test_health_never_raises_even_with_broken_url(self):
        lane = LocalChatLane(id="qwen", name="Qwen", url="http://", model="qwen4")
        self.assertIsInstance(lane.health(), Health)


class LaneShapeTest(unittest.TestCase):
    def test_is_a_live_free_private_lane(self):
        lane = LocalChatLane(
            id="qwen", name="Qwen", url="http://127.0.0.1:8080/v1", model="qwen4"
        )
        self.assertIsInstance(lane, Lane)
        self.assertTrue(lane.live)
        self.assertEqual(lane.cost_class, "free")
        self.assertTrue(lane.private_ok)

    def test_dispatch_refused_and_poll_unknown(self):
        lane = LocalChatLane(
            id="qwen", name="Qwen", url="http://127.0.0.1:8080/v1", model="qwen4"
        )
        with self.assertRaises(LaneError):
            lane.dispatch({"client_id": "c1"})
        events = lane.poll("anything")
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].kind, "unknown")
        self.assertFalse(lane.cancel("anything"))

    def test_registry_selects_local_chat_lane(self):
        from switchboard.lanes import registry

        config = registry.LaneConfig(
            id="qwen",
            name="Qwen",
            adapter="local_chat",
            url="http://127.0.0.1:8080/v1",
            voice="qwen",
            live=True,
            cost_class="free",
            private_ok=True,
            enabled=True,
            extra={"model": "qwen4"},
            raw={"id": "qwen", "adapter": "local_chat", "model": "qwen4"},
        )
        lane = registry.load_lanes(configs=[config])["qwen"]
        self.assertIsInstance(lane, LocalChatLane)
        self.assertEqual(lane.model, "qwen4")
        self.assertEqual(lane.url, "http://127.0.0.1:8080/v1")


if __name__ == "__main__":
    unittest.main()
