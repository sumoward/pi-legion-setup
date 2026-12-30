"""The whole spoken path through the gateway, with a fake speech engine.

The fake answers as pi-speech 0.2.0 was seen to: "ready" on opening, an
error for a voice it does not know, sound made faster than it plays.
"""
import asyncio
import json
import logging
import threading
import time
import unittest
from unittest import mock

from switchboard import gateway as gateway_module
from switchboard.core import Out
from switchboard.gateway import Gateway, GatewayError, speech_from_env
from switchboard.speech import PiSpeech

# Some of these tests lose the engine on purpose; keep that out of the output.
logging.getLogger("switchboard.speech").setLevel(logging.ERROR)
logging.getLogger("switchboard.gateway").setLevel(logging.ERROR)

SECOND = 44100 * 2


class EngineSocket:
    """One engine connection; ``pcm`` is the sound made per sentence."""

    def __init__(self, engine, url):
        self.engine, self.url = engine, url
        self.inbox = asyncio.Queue()
        self.sent = []
        self.push({"type": "ready"})

    def push(self, item):
        self.inbox.put_nowait(json.dumps(item) if isinstance(item, dict) else item)

    async def recv(self):
        item = await self.inbox.get()
        if isinstance(item, Exception):
            raise item
        return item

    async def send(self, data):
        self.sent.append(data)
        if isinstance(data, bytes):
            return
        message = json.loads(data)
        if message["type"] != "speak":
            return
        if "voice" in message:
            self.push({"type": "error", "id": message["id"], "error": "unknown voice"})
            return
        name = message["id"].encode()
        self.push({"type": "start", "id": message["id"]})
        self.push(bytes([len(name)]) + name + self.engine.pcm)
        if self.engine.finishes:
            self.push({"type": "done", "id": message["id"]})

    async def close(self):
        pass


class FakeEngine:
    def __init__(self, seconds=0.1):
        self.pcm = b"\x01\x02" * int(SECOND * seconds / 2)
        self.finishes = True
        self.sockets = {}
        self.up = True
        self.client = PiSpeech("http://127.0.0.1:9", connect=self.connect,
                               backoff_base=0.001, max_reconnects=2)

    async def connect(self, url):
        if not self.up:
            raise OSError("down")
        socket = EngineSocket(self, url)
        self.sockets[url.rsplit(":9", 1)[1]] = socket
        return socket

    def hear(self, text):
        for item in ({"type": "speech_start"}, {"type": "speech_end"},
                     {"type": "final", "text": text, "ms": 0}):
            self.sockets["/listen"].push(item)


class Page:
    """The page's end of the connection the gateway serves."""

    def __init__(self):
        self.inbox = asyncio.Queue()
        self.frames, self.sound = [], []

    async def send(self, payload):
        if isinstance(payload, bytes):
            self.sound.append((time.monotonic(), payload))
        else:
            self.frames.append(json.loads(payload))

    def say(self, item):
        self.inbox.put_nowait(item if isinstance(item, (bytes, type(None)))
                              else json.dumps(item))

    def __aiter__(self):
        return self

    async def __anext__(self):
        item = await self.inbox.get()
        if item is None:
            raise StopAsyncIteration
        return item

    def texts(self, kind):
        return [f.get("text") or f.get("message") for f in self.frames if f["type"] == kind]

    def calls(self):
        return [f["call"] for f in self.frames if f["type"] == "state"]


class Core:
    lanes = {}

    def __init__(self):
        self.handled, self.waiting, self.answers = [], [], {}

    def handle(self, session, text, client_id=None, spoken=False):
        self.handled.append(text)
        return self.answers.get(text, [])

    def tick(self, session):
        waiting, self.waiting = self.waiting, []
        return waiting


class VoiceCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.core, self.page = Core(), Page()
        self.engine = FakeEngine()
        self.task = None

    async def asyncTearDown(self):
        self.page.say(None)
        if self.task is not None:
            await asyncio.wait_for(self.task, 5)

    async def until(self, check, seconds=3):
        end = time.monotonic() + seconds
        while not check():
            self.assertLess(time.monotonic(), end, self.page.frames[-4:])
            await asyncio.sleep(0.005)

    async def call(self, speech=True):
        gateway = Gateway(self.core, token="test-token",
                          speech=self.engine.client if speech else None)
        self.task = asyncio.ensure_future(gateway.handler(self.page))
        self.page.say({"type": "audio_start"})
        if speech and self.engine.up:
            await self.until(lambda: len(self.engine.sockets) == 2)
        return gateway

    def heard_sound(self):
        return b"".join(piece for _at, piece in self.page.sound)


