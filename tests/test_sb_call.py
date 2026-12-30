"""SB-11 call loop: four states, barge-in, echo guard, engine fallback.

Fakes and temporary folders only, no network, no audio stored.  The
fake clock walks the 300 ms echo-guard window deterministically; the
fake speak sink records every speak/cancel so "stops at once" is a
plain assertion, not a sleep.
"""
import asyncio
import tempfile
import threading
import unittest
from unittest import mock
from pathlib import Path

from switchboard.call import PROTECT_SECONDS, Call
from switchboard.core import Out, Switchboard
from switchboard.lanes.fake import FakeWorkLane
from switchboard.ledger import Ledger
from switchboard.speech import GAVE_UP_MESSAGE, SpeechError

# Keep test output clean; the call loop logs drops by design.
import logging
logging.getLogger("switchboard.call").addHandler(logging.NullHandler())
logging.getLogger("switchboard.call").propagate = False


class FakeClock:
    """A ``() -> float`` clock the test advances by hand."""

    def __init__(self, start=0.0):
        self.now = float(start)

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += float(seconds)


class FakeSpeak:
    """Records speak/cancel; optionally blocks each sentence on a gate."""

    def __init__(self, *, block=True):
        self.block = block
        self.spoken = []      # (id, text, lane) in start order
        self.cancelled = []   # ids cancelled, in order
        self._gates = {}

    async def speak(self, id, text, lane=None):
        self.spoken.append((id, text, lane))
        if self.block:
            gate = asyncio.Event()
            self._gates[id] = gate
            await gate.wait()

    async def cancel(self, id):
        self.cancelled.append(id)
        gate = self._gates.pop(id, None)
        if gate is not None:
            gate.set()

    def release(self, id=None):
        gates = ([self._gates[id]] if id in self._gates
                 else list(self._gates.values()))
        for gate in gates:
            gate.set()
        if id is not None:
            self._gates.pop(id, None)


class FakeListen:
    """Delivers scripted mic frames; or gives up like a lost engine."""

    def __init__(self, frames=(), error=None):
        self.frames = list(frames)  # ("start",) ("end",) ("final", text, ms)
        self.error = error
        self.on_start = None
        self.on_end = None
        self.on_final = None

    async def run(self):
        if self.error is not None:
            raise self.error
        for frame in self.frames:
            if frame[0] == "start":
                await self.on_start()
            elif frame[0] == "end":
                await self.on_end()
            elif frame[0] == "final":
                await self.on_final(frame[1], frame[2] if len(frame) > 2 else 0)


class ScriptedCore:
    """A core stub: records every utterance, replays scripted replies.

    Each reply is one ``list[Out]``, as ``Switchboard.handle`` returns.
    """

    def __init__(self, replies=()):
        self.handled = []
        self.replies = [list(reply) for reply in replies]

    def handle(self, session, text, spoken=False):
        self.handled.append(text)
        return self.replies.pop(0) if self.replies else []


class GatedCore:
    """A core stub whose handle blocks on a threading event."""

    def __init__(self):
        self.handled = []
        self.gate = threading.Event()
        self.outs = [Out("say", "Hello there.")]

    def handle(self, session, text, spoken=False):
        self.handled.append(text)
        self.gate.wait(5)
        return self.outs


class SpySwitchboard:
    """Wraps a real core and counts every utterance it sees."""

    def __init__(self, inner):
        self.inner = inner
        self.lanes = inner.lanes
        self.ledger = inner.ledger
        self.handled = []

    def handle(self, session, text, spoken=False):
        self.handled.append(text)
        return self.inner.handle(session, text)


class FrameCollector:
    def __init__(self):
        self.frames = []

    def __call__(self, frame):
        self.frames.append(frame)

    def states(self, call=None):
        return [f for f in self.frames
                if f["type"] == "state" and (call is None or f.get("call") == call)]


async def wait_until(predicate, timeout=2.0):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if predicate():
            return True
        await asyncio.sleep(0.005)
    return bool(predicate())


