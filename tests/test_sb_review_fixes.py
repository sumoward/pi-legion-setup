"""Faults found by the reviews of 29 December 2026; each failed before its fix."""

import asyncio
import os
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from switchboard import core as core_module, gateway as gateway_module  # noqa: E402
from switchboard import housekeeping, watcher as watcher_module  # noqa: E402
from switchboard.call import Call  # noqa: E402
from switchboard.core import Out, Switchboard  # noqa: E402
from switchboard.lanes.acp import AcpLane  # noqa: E402
from switchboard.lanes.base import Lane, LaneError, LaneEvent, lane_environment  # noqa: E402
from switchboard.lanes.blackboard import BlackboardLane  # noqa: E402
from switchboard.lanes.pi_queue import PiQueueLane  # noqa: E402
from switchboard.ledger import Ledger  # noqa: E402
from switchboard.router import parse  # noqa: E402
from switchboard.speech import SpeechError, pi_speech  # noqa: E402


class StubLane(Lane):
    """Answers at once, or only when ``gate`` is set."""

    def __init__(self, id, cancels=True):
        super().__init__(id, id.title())
        self.gate = threading.Event()
        self.gate.set()
        self.cancels = cancels
        self.sent, self.polled, self.cancelled = [], 0, []

    def _dispatch(self, task):
        self.gate.wait(10)
        self.sent.append(task["client_id"])
        return f"x-{len(self.sent)}"

    def _poll(self, external_id):
        self.polled += 1
        self.gate.wait(10)
        return []

    def _cancel(self, external_id):
        self.cancelled.append(external_id)
        return self.cancels


