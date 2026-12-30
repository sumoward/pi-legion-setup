"""The findings left open by the reviews of 29 December 2026."""

import asyncio
import json
import re
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

from switchboard import call as call_module, gateway as gateway_module, release  # noqa: E402
from switchboard.call import Call  # noqa: E402
from switchboard.lanes.devin import DevinLane  # noqa: E402
from switchboard.lanes.pi_queue import PiQueueLane  # noqa: E402
from switchboard.router import parse  # noqa: E402
from switchboard.speaker import speakable  # noqa: E402
from switchboard.speech import VOICES  # noqa: E402
from test_sb_review_fixes import StubLane, WithLedger  # noqa: E402


class TestCore(WithLedger):
    def said(self, core, text, **kw):
        return [out.text for out in core.handle("g", text, **kw) if out.kind == "say"]

    def test_the_same_message_after_a_restart_is_one_task(self):
        first = self.core(StubLane("pi"), StubLane("paul"))
        first.handle("g", "Pi and Paul, build it", client_id="m1")
        again = self.core(StubLane("pi"), StubLane("paul"))
        said = self.said(again, "Pi and Paul, build it", client_id="m1")
        self.assertEqual(len(self.ledger.open_tasks()), 2)
        self.assertIn("already Pi, task 1. It is queued", said[0])
        self.ledger.set_state(1, "cancelled")
        said = self.said(self.core(StubLane("pi")), "Pi, build it", client_id="m1")
        self.assertIn("It is cancelled", said[0])
        again.handle("g", "Pi, build it", client_id="m2")
        self.assertEqual(len(self.ledger.open_tasks()), 2)  # 1 is cancelled

    def test_one_unsaved_task_does_not_hide_the_others(self):
        core, real = self.core(StubLane("pi"), StubLane("paul")), self.ledger.create_task

        def create(key, lane, *args, **kw):
            if lane == "paul":
                raise OSError("disk full")
            return real(key, lane, *args, **kw)
        self.ledger.create_task = create
        said = self.said(core, "Pi and Paul, build it")
        self.assertIn("Pi, task 1", said[0])
        self.assertIn("Paul was not sent anything", said[1])

    def test_a_task_is_kept_and_tried_again_when_its_state_cannot_be_saved(self):
        lane, real = StubLane("pi"), self.ledger.set_state
        core = self.core(lane)
        core.handle("g", "Pi, build it")
        self.ledger.set_state = lambda *a, **kw: (_ for _ in ()).throw(OSError())
        self.now = 3.0
        self.assertIn("keep trying", core.tick("g")[0].text)
        self.now = 20.0
        self.assertEqual(core.tick("g"), [])  # said once
        self.assertEqual(lane.sent, [])
        self.ledger.set_state = real
        self.now = 40.0
        core.tick("g")
        self.assertEqual(len(lane.sent), 1)

    def test_yes_and_no_are_honest_while_nothing_can_be_saved(self):
        lane, real = StubLane("pi"), self.ledger.set_state
        core = self.core(lane)
        core.handle("g", "Pi, build it")
        self.ledger.set_state = lambda *a, **kw: (_ for _ in ()).throw(OSError())
        self.now = 3.0
        core.tick("g")
        self.assertIn("could not save", self.said(core, "yes")[0])
        self.assertIn("could not save", self.said(core, "no")[0])
        self.now = 60.0
        core.tick("g")
        self.assertEqual(lane.sent, [])
        self.ledger.set_state = real
        self.assertEqual(self.said(core, "cancel task 1"), ["Cancelled Pi, task 1."])
        self.assertEqual(self.ledger.open_tasks(), [])

    def test_forget_closes_only_an_unknown_task(self):
        self.ledger.create_task("a", "pi", "one", state="unknown")
        self.ledger.create_task("b", "pi", "two", state="running", external_id="x")
        core = self.core(StubLane("pi"))
        self.assertIn("stopped tracking", self.said(core, "forget task 1")[0])
        self.assertIn("is running", self.said(core, "forget task two")[0])
        self.assertIn("no task 9", self.said(core, "forget task 9")[0])
        self.assertEqual([t["id"] for t in self.ledger.open_tasks()], [2])
        self.assertEqual(parse("forget it", focus="pi").kind, "dispatch")


class TestNamesAsHeard(unittest.TestCase):
    def test_names_as_the_speech_engine_writes_them(self):
        for text, lane in (("Put me through to Quinn.", "qwen"),
                           ("Put me through to copile it.", "copilot"),
                           ("Put me through Paul.", "paul"),
                           ("Put me through the Grok.", "grok"),
                           ("Put me to Tokenator.", "tokenator")):
            self.assertEqual((parse(text).kind, parse(text).lanes),
                             ("connect", (lane,)), text)
        self.assertEqual(parse("Quinn, check the build.").lanes, ("qwen",))
        self.assertEqual(parse("Copy it, check the build.").kind, "hold")


