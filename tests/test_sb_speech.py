"""SB-10 speech engine client: fakes only, no network, no websockets.

Fake rules (the two killed attempts broke these):

- JSON frames are handed over as strings from ``json.dumps``, never dicts.
- Every fake ``recv`` blocks on an ``asyncio.Queue`` and then awaits
  ``asyncio.sleep(0)``, so no fake can spin a busy loop.
- The reconnect-limit fake gives a good frame to the FIRST connection
  only; a fake that gives every new connection a good frame resets the
  drop count forever and never reaches the limit.
- Reconnect waits are injected and recorded, tiny, so the bounded
  reconnect test completes fast.
"""

import asyncio
import json
import logging
import time
import unittest

from switchboard.speech.pi_speech import (
    CONNECT_FAILED_MESSAGE,
    GAVE_UP_MESSAGE,
    NOT_READY_MESSAGE,
    PiSpeech,
    SpeechError,
)

TOKEN = "secret-speech-token-9f3a1c"

# The reconnect tests deliberately drop connections; keep the
# "giving up" warnings out of the test output (the token test lifts
# the level again while it captures).
logging.getLogger("switchboard.speech").setLevel(logging.ERROR)


async def wait_connected(stream):
    """Let the run task reach its first recv before the test sends."""
    for _ in range(200):
        if stream.ws is not None:
            return
        await asyncio.sleep(0)
    raise AssertionError("stream never connected")


async def finish(task):
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


def frame(obj):
    """A JSON frame as a string, per the fake rules."""
    return json.dumps(obj)


def chunk(id_text, pcm):
    """One binary chunk: 1 byte id length, id, PCM16LE bytes."""
    id_bytes = id_text.encode("utf-8")
    return bytes([len(id_bytes)]) + id_bytes + pcm


class FakeConn:
    """A fake WebSocket: frames arrive from an inbox queue."""

    def __init__(self):
        self.inbox = asyncio.Queue()
        self.sent = []
        self.closed = False

    async def recv(self):
        item = await self.inbox.get()
        await asyncio.sleep(0)
        if isinstance(item, BaseException):
            raise item
        return item

    async def send(self, data):
        self.sent.append(data)
        await asyncio.sleep(0)

    async def close(self):
        self.closed = True
        await asyncio.sleep(0)

    # test helpers
    async def push(self, item):
        await self.inbox.put(item)

    def drop(self):
        """End this connection with a plain failure."""
        self.inbox.put_nowait(OSError("connection dropped"))


class FakeSpeech:
    """Builds a PiSpeech whose connect hands out scripted FakeConns."""

    def __init__(self, conns, **kwargs):
        self.conns = list(conns)
        self.connects = []
        self.sleeps = []
        kwargs.setdefault("max_reconnects", 3)
        kwargs.setdefault("backoff_base", 0.001)
        kwargs.setdefault("backoff_cap", 0.01)
        self.engine = PiSpeech(
            "http://127.0.0.1:9/",
            connect=self._connect,
            sleep=self._sleep,
            http_get=self._http_get,
            **kwargs,
        )

    async def _connect(self, url):
        self.connects.append(url)
        await asyncio.sleep(0)
        if not self.conns:
            raise OSError("no more scripted connections")
        return self.conns.pop(0)

    async def _sleep(self, seconds):
        self.sleeps.append(seconds)
        await asyncio.sleep(0)

    async def _http_get(self, url, token):
        await asyncio.sleep(0)
        if not self.conns:
            raise OSError("no scripted health reply")
        item = self.conns.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


class ListenTest(unittest.IsolatedAsyncioTestCase):
    async def test_start_end_final_are_delivered(self):
        conn = FakeConn()
        fake = FakeSpeech([conn])
        events = []
        stream = fake.engine.listen(
            on_start=lambda: events.append("start"),
            on_end=lambda: events.append("end"),
            on_final=lambda text, ms: events.append(("final", text, ms)),
        )
        task = asyncio.create_task(stream.run())
        await conn.push(frame({"type": "speech_start"}))
        await conn.push(frame({"type": "speech_end"}))
        await conn.push(frame({"type": "final", "text": "hello there", "ms": 1200}))
        await asyncio.sleep(0.01)
        self.assertEqual(
            events,
            ["start", "end", ("final", "hello there", 1200)],
        )
        await finish(task)
        self.assertTrue(conn.closed)