def make_call(core, *, emit=None, clock=None, speak=None, **kwargs):
    return Call(core, session="call", emit=emit or FrameCollector(),
                clock=clock or FakeClock(),
                speak_sink=speak if speak is not None else FakeSpeak(block=False),
                **kwargs)


class StateMachineTest(unittest.IsolatedAsyncioTestCase):
    async def test_four_states_for_one_utterance(self):
        collector = FrameCollector()
        core = ScriptedCore([[Out("say", "Hello there.")]])
        call = make_call(core, emit=collector, speak=FakeSpeak(block=False))
        self.assertEqual(call.state, "listening")
        await call.utterance("status")
        # The say was queued and played; the call is back to listening.
        await wait_until(lambda: not call.queue)
        self.assertEqual(call.state, "listening")
        kinds = [f["type"] for f in collector.frames]
        self.assertEqual(kinds[0], "heard")
        self.assertIn("thinking", [f.get("call") for f in collector.states()])
        self.assertTrue(collector.states("speaking"))
        say = [f for f in collector.frames if f["type"] == "say"]
        self.assertEqual(len(say), 1)
        self.assertEqual(say[0]["id"], 1)
        self.assertEqual(core.handled, ["status"])

    async def test_hang_up_ends_in_idle(self):
        collector = FrameCollector()
        core = ScriptedCore([[Out("say", "Goodbye."),
                              Out("state", "hang_up", data={"call": "idle"})]])
        call = make_call(core, emit=collector, speak=FakeSpeak(block=False))
        await call.utterance("hang up")
        await wait_until(lambda: call.state == "idle")
        self.assertEqual(call.state, "idle")
        self.assertTrue(collector.states("speaking"))  # goodbye is spoken

    async def test_speech_start_while_listening_is_not_an_interrupt(self):
        # A mic blip while nothing speaks must not open the echo guard:
        # the next final routes normally.
        core = ScriptedCore()
        call = make_call(core)
        await call.speech_start()
        await call.handle_final("Pi, check the build")
        self.assertEqual(core.handled, ["Pi, check the build"])


class InterruptionTest(unittest.IsolatedAsyncioTestCase):
    async def test_speech_start_stops_speaking_at_once(self):
        clock = FakeClock()
        speak = FakeSpeak(block=True)
        core = ScriptedCore([[Out("say", "One. Two. Three.")]])
        call = make_call(core, clock=clock, speak=speak)
        await call.utterance("status")
        self.assertTrue(await wait_until(lambda: speak.spoken))
        first_id = speak.spoken[0][0]
        loop = asyncio.get_running_loop()
        started = loop.time()
        await call.speech_start()
        elapsed = loop.time() - started
        # The engine was cancelled in the same turn, well under 200 ms.
        self.assertLess(elapsed, 0.2)
        self.assertEqual(speak.cancelled, [first_id])
        self.assertEqual(call.state, "listening")
        # The rest of the answer never carries on.
        speak.release()
        await asyncio.sleep(0.02)
        self.assertEqual(len(speak.spoken), 1)
        self.assertFalse(call.queue)

    async def test_interrupted_answer_does_not_carry_on(self):
        # The core is still thinking when the mic fires: the reply is
        # dropped even though the core finishes afterwards.
        speak = FakeSpeak(block=False)
        core = GatedCore()
        collector = FrameCollector()
        call = make_call(core, emit=collector, speak=speak)
        task = asyncio.ensure_future(call.utterance("status"))
        self.assertTrue(await wait_until(lambda: call.state == "thinking"))
        await call.speech_start()
        core.gate.set()
        await asyncio.wait_for(task, 5)
        self.assertEqual(speak.spoken, [])  # never spoken
        self.assertEqual([f for f in collector.frames if f["type"] == "say"], [])
        self.assertEqual(call.state, "listening")

    async def test_stop_word_during_speaking_stops_and_passes(self):
        clock = FakeClock()
        speak = FakeSpeak(block=True)
        core = ScriptedCore([[Out("say", "Working on it.")],
                             [Out("state", "stop", data={"action": "stop"})]])
        call = make_call(core, clock=clock, speak=speak)
        await call.utterance("status")
        self.assertTrue(await wait_until(lambda: speak.spoken))
        await call.handle_final("stop")
        self.assertEqual(speak.cancelled, [speak.spoken[0][0]])
        self.assertEqual(core.handled, ["status", "stop"])
        self.assertEqual(call.state, "listening")

    async def test_client_stop_frame_stops_the_sound(self):
        speak = FakeSpeak(block=True)
        call = make_call(ScriptedCore([[Out("say", "One. Two.")]]), speak=speak)
        await call.utterance("status")
        self.assertTrue(await wait_until(lambda: speak.spoken))
        await call.stop_speaking()
        self.assertEqual(len(speak.cancelled), 1)
        self.assertEqual(call.state, "listening")


