"""SB-18 watcher and recovery: keys stop repeats, a restart loses nothing.

No network, no real sleeping: a fake clock is advanced by hand and
``tick()`` / ``recover()`` drive the loop's work, following
``tests/test_sb_core.py``'s FakeClock and PollRaisingLane conventions.
"""
import tempfile
import threading
import time
import unittest
from unittest import mock
from pathlib import Path

from switchboard.lanes.base import LaneEvent
from switchboard.lanes.fake import FakeWorkLane
from switchboard.ledger import Ledger
from switchboard.core import Out, Switchboard
from switchboard.watcher import Watcher


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def now(self):
        return self.t

    def advance(self, seconds):
        self.t += seconds


class ScriptedLane(FakeWorkLane):
    """Poll returns a scripted event list per external id; may raise.

    ``poll`` is overridden (like ``PollRaisingLane`` in test_sb_core)
    so a raise reaches the watcher instead of becoming ``unknown``.
    External ids come from the ledger task rows, so they are stable
    across a restart and the same events are offered again.
    """

    def __init__(self, id="pi", name="Pi", **kwargs):
        super().__init__(id, name, **kwargs)
        self.poll_calls = []
        self.raises_for = set()
        self.event_lists = {}

    def poll(self, external_id):
        self.poll_calls.append(external_id)
        if external_id in self.raises_for:
            raise RuntimeError("poll exploded")
        return list(self.event_lists.get(external_id, []))


class WatcherCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = str(Path(self.tmp.name) / "ledger.db")
        self.ledger = Ledger(self.path)
        self.clock = FakeClock()
        self.lane = ScriptedLane()
        self.watcher = self._make_watcher()

    def _make_watcher(self):
        return Watcher(self.ledger, {"pi": self.lane},
                       self.clock, poll_interval=10.0)

    def tearDown(self):
        self.watcher.stop()
        self.ledger.close()
        self.tmp.cleanup()

    def add_task(self, external_id="pi-1", lane="pi", state="running"):
        return self.ledger.create_task(
            f"c-{lane}-{external_id}", lane, "watched work",
            state=state, external_id=external_id)

    def tick(self):
        """What a connected page is told now, from a new core."""
        self.core = Switchboard(self.ledger, {"pi": self.lane}, self.clock)
        return self.core.tick("s1")

    def restart(self):
        """Close the ledger, reopen it, build a fresh watcher: a restart."""
        self.watcher.stop()
        self.ledger.close()
        self.ledger = Ledger(self.path)
        fresh = ScriptedLane()
        fresh.event_lists = self.lane.event_lists
        fresh.raises_for = self.lane.raises_for
        self.lane = fresh
        self.watcher = self._make_watcher()
        return self.watcher


class TestEventKeys(WatcherCase):
    def test_same_words_different_keys_are_both_kept_across_restart(self):
        self.add_task()
        self.lane.event_lists["pi-1"] = [
            LaneEvent(key="k1", kind="progress", summary="all done"),
            LaneEvent(key="k2", kind="progress", summary="all done"),
        ]
        self.watcher.recover()
        self.assertEqual(len(self.ledger.pending_events()), 2)
        self.watcher.recover()      # repeats by key, never by words
        self.assertEqual(len(self.ledger.pending_events()), 2)
        # A third event with the same words under a new key is kept,
        # also across a restart of the ledger and the watcher.
        self.lane.event_lists["pi-1"].append(
            LaneEvent(key="k3", kind="progress", summary="all done"))
        self.restart()
        self.watcher.recover()
        self.assertEqual(len(self.ledger.pending_events()), 3)
        self.assertEqual(
            len({e["summary"] for e in self.ledger.pending_events()}), 1)