class WithLedger(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.ledger = self.open_ledger()
        self.now = 0.0

    def open_ledger(self):
        ledger = Ledger(self.folder / "ledger.db")
        self.addCleanup(ledger.close)
        return ledger

    def core(self, *lanes):
        return Switchboard(self.ledger, lanes, clock=lambda: self.now)

    def until(self, check):
        end = time.monotonic() + 5
        while not check():
            self.assertLess(time.monotonic(), end, "did not happen in time")
            time.sleep(0.01)


class TestRestart(WithLedger):
    def test_a_confirmed_task_is_sent_after_a_restart(self):
        self.core(StubLane("pi")).handle("g", "Pi, run the queue")
        lane = StubLane("pi")
        core = self.core(lane)
        core.recover("g")
        self.now = 1000.0                   # nobody there yet: it waits
        core.tick()
        self.assertEqual((lane.sent, core._pending), ([], {}))
        self.assertIn("unless you say no", core.tick("g")[0].text)
        self.now = 1005.0
        core.tick("g")
        self.assertEqual(lane.sent, [])     # "no" can still stop it
        self.now = 1011.0
        core.tick("g")
        self.assertEqual(len(lane.sent), 1)
        self.assertEqual(self.ledger.get_task(1)["external_id"], "x-1")
        core.recover("g")                   # nothing left to pick up
        self.now = 2000.0
        core.tick("g")
        self.assertEqual(len(lane.sent), 1)

    def test_a_huge_task_number_is_no_task(self):
        said = self.core(StubLane("pi")).handle("g", "cancel task " + "9" * 30)
        self.assertIn("There is no task", said[0].text)

    def test_no_still_stops_a_recovered_task(self):
        self.core(StubLane("pi")).handle("g", "Pi, run the queue")
        lane = StubLane("pi")
        core = self.core(lane)
        core.recover("g")
        core.tick("g")
        core.handle("g", "no")
        self.now = 99.0
        core.tick("g")
        self.assertEqual((lane.sent, self.ledger.get_task(1)["state"]),
                         ([], "cancelled"))

    def test_a_task_cut_off_while_being_sent_is_unknown_and_said(self):
        self.ledger.create_task("c1", "pi", "run it", state="running")
        lane = StubLane("pi")
        core = self.core(lane)
        core.recover("g")
        self.assertIn("can't tell whether it arrived", core.tick("g")[0].text)
        said = core.handle("g", "cancel task 1")[-1].text
        self.assertIn("may have arrived", said)     # never "Cancelled"
        self.now = 99.0
        core.tick("g")
        self.assertEqual((lane.sent, self.ledger.get_task(1)["state"]),
                         ([], "unknown"))


class TestSlowLane(WithLedger):
    def setUp(self):
        super().setUp()
        for module in (core_module, watcher_module):
            patch = mock.patch.object(module, "LANE_WAIT", 0.1)
            patch.start()
            self.addCleanup(patch.stop)
        self.lane = StubLane("pi")
        self.addCleanup(self.lane.gate.set)

    def send_slowly(self, core):
        core.handle("g", "Pi, run the queue")
        self.lane.gate.clear()
        self.now = 3.0
        begun = time.monotonic()
        core.tick("g")
        self.assertLess(time.monotonic() - begun, 2)

    def test_a_slow_dispatch_holds_nobody_up_and_is_recorded(self):
        core = self.core(self.lane)
        self.send_slowly(core)
        self.assertEqual(core.handle("g", "stop")[-1].text, "stop")
        core.recover("g")   # still being sent: not a lost task
        self.assertEqual(self.ledger.get_task(1)["state"], "running")
        self.lane.gate.set()
        self.until(lambda: self.ledger.get_task(1)["external_id"] == "x-1")

    def test_cancelled_while_being_sent_is_cancelled_at_the_lane(self):
        core = self.core(self.lane)
        self.send_slowly(core)
        said = core.handle("g", "cancel that")[-1].text
        self.assertIn("still being sent", said)
        self.assertEqual(self.ledger.get_task(1)["state"], "running")
        self.lane.gate.set()
        self.until(lambda: self.ledger.get_task(1)["state"] == "cancelled")
        self.assertEqual(self.lane.cancelled, ["x-1"])
        self.assertIn("Cancelled Pi", core.tick("g")[-1].text)

    def test_a_dispatch_that_never_ends_is_said_once(self):
        core = self.core(self.lane)
        self.send_slowly(core)
        self.assertIn("Still being sent", core.handle("g", "status")[1].text)
        self.now = 70.0
        said = [out.text for out in core.tick("g")]
        self.assertEqual(len(said), 1)
        self.assertIn("still not taken task 1", said[0])
        self.now = 500.0
        self.assertEqual(core.tick("g"), [])

    def test_a_late_cancel_the_lane_refuses_is_said(self):
        self.lane.cancels = False
        core = self.core(self.lane)
        self.send_slowly(core)
        core.handle("g", "cancel that")
        self.lane.gate.set()
        self.until(lambda: core._outbox)
        self.assertIn("would not cancel task 1", core.tick("g")[-1].text)
        self.assertEqual(self.ledger.get_task(1)["state"], "running")

    def test_status_asks_a_hung_lane_once(self):
        for n in range(5):
            self.ledger.create_task(f"c{n}", "pi", "t", state="running",
                                    external_id="x")
        self.lane.gate.clear()
        outs = self.core(self.lane).handle("g", "status")
        self.assertEqual(self.lane.polled, 1)
        self.assertIn("slow to answer", outs[1].text)
        self.assertEqual(self.ledger.get_task(1)["state"], "running")

    def test_the_watcher_leaves_a_hung_lane_and_checks_the_others(self):
        other = StubLane("claude")
        for lane in (self.lane, other):
            self.ledger.create_task(lane.id, lane.id, "t", state="running",
                                    external_id="x")
        self.lane.gate.clear()
        watcher = watcher_module.Watcher(
            self.ledger, [self.lane, other], clock=lambda: self.now)
        watcher.recover()
        self.now = 11.0
        watcher.tick()
        self.assertEqual((self.lane.polled, other.polled), (1, 2))
        self.assertGreaterEqual(watcher._sleep_for(), 1)    # and no busy loop
        self.lane.gate.set()
        self.until(lambda: not watcher._polling["pi"].is_alive())
        self.now = 40.0
        watcher.tick()
        self.assertEqual(self.lane.polled, 2)


class TestLanes(WithLedger):
    SECRETS = {"DEVIN_API_KEY": "a", "SWITCHBOARD_DEVICE_TOKEN": "b",
               "VOICE_TOKEN": "c", "AWS_ACCESS_KEY_ID": "d", "GH_TOKEN": "e",
               "DATABASE_URL": "f", "OPENAI_KEY2": "g", "PGPASS": "h",
               "apiToken": "i", "PI_API_KEY": "j"}

    def test_lane_programs_do_not_inherit_secrets(self):
        with mock.patch.dict(os.environ, {**self.SECRETS, "PI_LOG_DIR": "/x"}):
            for lane in (AcpLane(id="claude", name="Claude", command="x", live=True),
                         PiQueueLane(queue_dir=self.folder / "q")):
                env = lane._merged_env()
                self.assertFalse(set(self.SECRETS) & set(env), lane.id)
                self.assertEqual((env["PI_LOG_DIR"], env["PATH"]),
                                 ("/x", os.environ["PATH"]))
            own = lane_environment({"DEVIN_API_KEY": "mine", "PI_LOG_DIR": None})
            self.assertEqual(own["DEVIN_API_KEY"], "mine")
            self.assertNotIn("PI_LOG_DIR", own)

    def blackboard(self):
        return BlackboardLane(id="antigravity", name="Antigravity",
                              inbox=self.folder / "in", outbox=self.folder / "out",
                              target="Antigravity")

    def test_blackboard_refuses_when_the_shared_folder_is_missing(self):
        with self.assertRaises(LaneError):
            self.blackboard().dispatch({"client_id": "c", "title": "t", "prompt": "t"})
        self.assertFalse((self.folder / "out").exists())

    def test_blackboard_never_leaves_its_folder(self):
        for name in ("in", "out"):
            (self.folder / name).mkdir()
        outside = self.folder / "note.md"
        words = ("status: open\n\nTask: private\nFrom: switchboard\n\n"
                 "## Change log\n- created\n")
        outside.write_text(words)
        lane = self.blackboard()
        self.assertFalse(lane.cancel("../note"))
        self.assertEqual(outside.read_text(), words)
        event, = lane.poll("../note")
        self.assertEqual(event.kind, "unknown")
        self.assertNotIn("private", event.summary)


class TestRouting(unittest.TestCase):
    def test_words_about_others_never_become_work_for_the_focused_lane(self):
        for words in ("Claude", "Paul said it was fine", "ask everyone",
                      "ask Paul about the build", "cancel task", "stop task",
                      "cancel the last one", "Everyone said it was fine"):
            self.assertEqual(parse(words, focus="pi").kind, "hold", words)
        self.assertEqual(parse("and check the tests", focus="pi").lanes, ("pi",))

    def test_stop_task_cancels_that_task(self):
        route = parse("stop task 14", focus="pi")
        self.assertEqual((route.kind, route.ref), ("cancel", 14))
        self.assertEqual(parse("stop 14", focus="pi").kind, "dispatch")

    def test_odd_numbers_are_not_a_crash(self):
        for number in ("\u00b2", "9" * 5000):
            self.assertEqual(parse("cancel task " + number).kind, "hold")

    def test_everyone_without_a_comma(self):
        self.assertEqual(parse("Everyone what do you think").kind, "ask_all")
        self.assertEqual(
            parse("Everybody knows this bug", connected="claude").kind, "talk")
        self.assertEqual(
            parse("Everyone, is this right?", connected="claude").kind, "ask_all")


class Sink:
    def __init__(self):
        self.said, self.started = [], asyncio.Event()

    async def speak(self, id, text, lane=None):
        self.said.append((text, lane))
        self.started.set()
        await asyncio.sleep(5 if text == "Long." else 0)

    async def cancel(self, id):
        pass


class TestStop(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.sink = Sink()
        self.call = Call(core=None, speak_sink=self.sink,
                         priority_for=gateway_module._speech_priority)

    async def talk(self):
        news = Out("say", "Question.", lane="paul", data={"event_id": 1})
        await self.call.deliver([Out("say", "Long.", lane="claude")])
        await self.sink.started.wait()
        await self.call.deliver([news])

    async def test_stop_is_silent_and_keeps_news_for_the_next_answer(self):
        await self.talk()
        await self.call.stop_speaking()
        await self.call.deliver([Out("state", "stop")])
        await asyncio.sleep(0.05)
        self.assertEqual(self.sink.said, [("Long.", "claude")])
        await self.call.deliver([Out("say", "Next.", lane="pi")])
        await asyncio.sleep(0.05)
        self.assertEqual(self.sink.said[1:], [("Question.", "paul"), ("Next.", "pi")])
        await self.call.close()

    async def test_hanging_up_keeps_nothing(self):
        await self.talk()
        await self.call.stop_speaking(everything=True)
        await self.call.deliver([Out("say", "Goodbye.")])
        await asyncio.sleep(0.05)
        self.assertEqual(self.sink.said[1:], [("Goodbye.", None)])
        await self.call.close()


class TestSpeechEngine(unittest.IsolatedAsyncioTestCase):
    async def test_a_flapping_engine_is_given_up(self):
        opened = []

        class Flapping:
            def __init__(self):
                self.frames = ['{"type": "speech_end"}']

            async def recv(self):
                if self.frames:
                    return self.frames.pop()
                raise OSError("dropped")

            async def close(self):
                pass

        async def connect(url):
            opened.append(url)
            if len(opened) > 50:
                raise asyncio.CancelledError
            return Flapping()

        async def no_wait(seconds):
            pass

        engine = pi_speech.PiSpeech("http://127.0.0.1:1", max_reconnects=3)
        engine._connect, engine._sleep = connect, no_wait
        with self.assertRaises(SpeechError):
            await engine.listen().run()
        self.assertEqual(len(opened), 4)


class Connection:
    """A page that connects and leaves again."""

    def __init__(self):
        self.closed = None

    async def send(self, payload):
        pass

    async def close(self, code=1000, reason=""):
        self.closed = code

    def __aiter__(self):
        return self

    async def __anext__(self):
        raise StopAsyncIteration


class TestGateway(WithLedger, unittest.IsolatedAsyncioTestCase):
    async def test_a_call_that_ends_badly_frees_the_line(self):
        gateway = gateway_module.Gateway(self.core(StubLane("pi")), token="t")
        with mock.patch.object(gateway_module._Voice, "stop",
                               side_effect=RuntimeError("engine")):
            await gateway.handler(Connection())
        second = Connection()
        await gateway.handler(second)
        self.assertIsNone(second.closed)

    async def test_start_picks_up_lost_work_and_backs_up_the_ledger(self):
        self.core(StubLane("pi")).handle("gateway", "Pi, run the queue")
        lane = StubLane("pi")
        gateway = gateway_module.Gateway(self.core(lane), token="t")
        gateway._owned_ledger = self.open_ledger()

        class Server:
            sockets = ()

            def close(self):
                pass

            async def wait_closed(self):
                pass

        async def serve(*args, **options):
            return Server()

        with mock.patch.dict(sys.modules,
                             {"websockets": types.SimpleNamespace(serve=serve)}):
            await gateway.start()
        self.assertEqual(gateway.switchboard._recovered, {"gateway": [1]})
        backups = self.folder / "backups"
        for _ in range(200):
            if list(backups.glob("ledger-backup-*.db")):
                break
            await asyncio.sleep(0.01)
        await gateway.close()
        self.assertEqual(len(list(backups.glob("ledger-backup-*.db"))), 1)


    async def test_a_gateway_that_cannot_start_sends_nothing(self):
        self.core(StubLane("pi")).handle("gateway", "Pi, run the queue")
        gateway = gateway_module.Gateway(self.core(StubLane("pi")), token="t")

        async def serve(*args, **options):
            raise OSError("address in use")

        with mock.patch.dict(sys.modules,
                             {"websockets": types.SimpleNamespace(serve=serve)}):
            with self.assertRaises(OSError):
                await gateway.start()
        self.assertEqual(gateway.switchboard._recovered, {})


class TestDailyBackup(WithLedger):
    def test_restarts_make_no_extra_copies(self):
        self.assertTrue(housekeeping.run_if_due(self.ledger)["ok"])
        self.assertIsNone(housekeeping.run_if_due(self.ledger))
        tomorrow = time.time() + housekeeping.BACKUP_EVERY_SEC + 1
        self.assertTrue(housekeeping.run_if_due(self.ledger, now=tomorrow)["ok"])


if __name__ == "__main__":
    unittest.main()