class EchoGuardTest(unittest.IsolatedAsyncioTestCase):
    """While speaking and 300 ms after, only stop words act."""

    async def test_guard_window_is_measured_from_speaking_end(self):
        clock = FakeClock()
        core = ScriptedCore([[Out("say", "One. Two.")]])
        call = make_call(core, clock=clock, speak=FakeSpeak(block=False))
        await call.utterance("status")
        await wait_until(lambda: call.state == "listening" and not call.queue)
        # Speaking ended at clock 0: the window is open until clock 0.3.
        self.assertTrue(call._protected())
        clock.advance(PROTECT_SECONDS - 0.1)
        await call.handle_final("Pi, check the build")  # still in window
        self.assertEqual(core.handled, ["status"])  # dropped: own voice
        clock.advance(0.2)
        self.assertFalse(call._protected())
        await call.handle_final("Pi, check the build")  # window over
        self.assertEqual(core.handled, ["status", "Pi, check the build"])

    async def test_own_voice_never_dispatches(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Ledger(str(Path(tmp) / "ledger.db"))
            pi = FakeWorkLane("pi", "Pi")
            inner = Switchboard(ledger, {"pi": pi}, dispatch_delay=3600)
            spy = SpySwitchboard(inner)
            clock = FakeClock()
            speak = FakeSpeak(block=True)
            call = make_call(spy, clock=clock, speak=speak)
            await call.utterance("status")  # "No tasks yet." -> speaking
            self.assertTrue(await wait_until(lambda: call.state == "speaking"))
            # During speaking: the switchboard's own voice is dropped.
            await call.handle_final("Claude, check the build")
            self.assertEqual(ledger.summary()["tasks"], 0)
            self.assertEqual(pi.dispatch_calls, [])
            self.assertNotIn("Claude, check the build", spy.handled)
            # A stop word passes through.
            await call.handle_final("stop")
            self.assertIn("stop", spy.handled)
            # Within 300 ms of speaking ending: still guarded.
            clock.advance(PROTECT_SECONDS - 0.05)
            await call.handle_final("Pi, check the build")
            self.assertNotIn("Pi, check the build", spy.handled)
            # After the window: normal routing resumes.
            clock.advance(0.1)
            await call.handle_final("Pi, check the build")
            # Routing resumed: a task was created and confirmed.
            self.assertEqual(ledger.summary()["tasks"], 1)
            # The lane hand-off still waits its dispatch delay.
            self.assertEqual(pi.dispatch_calls, [])
            await call.close()

    async def test_headphones_lift_the_guard(self):
        clock = FakeClock()
        speak = FakeSpeak(block=True)
        core = ScriptedCore([[Out("say", "Working on it.")]])
        call = make_call(core, clock=clock, speak=speak)
        call.set_headphones(True)
        await call.utterance("status")
        self.assertTrue(await wait_until(lambda: call.state == "speaking"))
        # With headphones the mic is clean: route while speaking.
        await call.handle_final("Pi, check the build")
        self.assertEqual(core.handled, ["status", "Pi, check the build"])


class RealTimingTest(unittest.IsolatedAsyncioTestCase):
    """The engine sends a final 0.8 s after the words end."""

    async def test_words_begun_while_speaking_are_not_routed_later(self):
        clock, speak = FakeClock(), FakeSpeak(block=True)
        core = ScriptedCore([[Out("say", "One.")]])
        call = make_call(core, clock=clock, speak=speak)
        await call.utterance("status")
        self.assertTrue(await wait_until(lambda: call.state == "speaking"))
        await call.speech_start()
        await call.speech_end()
        clock.advance(2)
        await call.handle_final("Pi, check the build")
        self.assertEqual(core.handled, ["status"])
        await call.speech_start()  # said again, in the quiet
        await call.handle_final("Pi, check the build")
        self.assertEqual(core.handled, ["status", "Pi, check the build"])

    async def test_nothing_is_spoken_over_brian_and_his_words_count(self):
        speak = FakeSpeak(block=True)
        core = ScriptedCore()
        call = make_call(core, speak=speak)
        await call.speech_start()
        await call.deliver([Out("say", "Claude is done.")])
        await asyncio.sleep(0.02)
        self.assertEqual(speak.spoken, [])
        await call.speech_end()
        self.assertTrue(await wait_until(lambda: speak.spoken))
        await call.handle_final("Pi, check the build")
        self.assertEqual(core.handled, ["Pi, check the build"])
        await call.close()

    async def test_interrupted_or_cut_answers_are_shown_not_spoken(self):
        speak, frames = FakeSpeak(block=False), FrameCollector()
        call = make_call(ScriptedCore(), emit=frames, speak=speak)
        turn = call.turn
        await call.interrupt()
        await call.deliver([Out("say", "Claude, task 1, tidy.")], turn)
        await call.deliver([Out("say", "Half an ans", data={"cut": True})])
        await asyncio.sleep(0.02)
        self.assertEqual(speak.spoken, [])
        self.assertEqual([f.get("text") for f in frames.frames],
                         ["Claude, task 1, tidy.", "Half an ans"])

    async def test_stop_also_drops_an_answer_still_to_come(self):
        for how in ("spoken", "button"):
            with self.subTest(how):
                speak, core = FakeSpeak(block=False), GatedCore()
                call = make_call(core, speak=speak)
                asking = asyncio.ensure_future(call.utterance("status"))
                self.assertTrue(await wait_until(lambda: core.handled))
                stopping = asyncio.ensure_future(
                    call.handle_final("Stop.") if how == "spoken" else call.stop_speaking())
                await asyncio.sleep(0.02)
                core.gate.set()
                core.outs = []
                await asyncio.gather(asking, stopping)
                await asyncio.sleep(0.02)
                self.assertEqual(speak.spoken, [])

    async def test_stop_drops_an_answer_waiting_for_brian_to_finish(self):
        speak = FakeSpeak(block=False)
        call = make_call(ScriptedCore(), speak=speak)
        await call.speech_start()
        await call.deliver([Out("say", "A long answer.")])
        call._schedule(call.speech_end())
        await call.handle_final("Stop.")
        await asyncio.sleep(0.02)
        self.assertEqual(speak.spoken, [])

    async def test_no_calls_off_a_task_while_it_is_read_back(self):
        speak, core = FakeSpeak(block=True), ScriptedCore([[Out("say", "Pi, task 1.")]])
        call = make_call(core, speak=speak)
        await call.utterance("Pi, check the build")
        self.assertTrue(await wait_until(lambda: speak.spoken))
        await call.speech_start()
        await call.handle_final("No.")
        more = ["Cancel that, please.", "Cancel it.", "Cancel task 1."]
        for words in more:
            call._protect_until = 9
            await call.handle_final(words)
        for words in ("No tasks yet.", "Cancelled task 1.", "Pi, task 1."):
            call._protect_until = 9
            await call.handle_final(words)  # its own voice
        self.assertEqual(core.handled, ["Pi, check the build", "No.", *more])

    def test_every_way_the_core_hears_no_gets_through(self):
        from switchboard import call, core
        for words in core._NO_WORDS | {"cancel"}:
            self.assertTrue(call._UNDO.fullmatch(words), words)

    async def test_talking_very_long_keeps_the_guard_and_the_state(self):
        speak, core = FakeSpeak(block=True), ScriptedCore()
        call = make_call(core, speak=speak)
        with mock.patch("switchboard.call.TALK_LIMIT", 0.01):
            await call.speech_start()
            await call.deliver([Out("say", "An answer.")])
            self.assertTrue(await wait_until(lambda: speak.spoken))
        await call.handle_final("so that is what I meant")
        self.assertEqual(core.handled, ["so that is what I meant"])
        self.assertEqual(call.state, "speaking")
        await call.handle_final("Claude, delete the old branch")  # an echo
        self.assertEqual(len(core.handled), 1)
        speak.release()
        self.assertTrue(await wait_until(lambda: call.state == "listening"))

    async def test_an_answer_that_lands_as_speaking_ends_is_spoken(self):
        speak = FakeSpeak(block=False)

        async def slow_page(frame):
            await asyncio.sleep(0.02)

        call = make_call(ScriptedCore(), speak=speak, emit=slow_page)
        call._enqueue(Out("say", "One."))
        await call.play()
        self.assertTrue(await wait_until(lambda: speak.spoken and not call.queue))
        call._enqueue(Out("say", "Two."))
        await call.play()
        self.assertTrue(await wait_until(lambda: len(speak.spoken) == 2))

    async def test_losing_the_engine_after_hanging_up_changes_nothing(self):
        frames = FrameCollector()
        core = ScriptedCore([[Out("state", "hang_up", data={"call": "idle"})]])
        call = make_call(core, emit=frames)
        await call.utterance("hang up")
        await call.attach_listen(FakeListen(error=SpeechError(GAVE_UP_MESSAGE)))
        self.assertEqual(call.state, "idle")
        self.assertFalse([f for f in frames.frames if f["type"] == "error"])

    async def test_nothing_is_routed_after_hanging_up(self):
        core = ScriptedCore([[Out("state", "hang_up", data={"call": "idle"})]])
        call = make_call(core)
        await call.utterance("hang up")
        self.assertEqual(call.state, "idle")
        await call.speech_start()
        await call.handle_final("Claude, check the build")
        self.assertEqual(core.handled, ["hang up"])


class EngineLossTest(unittest.IsolatedAsyncioTestCase):
    async def test_lost_listen_engine_falls_back_to_typing(self):
        collector = FrameCollector()
        speak = FakeSpeak(block=False)
        core = ScriptedCore([[Out("say", "Done.")]])
        call = make_call(core, emit=collector, speak=speak)
        listen = FakeListen(error=SpeechError(GAVE_UP_MESSAGE))
        await call.attach_listen(listen)
        # The call stays alive for typing, with a plain message.
        errors = [f for f in collector.frames if f["type"] == "error"]
        self.assertTrue(errors)
        self.assertIn(GAVE_UP_MESSAGE, errors[-1]["message"])
        self.assertEqual(call.state, "listening")
        await call.utterance("status")
        self.assertTrue(await wait_until(lambda: speak.spoken))
        self.assertEqual(speak.spoken[0][1], "Done.")

    async def test_lost_engine_message_never_carries_exception_text(self):
        collector = FrameCollector()
        call = make_call(ScriptedCore(), emit=collector)
        listen = FakeListen(error=RuntimeError("/home/brian/secret path"))
        await call.attach_listen(listen)
        errors = [f for f in collector.frames if f["type"] == "error"]
        self.assertTrue(errors)
        self.assertNotIn("secret", errors[-1]["message"])
        self.assertIn("type instead", errors[-1]["message"])

    async def test_lost_speak_engine_falls_back_to_typing(self):
        class BrokenSpeak(FakeSpeak):
            async def speak(self, id, text, lane=None):
                self.spoken.append((id, text, lane))
                raise SpeechError(GAVE_UP_MESSAGE)

        collector = FrameCollector()
        speak = BrokenSpeak(block=False)
        core = ScriptedCore([[Out("say", "One. Two.")]])
        call = make_call(core, emit=collector, speak=speak)
        await call.utterance("status")
        await wait_until(lambda: call.state == "listening")
        errors = [f for f in collector.frames if f["type"] == "error"]
        self.assertTrue(errors)
        self.assertIn(GAVE_UP_MESSAGE, errors[-1]["message"])
        # Typing still works after the engine is lost.
        await call.utterance("status")
        self.assertEqual(core.handled, ["status", "status"])


if __name__ == "__main__":
    unittest.main()