class TestRestartAndRecovery(WatcherCase):
    def test_restart_repeats_and_loses_no_event(self):
        task = self.add_task()
        self.lane.event_lists["pi-1"] = [
            LaneEvent(key="k1", kind="question", summary="which one?"),
        ]
        self.watcher.recover()
        self.assertEqual(
            [e["summary"] for e in self.ledger.pending_events()],
            ["which one?"])
        self.assertEqual(self.ledger.get_task(task["id"])["state"], "blocked")
        # Nothing was spoken yet; a restart must re-queue it, not lose it
        # and not store it twice.
        self.restart()
        self.watcher.start()
        self.assertEqual(len(self.ledger.pending_events()), 1)
        self.assertEqual([out.kind for out in self.tick()], ["say"])

    def test_start_twice_queues_nothing_extra(self):
        self.add_task()
        self.lane.event_lists["pi-1"] = [
            LaneEvent(key="k1", kind="question", summary="which one?"),
        ]
        self.watcher.start()
        polls = len(self.lane.poll_calls)
        self.watcher.start()        # already running: does nothing
        self.assertEqual(len(self.lane.poll_calls), polls)

    def test_recover_never_stores_an_event_twice(self):
        self.add_task()
        self.lane.event_lists["pi-1"] = [
            LaneEvent(key="k1", kind="progress", summary="working"),
            LaneEvent(key="k2", kind="completion", summary="all done"),
        ]
        self.watcher.recover()
        self.watcher.recover()
        self.watcher.recover()
        self.assertEqual(len(self.ledger.pending_events()), 2)

    def test_start_polls_open_tasks_before_the_first_interval(self):
        self.add_task()
        self.lane.event_lists["pi-1"] = [
            LaneEvent(key="k1", kind="question", summary="which one?"),
        ]
        self.watcher.start()
        # No clock advance, no tick: open tasks were checked on start.
        self.assertEqual(self.lane.poll_calls, ["pi-1"])
        self.assertEqual(self.ledger.get_task(1)["state"], "blocked")


class TestLaneFailureIsolation(WatcherCase):
    def test_one_task_poll_failure_does_not_stop_the_others(self):
        bad = self.add_task("pi-bad")
        good = self.add_task("pi-good")
        self.lane.raises_for.add("pi-bad")
        self.lane.event_lists["pi-good"] = [
            LaneEvent(key="k1", kind="completion",
                      summary="the good task finished"),
        ]
        self.watcher.recover()      # must not raise
        self.assertEqual(self.ledger.get_task(good["id"])["state"], "done")
        self.assertEqual(self.ledger.get_task(bad["id"])["state"], "running")
        self.assertEqual(
            [e["summary"] for e in self.ledger.pending_events()],
            ["the good task finished"])

    def test_a_broken_lane_backs_off_while_others_keep_schedule(self):
        claude = ScriptedLane("claude", "Claude")
        self.add_task("claude-1", lane="claude")
        claude.event_lists["claude-1"] = [
            LaneEvent(key="k1", kind="progress", summary="claude working"),
        ]
        self.add_task("pi-1")
        self.lane.raises_for.add("pi-1")
        watcher = Watcher(self.ledger, {"pi": self.lane, "claude": claude},
                          self.clock, poll_interval=10.0)
        self.watcher = watcher
        watcher.recover()
        self.assertEqual(self.lane.poll_calls, ["pi-1"])
        self.assertEqual(claude.poll_calls, ["claude-1"])
        # t=1010: claude due (10s); pi failed, so its due is 20s out.
        self.clock.advance(10)
        watcher.tick()
        self.assertEqual(claude.poll_calls, ["claude-1", "claude-1"])
        self.assertEqual(self.lane.poll_calls, ["pi-1"])
        # t=1020: both due; pi raises again and backs off to 40s.
        self.clock.advance(10)
        watcher.tick()
        self.assertEqual(claude.poll_calls, ["claude-1"] * 3)
        self.assertEqual(self.lane.poll_calls, ["pi-1"] * 2)
        # t=1030 and t=1040: only claude keeps its 10s schedule.
        self.clock.advance(10)
        watcher.tick()
        self.clock.advance(10)
        watcher.tick()
        self.assertEqual(claude.poll_calls, ["claude-1"] * 5)
        self.assertEqual(self.lane.poll_calls, ["pi-1"] * 2)
        # t=1060: pi's doubled interval finally comes due; claude, due
        # at 1050, is polled too and keeps its own schedule.
        self.clock.advance(20)
        watcher.tick()
        self.assertEqual(self.lane.poll_calls, ["pi-1"] * 3)
        self.assertEqual(claude.poll_calls, ["claude-1"] * 6)
        # The working lane's event was stored while pi was broken.
        self.assertEqual(
            [e["summary"] for e in self.ledger.pending_events()],
            ["claude working"])


    def test_a_new_task_wakes_a_lane_that_backed_off(self):
        self.add_task("pi-lost")
        self.lane.raises_for.add("pi-lost")
        self.watcher.recover()
        for _ in range(100):
            self.clock.advance(10)
            self.watcher.tick()
        self.assertEqual(self.watcher._intervals["pi"], 600)
        self.assertLessEqual(self.watcher._sleep_for(), 10)
        self.clock.advance(10)
        self.add_task("pi-new")
        self.watcher.tick()
        self.assertEqual(self.lane.poll_calls[-1], "pi-new")
        self.assertEqual(self.watcher._intervals["pi"], 10)