class SpeakTest(unittest.IsolatedAsyncioTestCase):
    async def test_speak_frame_carries_text_and_voice_per_lane(self):
        conn = FakeConn()
        fake = FakeSpeech([conn], voices={"claude": "voice-claude"})
        stream = fake.engine.speak()
        task = asyncio.create_task(stream.run())
        await wait_connected(stream)
        await stream.speak("id-1", "first half", lane="claude")
        await stream.speak("id-2", "second half", lane="paul")  # unmapped
        await stream.speak("id-3", "no lane")
        await asyncio.sleep(0.01)
        self.assertEqual(
            [json.loads(s) for s in conn.sent],
            [
                {"type": "speak", "id": "id-1", "text": "first half", "voice": "voice-claude"},
                {"type": "speak", "id": "id-2", "text": "second half"},
                {"type": "speak", "id": "id-3", "text": "no lane"},
            ],
        )
        await finish(task)

    async def test_binary_chunks_are_parsed_per_id(self):
        conn = FakeConn()
        fake = FakeSpeech([conn])
        audio = []
        stream = fake.engine.speak(on_audio=lambda id_, pcm: audio.append((id_, pcm)))
        task = asyncio.create_task(stream.run())
        await conn.push(frame({"type": "start", "id": "a"}))
        await conn.push(chunk("a", b"\x01\x00\x02\x00"))
        await conn.push(frame({"type": "done", "id": "a"}))
        await conn.push(chunk("bb", b"\x03\x00"))
        await conn.push(frame({"type": "done", "id": "bb"}))
        await asyncio.sleep(0.01)
        self.assertEqual(
            audio,
            [("a", b"\x01\x00\x02\x00"), ("bb", b"\x03\x00")],
        )
        await finish(task)

    async def test_cancel_stops_that_id_only(self):
        conn = FakeConn()
        fake = FakeSpeech([conn])
        audio = []
        done = []
        stream = fake.engine.speak(
            on_audio=lambda id_, pcm: audio.append(id_),
            on_done=lambda id_: done.append(id_),
        )
        task = asyncio.create_task(stream.run())
        await wait_connected(stream)
        await stream.speak("reply-a", "one")
        await stream.speak("reply-b", "two")
        await conn.push(chunk("reply-a", b"\x00\x00"))
        await asyncio.sleep(0.01)
        await stream.cancel("reply-a")
        # The engine honours the cancel for reply-a: it stops its audio
        # and reports done.  reply-b keeps flowing, untouched.
        await conn.push(frame({"type": "done", "id": "reply-a"}))
        await conn.push(chunk("reply-b", b"\x01\x00"))
        await conn.push(frame({"type": "done", "id": "reply-b"}))
        await asyncio.sleep(0.01)
        self.assertEqual(audio, ["reply-a", "reply-b"])
        self.assertEqual(done, ["reply-a", "reply-b"])
        self.assertFalse(task.done(), "a cancel must not end the stream")
        self.assertEqual(
            [json.loads(s) for s in conn.sent][-1],
            {"type": "cancel", "id": "reply-a"},
        )
        await finish(task)

    async def test_503_not_ready_gives_a_plain_message(self):
        conn = FakeConn()
        fake = FakeSpeech([conn])
        errors = []
        stream = fake.engine.speak(on_error=lambda id_, msg: errors.append((id_, msg)))
        task = asyncio.create_task(stream.run())
        await conn.push(frame({"type": "error", "id": "x", "code": 503, "message": "not_ready"}))
        await conn.push(frame({"type": "error", "id": "y", "message": "voice busy"}))
        await asyncio.sleep(0.01)
        self.assertEqual(errors[0], ("x", NOT_READY_MESSAGE))
        self.assertEqual(errors[1], ("y", "voice busy"))
        self.assertNotIn(TOKEN, "".join(m for _, m in errors))
        await finish(task)

    async def test_health_503_gives_a_plain_message_and_ok_parses(self):
        fake = FakeSpeech([(503, b"engine warming up")])
        with self.assertRaises(SpeechError) as caught:
            await fake.engine.health()
        self.assertEqual(str(caught.exception), NOT_READY_MESSAGE)

        fake = FakeSpeech([(200, b'{"status": "ok"}')])
        self.assertEqual(await fake.engine.health(), {"status": "ok"})

        fake = FakeSpeech([(200, b"not json")])
        with self.assertRaises(SpeechError):
            await fake.engine.health()


class ReconnectTest(unittest.IsolatedAsyncioTestCase):
    async def test_bounded_reconnect_growing_backoff_finishes_fast(self):
        # First connection sends ONE good frame, then drops.  Every
        # later connection drops at once.  The good frame resets the
        # drop count, but a reconnect never does, so the limit is
        # reached: 1 + max_reconnects connections, max_reconnects waits.
        good = FakeConn()
        good.inbox.put_nowait(frame({"type": "speech_start"}))
        good.drop()
        conns = [good, FakeConn(), FakeConn(), FakeConn()]
        for conn in conns[1:]:
            conn.drop()
        fake = FakeSpeech(conns, max_reconnects=3)
        starts = []
        stream = fake.engine.listen(on_start=lambda: starts.append(1))
        started = time.monotonic()
        with self.assertRaises(SpeechError) as caught:
            await stream.run()
        elapsed = time.monotonic() - started
        self.assertEqual(str(caught.exception), GAVE_UP_MESSAGE)
        self.assertEqual(starts, [1], "the one clean frame is still delivered")
        self.assertEqual(len(fake.connects), 4, "one initial plus three reconnects")
        self.assertEqual(len(fake.sleeps), 3, "a wait before every reconnect")
        self.assertEqual(fake.sleeps, [0.001, 0.002, 0.004], "backoff grows")
        self.assertLess(elapsed, 5.0, "must complete fast, no busy loop")

    async def test_reconnect_does_not_reset_the_drop_count(self):
        # Two connections that drop at once, with max_reconnects=1: if
        # a reconnect reset the count the loop would never end; instead
        # it gives up after one wait.
        c1, c2 = FakeConn(), FakeConn()
        c1.drop()
        c2.drop()
        fake = FakeSpeech([c1, c2], max_reconnects=1)
        stream = fake.engine.listen()
        with self.assertRaises(SpeechError):
            await stream.run()
        self.assertEqual(len(fake.connects), 2)
        self.assertEqual(len(fake.sleeps), 1)

    async def test_connect_failure_uses_a_plain_message(self):
        fake = FakeSpeech([], max_reconnects=0)
        stream = fake.engine.listen()
        with self.assertRaises(SpeechError) as caught:
            await stream.run()
        self.assertEqual(str(caught.exception), GAVE_UP_MESSAGE)
        self.assertNotIn("127.0.0.1:9", str(caught.exception))


