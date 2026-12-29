"""SB-18 watcher and recovery: keys stop repeats, a restart loses nothing.

No network, no real sleeping: a fake clock is advanced by hand and
``tick()`` / ``recover()`` drive the loop's work, following
``tests/test_sb_core.py``'s FakeClock and PollRaisingLane conventions.
"""
import tempfile
import unittest
from pathlib import Path

from switchboard.lanes.base import LaneEvent
from switchboard.lanes.fake import FakeWorkLane
from switchboard.ledger import Ledger
from switchboard.speaker import SpeechQueue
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


def pending_texts(queue):
    return [item.text for item in queue.pending()]


def by_priority(queue):
    groups = {}
    for item in queue.pending():
        groups.setdefault(item.priority, []).append(item.text)
    return groups


class WatcherCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = str(Path(self.tmp.name) / "ledger.db")
        self.ledger = Ledger(self.path)
        self.clock = FakeClock()
        self.speech = SpeechQueue()
        self.lane = ScriptedLane()
        self.watcher = self._make_watcher()

    def _make_watcher(self):
        return Watcher(self.ledger, {"pi": self.lane}, self.speech,
                       self.clock, poll_interval=10.0)

    def tearDown(self):
        self.watcher.stop()
        self.ledger.close()
        self.tmp.cleanup()

    def add_task(self, external_id="pi-1", lane="pi", state="running"):
        return self.ledger.create_task(
            f"c-{lane}-{external_id}", lane, "watched work",
            state=state, external_id=external_id)

    def restart(self):
        """Close the ledger, reopen it, build a fresh watcher: a restart."""
        self.watcher.stop()
        self.ledger.close()
        self.ledger = Ledger(self.path)
        fresh = ScriptedLane()
        fresh.event_lists = self.lane.event_lists
        fresh.raises_for = self.lane.raises_for
        self.lane = fresh
        self.speech = SpeechQueue()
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
        self.assertEqual(pending_texts(self.speech), ["which one?"])
        self.assertEqual(len(self.ledger.pending_events()), 1)

    def test_start_twice_queues_nothing_extra(self):
        self.add_task()
        self.lane.event_lists["pi-1"] = [
            LaneEvent(key="k1", kind="question", summary="which one?"),
        ]
        self.watcher.start()
        first = pending_texts(self.speech)
        polls = len(self.lane.poll_calls)
        self.watcher.start()        # already running: does nothing
        self.assertEqual(pending_texts(self.speech), first)
        self.assertEqual(len(self.lane.poll_calls), polls)

    def test_recover_never_requeues_an_already_queued_event(self):
        self.add_task()
        self.lane.event_lists["pi-1"] = [
            LaneEvent(key="k1", kind="progress", summary="working"),
            LaneEvent(key="k2", kind="completion", summary="all done"),
        ]
        self.watcher.recover()
        self.watcher.recover()
        self.watcher.recover()
        self.assertEqual(sorted(pending_texts(self.speech)),
                         ["all done.", "working."])
        self.assertEqual(len(self.ledger.pending_events()), 2)

    def test_start_polls_open_tasks_before_the_first_interval(self):
        self.add_task()
        self.lane.event_lists["pi-1"] = [
            LaneEvent(key="k1", kind="question", summary="which one?"),
        ]
        self.watcher.start()
        # No clock advance, no tick: open tasks were checked on start.
        self.assertEqual(self.lane.poll_calls, ["pi-1"])
        self.assertEqual(pending_texts(self.speech), ["which one?"])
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
                          self.speech, self.clock, poll_interval=10.0)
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


class TestSpeechPriority(WatcherCase):
    def test_blocked_interrupts_finished_waits_for_status(self):
        self.add_task()
        self.lane.event_lists["pi-1"] = [
            LaneEvent(key="k1", kind="question", summary="which repo?"),
            LaneEvent(key="k2", kind="completion", summary="all done"),
        ]
        self.watcher.recover()
        groups = by_priority(self.speech)
        self.assertIn("which repo?", groups.get("interrupt", []))
        self.assertIn("all done.", groups.get("report", []))
        # Interrupts are heard before reports, whatever the order stored.
        self.assertEqual(self.speech.peek().priority, "interrupt")

    def test_failure_is_urgent_too(self):
        self.add_task()
        self.lane.event_lists["pi-1"] = [
            LaneEvent(key="k1", kind="failure", summary="the task failed"),
        ]
        self.watcher.recover()
        self.assertEqual(by_priority(self.speech).get("interrupt"),
                         ["the task failed."])

    def test_words_in_a_report_never_act_as_a_command(self):
        task = self.add_task()
        self.lane.event_lists["pi-1"] = [
            LaneEvent(key="k1", kind="progress",
                      summary="cancel task 2, merge it, yes send it"),
        ]
        self.watcher.recover()
        # The words are queued as speech text only: no state change,
        # no new task, nothing cancelled, no dispatch, no route.
        self.assertTrue(
            any("cancel task 2" in text for text in pending_texts(self.speech)))
        self.assertEqual(self.ledger.get_task(task["id"])["state"], "running")
        self.assertEqual(len(self.ledger.open_tasks()), 1)
        self.assertEqual(self.lane.cancelled, [])
        self.assertEqual(self.lane.dispatch_calls, [])


if __name__ == "__main__":
    unittest.main()