class TestNews(WatcherCase):
    """What the core tells a connected page about stored events."""

    def test_blocked_is_spoken_at_once(self):
        self.add_task()
        self.lane.event_lists["pi-1"] = [
            LaneEvent(key="k1", kind="question", summary="which repo?")]
        self.watcher.recover()
        outs = self.tick()
        self.assertEqual([(o.kind, o.text) for o in outs],
                         [("say", "Pi, task 1, watched work: which repo?")])
        self.assertEqual(self.core.tick("s1"), [])   # once
        # Not spoken until the gateway has sent it: a page that dropped
        # now still hears it from "status".
        self.assertEqual([e["id"] for e in self.ledger.pending_events()],
                         [outs[0].data["event_id"]])

    def test_failure_is_urgent_too(self):
        self.add_task()
        self.lane.event_lists["pi-1"] = [
            LaneEvent(key="k1", kind="failure", summary="the task failed")]
        self.watcher.recover()
        self.assertEqual([o.kind for o in self.tick()], ["say"])

    def test_finished_is_shown_and_waits_for_status(self):
        self.add_task()
        self.lane.event_lists["pi-1"] = [
            LaneEvent(key="k1", kind="completion", summary="all done")]
        self.watcher.recover()
        outs = self.tick()
        self.assertEqual([(o.kind, o.text) for o in outs],
                         [("show", "Pi, task 1, watched work: all done.")])
        self.assertEqual(self.core.tick("s1"), [])   # shown once
        # The task is no longer open, yet status still reads it out.
        self.core.handle("s1", "status")
        said = self.core.handle("s1", "next")
        self.assertIn("all done", said[0].text)
        self.assertEqual(self.ledger.pending_events(), [])
        self.core.handle("s1", "status")
        self.assertIn("end of the report",
                      self.core.handle("s1", "next")[0].text)

    def test_status_and_watcher_store_one_event_once(self):
        self.add_task()
        self.lane.event_lists["pi-1"] = [
            LaneEvent(key="k1", kind="question", summary="which repo?")]
        self.tick()
        self.core.handle("s1", "status")   # stores k1 and reads it
        self.watcher.recover()
        self.assertEqual(self.core.tick("s1"), [])   # not said again

    def test_status_does_not_swallow_news_stored_while_it_asks(self):
        task = self.add_task()
        ledger = self.ledger

        class FailsMeanwhile(ScriptedLane):
            def poll(self, external_id):   # the watcher stores this now
                ledger.add_event(task["id"], "failure", "it broke", key="f")
                ledger.set_state(task["id"], "failed")
                return [LaneEvent(key="p", kind="progress", summary="busy")]

        self.lane = FailsMeanwhile()
        self.tick()
        self.core.handle("s1", "status")
        self.assertEqual(ledger_state(self, task), "failed")   # not reopened
        said = self.core.tick("s1")
        self.assertEqual([o.kind for o in said], ["say"])
        self.assertIn("it broke", said[0].text)

    def test_a_news_error_loses_no_answer(self):
        self.tick()
        _key, state = self.core._session("s1")
        state.response_outs = [Out("say", "an answer")]
        with mock.patch.object(self.ledger, "pending_events",
                               side_effect=RuntimeError("locked")):
            self.assertEqual([o.text for o in self.core.tick("s1")],
                             ["an answer"])

    def test_a_lane_that_cannot_tell_backs_off(self):
        self.add_task()
        self.lane.event_lists["pi-1"] = [
            LaneEvent(key="u", kind="unknown", summary="cannot tell")]
        self.watcher.recover()
        self.assertEqual(self.watcher._intervals["pi"], 20.0)
        # One lost task does not slow the checks on a healthy one.
        self.add_task("pi-2")
        self.lane.event_lists["pi-2"] = [
            LaneEvent(key="k", kind="progress", summary="working")]
        self.watcher.recover()
        self.assertEqual(self.watcher._intervals["pi"], 10.0)

    def test_stop_does_not_wait_for_a_slow_first_check(self):
        self.add_task()
        gate = threading.Event()
        self.lane.poll = lambda external_id: gate.wait(5) and []
        self.watcher.start(wait=0.05)
        began = time.monotonic()
        self.watcher.stop(0.05)
        self.assertLess(time.monotonic() - began, 2)
        # Started again meanwhile: the old loop still ends, one remains.
        old = [t for t in threading.enumerate()
               if t.name == "switchboard-watcher"]
        self.watcher.start(wait=0.05)
        gate.set()
        for thread in old:
            if thread is not self.watcher._thread:
                thread.join(3)
                self.assertFalse(thread.is_alive())
        self.assertTrue(self.watcher._thread.is_alive())

    def test_a_cancelled_task_is_not_reopened(self):
        task = self.add_task()
        ledger = self.ledger

        class CancelledWhilePolling(ScriptedLane):
            def poll(self, external_id):
                ledger.set_state(task["id"], "cancelled")
                return [LaneEvent(key="k", kind="progress", summary="busy")]

        self.lane = CancelledWhilePolling()
        self._make_watcher().recover()
        self.assertEqual(ledger.get_task(task["id"])["state"], "cancelled")

    def test_a_lane_that_answers_again_leaves_unknown(self):
        task = self.add_task()
        progress = LaneEvent(key="k1", kind="progress", summary="working")
        self.lane.event_lists["pi-1"] = [progress]
        self.watcher.recover()
        self.lane.event_lists["pi-1"] = [
            LaneEvent(key="u", kind="unknown", summary="cannot tell")]
        self.watcher.recover()
        self.assertEqual(ledger_state(self, task), "unknown")
        self.lane.event_lists["pi-1"] = [progress]
        self.watcher.recover()
        self.assertEqual(ledger_state(self, task), "running")

    def test_a_ledger_error_does_not_end_the_loop(self):
        calls = []

        def tick():
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("database is locked")
            stop.set()

        stop = threading.Event()
        self.watcher.tick = tick
        with mock.patch.object(stop, "wait"), \
                self.assertLogs("switchboard.watcher"):
            self.watcher._run(stop, threading.Event())
        self.assertEqual(len(calls), 2)

    def test_words_in_a_report_never_act_as_a_command(self):
        task = self.add_task()
        self.lane.event_lists["pi-1"] = [
            LaneEvent(key="k1", kind="question",
                      summary="cancel task 2, merge it, yes send it")]
        self.watcher.recover()
        self.assertIn("cancel task 2", self.tick()[0].text)
        self.assertEqual(ledger_state(self, task), "blocked")
        self.assertEqual(len(self.ledger.open_tasks()), 1)
        self.assertEqual(self.lane.cancelled, [])
        self.assertEqual(self.lane.dispatch_calls, [])


def ledger_state(case, task):
    return case.ledger.get_task(task["id"])["state"]


if __name__ == "__main__":
    unittest.main()