class SpokenPathTest(VoiceCase):
    async def test_microphone_to_engine_and_answer_to_page(self):
        self.core.answers["status"] = [Out("say", "No tasks yet.")]
        await self.call()
        self.page.say(b"\x05\x00" * 1600)
        self.page.say(b"\x05")  # half a sample: ignored
        await self.until(lambda: self.engine.sockets["/listen"].sent)
        self.engine.hear("status")
        await self.until(lambda: self.heard_sound() == self.engine.pcm)
        self.assertEqual(self.engine.sockets["/listen"].sent, [b"\x05\x00" * 1600])
        self.assertEqual(self.page.texts("heard"), ["status"])
        self.assertEqual(self.page.texts("say"), ["No tasks yet."])
        await self.until(lambda: self.page.calls()[-1] == "listening")
        self.assertIn("speaking", self.page.calls())

    async def test_live_answers_and_typed_answers_are_spoken(self):
        self.core.answers["status"] = [Out("say", "No tasks yet.")]
        await self.call()
        self.core.waiting = [Out("say", "Hello from Claude.", lane="claude")]
        await self.until(lambda: self.heard_sound() == self.engine.pcm)
        self.page.say({"type": "text", "text": "status", "client_id": "a"})
        await self.until(lambda: self.heard_sound() == self.engine.pcm * 2)
        ids = [f["id"] for f in self.page.frames if f["type"] == "say"]
        self.assertEqual(ids[1], ids[0] + 1)  # the page ignores an id it has seen

    async def test_speaking_lasts_until_it_was_heard(self):
        self.engine = FakeEngine(seconds=0.6)
        await self.call()
        started = time.monotonic()
        self.core.waiting = [Out("say", "A long one.")]
        await self.until(lambda: "speaking" in self.page.calls())
        await self.until(lambda: self.page.calls()[-1] == "listening")
        self.assertGreater(time.monotonic() - started, 0.6)
        ahead = sum(len(p) for _at, p in self.page.sound[:3]) / SECOND
        self.assertLess(ahead, 0.2)

    async def test_interrupting_leaves_little_sound_on_the_page(self):
        self.engine = FakeEngine(seconds=5)
        await self.call()
        self.core.waiting = [Out("say", "A very long one.")]
        await self.until(lambda: len(self.page.sound) > 6)
        playing = time.monotonic() - self.page.sound[0][0]
        self.engine.sockets["/listen"].push({"type": "speech_start"})
        await self.until(lambda: self.page.calls()[-1] == "listening")
        count = len(self.page.sound)
        await asyncio.sleep(0.15)
        self.assertEqual(len(self.page.sound), count)
        left = len(self.heard_sound()) / SECOND - playing
        self.assertLess(left, gateway_module.LEAD_SECONDS + 0.06)
        self.assertIn('"cancel"', self.engine.sockets["/speak/stream"].sent[-1])