class RealEngineTest(unittest.IsolatedAsyncioTestCase):
    """What pi-speech 0.2.0 was seen to do."""

    async def test_sockets_use_ws_and_microphone_sound_is_sent(self):
        conn = FakeConn()
        fake = FakeSpeech([conn])
        stream = fake.engine.listen()
        await stream.send_audio(b"\x01\x00")  # not connected: dropped
        task = asyncio.create_task(stream.run())
        await wait_connected(stream)
        await stream.send_audio(b"\x02\x00")
        self.assertEqual(fake.connects, ["ws://127.0.0.1:9/listen"])
        self.assertEqual(conn.sent, [b"\x02\x00"])
        await finish(task)

    async def test_ready_frames_alone_do_not_keep_a_bad_engine_alive(self):
        conns = [FakeConn() for _ in range(9)]
        for conn in conns:
            conn.inbox.put_nowait(frame({"type": "ready"}))
            conn.inbox.put_nowait(frame({"type": "error", "error": "no model"}))
            conn.drop()
        fake = FakeSpeech(conns, max_reconnects=2)
        with self.assertRaises(SpeechError):
            await asyncio.wait_for(fake.engine.listen().run(), 5)
        self.assertEqual(len(fake.connects), 3)

    async def test_error_text_and_a_sentence_sent_before_connecting(self):
        conn, errors = FakeConn(), []
        fake = FakeSpeech([conn])
        stream = fake.engine.speak(on_error=lambda *args: errors.append(args))
        early = asyncio.create_task(stream.speak("a", "hello"))
        await asyncio.sleep(0)
        task = asyncio.create_task(stream.run())
        await asyncio.wait_for(early, 2)
        self.assertEqual(len(conn.sent), 1)
        await conn.push(frame({"type": "error", "id": "a", "error": "unknown voice x"}))
        await asyncio.sleep(0.01)
        self.assertEqual(errors, [("a", "unknown voice x")])
        await finish(task)

    async def test_a_sentence_does_not_wait_for_a_stream_that_gave_up(self):
        stream = FakeSpeech([], max_reconnects=0).engine.speak()
        waiting = asyncio.create_task(stream.speak("a", "hello"))
        with self.assertRaises(SpeechError):
            await stream.run()
        with self.assertRaises(SpeechError):
            await asyncio.wait_for(waiting, 1)


class TokenHygieneTest(unittest.IsolatedAsyncioTestCase):
    async def test_token_never_appears_in_errors_or_logs(self):
        conn = FakeConn()
        conn.drop()
        fake = FakeSpeech([conn], token=TOKEN, max_reconnects=0)
        handler_records = []

        class Capture(logging.Handler):
            def emit(self, record):
                handler_records.append(record.getMessage() + " " + (record.exc_text or ""))

        logger = logging.getLogger("switchboard.speech")
        capture = Capture()
        logger.addHandler(capture)
        old_level = logger.level
        logger.setLevel(logging.WARNING)
        try:
            stream = fake.engine.listen()
            with self.assertRaises(SpeechError) as caught:
                await stream.run()
            # health with a failing fetcher too
            fake2 = FakeSpeech([OSError("boom")], token=TOKEN, max_reconnects=0)
            with self.assertRaises(SpeechError):
                await fake2.engine.health()
        finally:
            logger.removeHandler(capture)
            logger.setLevel(old_level)

        raised = str(caught.exception)
        self.assertNotIn(TOKEN, raised)
        for record in handler_records:
            self.assertNotIn(TOKEN, record)
        # And no log line anywhere in the module formats the token.
        import switchboard.speech.pi_speech as module

        with open(module.__file__, "r", encoding="utf-8") as source:
            text = source.read()
        for line in text.splitlines():
            if "log." in line:
                self.assertNotIn("token", line)


if __name__ == "__main__":
    unittest.main()