class TestCall(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.spoken, self.frames = [], []
        test = self

        class Sink:
            async def speak(self, id, text, lane=None):
                test.spoken.append(text)
                await asyncio.sleep(0.05)

            async def cancel(self, id):
                pass
        self.call = Call(core=None, speak_sink=Sink(), emit=self.frames.append)
        self.addAsyncCleanup(self.call.close)
        self.call.queue.enqueue("A long reply.", "reply")
        await self.call.play()
        await asyncio.sleep(0.01)
        self.call.queue.enqueue("Paul is blocked.", "interrupt")

    async def test_a_cough_does_not_hold_back_news(self):
        await self.call.speech_start()
        self.assertIn({"type": "cut"}, self.frames)
        await self.call.handle_final("")
        await asyncio.sleep(0.02)
        self.assertEqual(self.spoken, ["A long reply.", "Paul is blocked."])

    async def test_a_sound_without_a_transcript_does_not_either(self):
        call_module.NOISE_WAIT, wait = 0.02, call_module.NOISE_WAIT
        self.addCleanup(setattr, call_module, "NOISE_WAIT", wait)
        await self.call.speech_start()
        await self.call.speech_end()
        await asyncio.sleep(0.02)
        self.assertEqual(self.spoken[-1], "Paul is blocked.")

    async def test_news_cut_by_a_cough_is_said_again_once(self):
        await self.call.stop_speaking()
        self.call._halted = False
        await self.call.play()
        await asyncio.sleep(0.01)
        for _ in range(2):  # the second cough cuts the repeat
            await self.call.speech_start()
            await self.call.handle_final("")
            await asyncio.sleep(0.01)
        self.assertEqual(self.spoken[1:], ["Paul is blocked."] * 2)

    async def test_stop_during_a_cough_wins(self):
        gate, held, real = asyncio.Event(), [], self.call._push

        async def slow(frame):
            if frame["type"] == "cut" and not held:
                held.append(1)  # only the first is held up
                await gate.wait()
            await real(frame)
        self.call._push = slow
        sound = asyncio.ensure_future(self.call.speech_start())
        await asyncio.sleep(0)
        await self.call.stop_speaking()
        gate.set()
        await sound
        await self.call.handle_final("")
        await asyncio.sleep(0.02)
        self.assertEqual(self.spoken, ["A long reply."])

    async def test_a_cough_after_stop_starts_nothing(self):
        await self.call.stop_speaking()
        await self.call.speech_start()
        await self.call.handle_final("")
        await asyncio.sleep(0.02)
        self.assertEqual(self.spoken, ["A long reply."])


class TestSettings(unittest.TestCase):
    def test_every_ai_has_a_voice_the_engine_knows(self):
        lanes = json.loads((ROOT / "config/switchboard-lanes.json").read_text())["lanes"]
        self.assertEqual([l["id"] for l in lanes if l["voice"] not in VOICES], [])
        self.assertNotIn("supertonic-F1", [l["voice"] for l in lanes])  # the switchboard's own

    def test_speech_may_run_on_another_tailnet_machine(self):
        def url(value):
            return gateway_module.speech_from_env({"SWITCHBOARD_SPEECH_URL": value})
        self.assertTrue(url("https://legion.example.ts.net:8444"))
        for bad in ("http://legion.example.ts.net", "https://example.com",
                    "https://evil-ts.net", "https://x.ts.net.example.com"):
            with self.assertRaises(gateway_module.GatewayError):
                url(bad)

    def test_pauls_key_needs_https(self):
        for bad in ("http://api.devin.ai/v3", "ftp://127.0.0.2/"):
            with self.assertRaises(ValueError):
                DevinLane(id="paul", url=bad)

    def test_a_job_waiting_for_its_next_try_has_not_failed(self):
        lane = PiQueueLane(id="pi", name="Pi")
        record = {"title": "x", "result": {"status": "retry"},
                  "attempts": [{"roleVerdicts": {"tester": "fail"}}]}
        self.assertEqual(lane._event("a", "queued", record).kind, "progress")
        record["result"]["status"] = "failed"
        self.assertEqual(lane._event("a", "failed", record).kind, "failure")

    def test_a_key_is_never_said_aloud(self):
        key = "ghp_" + "a1B2" * 9
        self.assertNotIn(key, " ".join(speakable(f"The key is {key} now.")))

    def test_a_gate_needs_a_written_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            gates = Path(tmp) / "gates.json"
            with mock.patch.object(release, "JOBS", Path(tmp) / "jobs.json"):
                for value, open_ in ((False, 0), (0, 0), (True, 0), ("closed", 0),
                                     ("passed", 1)):
                    gates.write_text(json.dumps({"P1": value}))
                    self.assertEqual(len(release.opened({"phases": ["P1"]})), open_)
                gates.write_text("{")
                with self.assertRaises(SystemExit):
                    release.opened({"phases": ["P1"]})

    def test_the_phone_app_has_its_icons(self):
        web = ROOT / "switchboard/web"
        for icon in json.loads((web / "manifest.webmanifest").read_text())["icons"]:
            data = (web / icon["src"]).read_bytes()
            size = struct.unpack(">II", data[16:24])
            self.assertEqual("%dx%d" % size, icon["sizes"])
            self.assertIn(icon["src"], (web / "sw.js").read_text())


if __name__ == "__main__":
    unittest.main()