class TroubleTest(VoiceCase):
    async def test_no_engine_says_so_once(self):
        await self.call(speech=False)
        for _ in range(5):
            self.page.say(b"\x00\x00")
        self.page.say({"type": "text", "text": "status", "client_id": "a"})
        await self.until(lambda: self.core.handled)
        # One for audio_start and one for the sound, not one per piece.
        self.assertEqual(len(self.page.texts("error")), 2)

    async def test_engine_down_falls_back_to_typing(self):
        self.engine.up = False
        await self.call()
        await self.until(lambda: self.page.texts("error"))
        self.assertIn("type instead", self.page.texts("error")[0])
        self.core.waiting = [Out("say", "Still here.")]
        await self.until(lambda: "Still here." in self.page.texts("say"))
        self.assertEqual(len(self.page.texts("error")), 1)

    async def test_engine_dropping_mid_sentence_does_not_stick(self):
        self.engine.finishes = False
        await self.call()
        self.core.waiting = [Out("say", "First.")]
        await self.until(lambda: self.page.sound)
        self.engine.finishes = True
        self.engine.sockets["/speak/stream"].push(OSError("gone"))
        await self.until(lambda: self.page.calls()[-1] == "listening")
        count = len(self.page.sound)
        self.core.waiting = [Out("say", "Second.")]
        await self.until(lambda: len(self.page.sound) > count)

    async def test_audio_stop_ends_the_sound_but_not_the_connection(self):
        self.engine = FakeEngine(seconds=5)
        await self.call()
        self.core.waiting = [Out("say", "A very long one.")]
        await self.until(lambda: self.page.sound)
        self.page.say({"type": "audio_stop"})
        await self.until(lambda: self.page.calls()[-1] == "idle")
        count = len(self.page.sound)
        self.core.waiting = [Out("say", "Text only now.")]
        await self.until(lambda: "Text only now." in self.page.texts("say"))
        self.assertEqual(len(self.page.sound), count)

    async def test_one_bad_sentence_does_not_silence_the_call(self):
        self.engine.finishes = False
        await self.call()
        for error in ({"type": "error", "id": "say-1", "error": "synthesis failed"},
                      {"type": "error", "error": "names no sentence"}):
            count = len(self.page.sound)
            self.core.waiting = [Out("say", "Bad.")]
            await self.until(lambda: len(self.page.sound) > count)
            self.engine.sockets["/speak/stream"].push(error)
            await self.until(lambda: self.page.calls()[-1] == "listening")
        self.assertEqual(len(self.page.texts("error")), 1)
        with mock.patch.object(gateway_module, "SOUND_WAIT", 0.05):
            self.core.waiting = [Out("say", "Never finished.")]
            await asyncio.sleep(0.4)
            await self.until(lambda: self.page.calls()[-1] == "listening")
        self.engine.finishes, count = True, len(self.page.sound)
        self.core.waiting = [Out("say", "Good.")]
        await self.until(lambda: len(self.page.sound) > count)

    async def test_typing_does_not_hold_up_microphone_or_stop(self):
        gate, answers = threading.Event(), self.core.answers
        self.addCleanup(gate.set)
        handle = self.core.handle

        def slow(session, text, client_id=None):
            if text == "slow":
                gate.wait(5)
            return handle(session, text)

        self.core.handle = slow
        answers["slow"] = [Out("say", "A late answer.")]
        answers["next"] = [Out("say", "A later answer.")]
        await self.call()
        self.page.say({"type": "text", "text": "slow", "client_id": "a"})
        self.page.say({"type": "text", "text": "next", "client_id": "b"})
        await self.until(lambda: self.page.texts("heard"))
        self.page.say(b"\x05\x00")
        self.page.say({"type": "stop"})
        await self.until(lambda: self.engine.sockets["/listen"].sent)
        await self.until(lambda: "stop" in self.core.handled)
        gate.set()
        await self.until(lambda: "A later answer." in self.page.texts("say"))
        await asyncio.sleep(0.1)
        self.assertEqual(self.page.sound, [])  # shown, not spoken

    async def test_typing_goes_on_after_an_answer_that_cannot_be_sent(self):
        self.core.answers["odd"] = [Out("show", "x", data={"bad": object()})]
        await self.call()
        self.page.say({"type": "text", "text": "odd", "client_id": "a"})
        self.page.say({"type": "text", "text": "status", "client_id": "b"})
        await self.until(lambda: "status" in self.core.handled)
        self.assertEqual(len(self.page.texts("error")), 1)

    async def test_typed_stop_silences(self):
        self.engine = FakeEngine(seconds=5)
        await self.call()
        self.core.waiting = [Out("say", "A very long one.")]
        await self.until(lambda: self.page.sound)
        self.page.say({"type": "text", "text": "stop", "client_id": "a"})
        await self.until(lambda: "stop" in self.core.handled)
        count = len(self.page.sound)
        await asyncio.sleep(0.15)
        self.assertEqual(len(self.page.sound), count)


class SettingTest(unittest.TestCase):
    def test_engine_address_must_be_on_this_machine(self):
        self.assertIsNone(speech_from_env({}))
        speech = speech_from_env({"SWITCHBOARD_SPEECH_URL": "http://127.0.0.1:8794",
                                  "VOICE_TOKEN": "t\n"})
        self.assertEqual(speech.token, "t")
        for bad in ("http://example.com", "https://127.0.0.1", "127.0.0.1:80"):
            with self.subTest(bad), self.assertRaises(GatewayError):
                speech_from_env({"SWITCHBOARD_SPEECH_URL": bad})


if __name__ == "__main__":
    unittest.main()
