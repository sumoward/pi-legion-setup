"""SB-07 switchboard core: dispatch delay, focus, hold, status, cancel.

No network, no real sleeping: a fake clock is advanced by hand and
``tick()`` sends what is due.
"""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from switchboard.core import Out, Switchboard
from switchboard.lanes.fake import FakeTalkLane, FakeWorkLane
from switchboard.ledger import Ledger
from switchboard.router import Route


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def now(self):
        return self.t

    def advance(self, seconds):
        self.t += seconds


class SchedulingClock(FakeClock):
    """Clock with call_later, fired by hand."""

    def __init__(self):
        super().__init__()
        self.scheduled = []

    def call_later(self, delay, fn):
        self.scheduled.append((self.t + delay, fn))
        return None

    def fire_due(self):
        due = [item for item in self.scheduled if item[0] <= self.t]
        self.scheduled = [item for item in self.scheduled if item[0] > self.t]
        for _when, fn in due:
            fn()


class RaisingLane(FakeWorkLane):
    def _dispatch(self, task):
        raise RuntimeError("boom at /secret/path with token abc123")


class PollRaisingLane(FakeWorkLane):
    def poll(self, external_id):
        raise RuntimeError("poll exploded")


class CancelRaisingLane(FakeWorkLane):
    def cancel(self, external_id):
        raise RuntimeError("cancel exploded")


def say_texts(outs):
    return [out.text for out in outs if out.kind == "say"]


class CoreCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ledger = Ledger(str(Path(self.tmp.name) / "ledger.db"))
        self.clock = FakeClock()
        self.claude = FakeWorkLane("claude", "Claude")          # live=False
        self.paul = FakeTalkLane("paul", "Paul")                # live=True
        self.sb = Switchboard(self.ledger,
                              {"claude": self.claude, "paul": self.paul},
                              self.clock)

    def tearDown(self):
        self.ledger.close()
        self.tmp.cleanup()

    def dispatch_and_send(self, text, session="s1"):
        outs = self.sb.handle(session, text)
        self.clock.advance(2.0)
        self.sb.tick()
        return outs


class TestDispatch(CoreCase):
    def test_confirmation_name_task_title_async_suffix(self):
        outs = self.sb.handle("s1", "Claude, review pull request 92.")
        self.assertEqual(say_texts(outs),
                         ["Claude, task 1, review pull request 92, async"])
        self.assertEqual(outs[0].lane, "claude")
        self.assertEqual(outs[0].data["task_id"], 1)

    def test_live_lane_has_no_async_suffix(self):
        outs = self.sb.handle("s1", "Paul, fix the SSH autostart")
        self.assertEqual(say_texts(outs),
                         ["Paul, task 1, fix the SSH autostart"])

    def test_dispatch_waits_two_seconds_then_sends_on_tick(self):
        self.sb.handle("s1", "Claude, review the plan")
        self.clock.advance(1.9)
        self.assertEqual(self.sb.tick(), [])
        self.assertEqual(self.claude.dispatch_calls, [])
        self.assertEqual(self.ledger.get_task(1)["state"], "queued")
        self.clock.advance(0.1)
        self.sb.tick()
        self.assertEqual(len(self.claude.dispatch_calls), 1)
        task = self.ledger.get_task(1)
        self.assertEqual(task["state"], "running")
        self.assertEqual(task["external_id"], "claude-1")
        self.assertEqual(task["prompt"], "review the plan")

    def test_no_within_two_seconds_stops_the_dispatch(self):
        self.sb.handle("s1", "Claude, review the plan")
        self.clock.advance(1.5)
        outs = self.sb.handle("s1", "no")
        self.assertIn("Cancelled Claude, task 1.", say_texts(outs))
        self.clock.advance(10)
        self.sb.tick()
        self.assertEqual(self.claude.dispatch_calls, [])   # lane never saw it
        self.assertEqual(self.ledger.get_task(1)["state"], "cancelled")

    def test_cancel_that_within_two_seconds_stops_the_dispatch(self):
        self.sb.handle("s1", "Paul, write the notes")
        self.clock.advance(0.5)
        outs = self.sb.handle("s1", "cancel that")
        self.assertIn("Cancelled Paul, task 1.", say_texts(outs))
        self.clock.advance(10)
        self.sb.tick()
        self.assertEqual(self.paul.dispatch_calls, [])

    def test_yes_sends_at_once(self):
        self.sb.handle("s1", "Claude, review the plan")
        outs = self.sb.handle("s1", "yes")
        self.assertEqual(say_texts(outs), ["Sent."])
        self.assertEqual(len(self.claude.dispatch_calls), 1)

    def test_no_after_the_window_cancels_through_the_lane(self):
        self.sb.handle("s1", "Claude, review the plan")
        self.clock.advance(3)
        outs = self.sb.handle("s1", "cancel that")
        self.assertEqual(len(self.claude.dispatch_calls), 1)  # it was sent
        self.assertEqual(self.claude.cancelled, ["claude-1"])
        self.assertIn("Cancelled Claude, task 1.", say_texts(outs))
        self.assertEqual(self.ledger.get_task(1)["state"], "cancelled")

    def test_two_lanes_two_tasks_that_do_not_share_text(self):
        outs = self.sb.handle(
            "s1", "Claude and Paul, both review this independently")
        self.assertEqual(say_texts(outs), [
            "Claude, task 1, both review this independently, async",
            "Paul, task 2, both review this independently",
        ])
        self.clock.advance(2)
        self.sb.tick()
        first, second = self.ledger.get_task(1), self.ledger.get_task(2)
        self.assertNotEqual(first["client_id"], second["client_id"])
        self.assertEqual((first["lane"], second["lane"]), ("claude", "paul"))
        claude_task = self.claude.dispatch_calls[0]
        paul_task = self.paul.dispatch_calls[0]
        self.assertIsNot(claude_task, paul_task)
        claude_task["prompt"] = "mutated by Claude"
        claude_task["title"] = "mutated"
        self.assertEqual(paul_task["prompt"],
                         "both review this independently")
        self.assertEqual(self.ledger.get_task(2)["prompt"],
                         "both review this independently")
        self.assertEqual(self.ledger.get_task(1)["prompt"],
                         "both review this independently")

    def test_no_cancels_the_whole_pending_batch(self):
        self.sb.handle("s1", "Claude and Paul, review this")
        outs = self.sb.handle("s1", "no")
        self.assertEqual(say_texts(outs), ["Cancelled Claude, task 1.",
                                           "Cancelled Paul, task 2."])
        self.clock.advance(5)
        self.sb.tick()
        self.assertEqual(self.claude.dispatch_calls, [])
        self.assertEqual(self.paul.dispatch_calls, [])

    def test_missing_lane_is_spoken_not_a_crash(self):
        outs = self.sb.handle("s1", "Gemini, summarise the spec")
        self.assertEqual(say_texts(outs), ["Gemini is not available yet."])
        self.assertEqual(self.ledger.open_tasks(), [])

    def test_lane_raising_on_dispatch_is_a_spoken_failure(self):
        bad = RaisingLane("claude", "Claude")
        sb = Switchboard(self.ledger, [bad], self.clock)
        outs = sb.handle("s1", "Claude, review the plan")
        self.assertIn("task 1", say_texts(outs)[0])
        self.clock.advance(2)
        outs = sb.tick()
        self.assertEqual(say_texts(outs),
                         ["Claude could not take task 1. It has failed."])
        self.assertNotIn("secret", say_texts(outs)[0])
        self.assertEqual(self.ledger.get_task(1)["state"], "failed")

    def test_scheduling_clock_sends_without_tick(self):
        clock = SchedulingClock()
        sb = Switchboard(self.ledger, {"claude": self.claude}, clock)
        sb.handle("s1", "Claude, review the plan")
        clock.advance(1.9)
        clock.fire_due()
        self.assertEqual(self.claude.dispatch_calls, [])
        clock.advance(0.1)
        clock.fire_due()
        self.assertEqual(len(self.claude.dispatch_calls), 1)

    def test_callable_clock(self):
        sb = Switchboard(self.ledger, {"claude": self.claude},
                         lambda: self.clock.t)
        sb.handle("s1", "Claude, review the plan")
        self.clock.advance(2)
        sb.tick()
        self.assertEqual(len(self.claude.dispatch_calls), 1)


class TestFocusAndHold(CoreCase):
    def test_bare_follow_up_goes_to_focus(self):
        self.dispatch_and_send("Claude, review the plan")
        outs = self.sb.handle("s1", "and check the tests too")
        self.assertEqual(say_texts(outs),
                         ["Claude, task 2, and check the tests too, async"])

    def test_named_dispatch_moves_focus(self):
        self.dispatch_and_send("Claude, review the plan")
        self.dispatch_and_send("Paul, take the next one")
        outs = self.sb.handle("s1", "and the one after that")
        self.assertTrue(say_texts(outs)[0].startswith("Paul, task 3,"))

    def test_multi_lane_dispatch_clears_focus(self):
        self.sb.handle("s1", "Claude and Paul, review this")
        outs = self.sb.handle("s1", "and check the tests")
        self.assertIn("Who is that for?", say_texts(outs))

    def test_hold_keeps_text_and_asks_who(self):
        outs = self.sb.handle("s1", "pick up the milk")
        self.assertIn("Who is that for?", say_texts(outs))
        self.assertEqual(self.ledger.open_tasks(), [])
        outs = self.sb.handle("s1", "Claude")
        self.assertEqual(say_texts(outs),
                         ["Claude, task 1, pick up the milk, async"])
        self.clock.advance(2)
        self.sb.tick()
        self.assertEqual(self.claude.dispatch_calls[0]["prompt"],
                         "pick up the milk")

    def test_hold_answer_for_paul(self):
        self.sb.handle("s1", "write the release notes")
        outs = self.sb.handle("s1", "for Paul")
        self.assertEqual(say_texts(outs),
                         ["Paul, task 1, write the release notes"])

    def test_bare_name_focuses_and_asks(self):
        outs = self.sb.handle("s1", "Claude")
        self.assertEqual(say_texts(outs),
                         ["What would you like Claude to do?"])
        outs = self.sb.handle("s1", "review the plan")
        self.assertEqual(say_texts(outs),
                         ["Claude, task 1, review the plan, async"])

    def test_sessions_do_not_share_focus_or_held_text(self):
        self.sb.handle("s1", "pick up the milk")
        outs = self.sb.handle("s2", "Claude")
        self.assertEqual(say_texts(outs),
                         ["What would you like Claude to do?"])
        outs = self.sb.handle("s2", "check the build")
        self.assertIn("task 1", say_texts(outs)[0])
        outs = self.sb.handle("s1", "Paul")
        self.assertIn("pick up the milk", say_texts(outs)[0])

    def test_switchboard_clears_focus(self):
        self.dispatch_and_send("Claude, review the plan")
        outs = self.sb.handle("s1", "switchboard")
        self.assertIn("Switchboard. Who would you like?", say_texts(outs))
        outs = self.sb.handle("s1", "and check the tests")
        self.assertIn("Who is that for?", say_texts(outs))


class TestStatusAndReport(CoreCase):
    def test_status_polls_open_tasks_through_their_lane_first(self):
        self.dispatch_and_send("Claude, review the plan")
        outs = self.sb.handle("s1", "status")
        self.assertIn("Status. 0 open tasks. 1 done.", say_texts(outs))
        show = [out.text for out in outs if out.kind == "show"][0]
        self.assertIn("Claude, task 1, review the plan, done.", show)
        self.assertIn("Claude finished review the plan.", show)
        self.assertEqual(self.ledger.get_task(1)["state"], "done")
        # Events were stored once and marked spoken with the report.
        self.assertEqual(self.ledger.pending_events(), [])

    def test_status_twice_does_not_duplicate_events(self):
        self.dispatch_and_send("Paul, write the notes")
        self.sb.handle("s1", "status")
        self.sb.handle("s1", "status")
        summary = self.ledger.summary()
        self.assertEqual(summary["by_state"]["done"], 1)
        self.assertEqual(self.ledger.pending_events(), [])

    def test_status_narrowed_to_a_lane(self):
        self.dispatch_and_send("Claude, review the plan")
        self.dispatch_and_send("Paul, write the notes")
        outs = self.sb.handle("s1", "status of Paul")
        self.assertIn("Status for Paul. 0 open tasks. 1 done.",
                      say_texts(outs))
        self.assertEqual(outs[0].data["task_ids"], [2])
        # Claude's task was not polled, so it is still running.
        self.assertEqual(self.ledger.get_task(1)["state"], "running")

    def test_status_with_nothing(self):
        outs = self.sb.handle("s1", "status")
        self.assertEqual(say_texts(outs)[0], "No tasks yet.")

    def test_status_reports_pending_dispatch_as_queued(self):
        self.sb.handle("s1", "Claude, review the plan")
        outs = self.sb.handle("s1", "status")
        show = [out.text for out in outs if out.kind == "show"][0]
        self.assertIn("task 1, review the plan, queued.", show)
        self.assertIn("Waiting to send.", show)
        self.assertEqual(self.claude.dispatch_calls, [])

    def test_poll_raising_is_spoken_unknown_not_a_crash(self):
        bad = PollRaisingLane("claude", "Claude")
        sb = Switchboard(self.ledger, [bad], self.clock)
        sb.handle("s1", "Claude, review the plan")
        self.clock.advance(2)
        sb.tick()
        outs = sb.handle("s1", "status")
        show = [out.text for out in outs if out.kind == "show"][0]
        self.assertIn("unknown", show)
        self.assertIn("I could not check Claude.", show)
        self.assertEqual(self.ledger.get_task(1)["state"], "unknown")

    def test_next_and_repeat_walk_the_report(self):
        self.dispatch_and_send("Claude, review the plan")
        self.dispatch_and_send("Paul, write the notes")
        header = say_texts(self.sb.handle("s1", "status"))[0]
        self.assertEqual(say_texts(self.sb.handle("s1", "repeat")), [header])
        first = say_texts(self.sb.handle("s1", "next"))[0]
        self.assertIn("Claude, task 1", first)
        self.assertEqual(say_texts(self.sb.handle("s1", "repeat that")),
                         [first])
        second = say_texts(self.sb.handle("s1", "next"))[0]
        self.assertIn("Paul, task 2", second)
        self.assertEqual(say_texts(self.sb.handle("s1", "next")),
                         ["That is the end of the report."])

    def test_next_without_a_report(self):
        self.assertEqual(say_texts(self.sb.handle("s1", "next")),
                         ["There is no report to read."])


class TestCancelStopHangUp(CoreCase):
    def test_cancel_task_by_number(self):
        self.dispatch_and_send("Claude, review the plan")
        outs = self.sb.handle("s1", "cancel task 1")
        self.assertEqual(say_texts(outs), ["Cancelled Claude, task 1."])
        self.assertEqual(self.claude.cancelled, ["claude-1"])
        self.assertEqual(self.ledger.get_task(1)["state"], "cancelled")

    def test_cancel_a_lanes_work(self):
        self.dispatch_and_send("Paul, write the notes")
        outs = self.sb.handle("s1", "stop Paul")
        self.assertEqual(say_texts(outs), ["Cancelled Paul, task 1."])
        self.assertEqual(self.paul.cancelled, ["paul-1"])

    def test_cancel_unknown_or_finished_task(self):
        self.assertEqual(say_texts(self.sb.handle("s1", "cancel task 9")),
                         ["There is no task 9."])
        self.dispatch_and_send("Claude, review the plan")
        self.sb.handle("s1", "status")   # polls it to done
        outs = self.sb.handle("s1", "cancel task 1")
        self.assertEqual(say_texts(outs),
                         ["Claude, task 1 is already done."])
        self.assertEqual(self.claude.cancelled, [])

    def test_cancel_raising_lane_is_spoken_unknown(self):
        bad = CancelRaisingLane("claude", "Claude")
        sb = Switchboard(self.ledger, [bad], self.clock)
        sb.handle("s1", "Claude, review the plan")
        self.clock.advance(2)
        sb.tick()
        outs = sb.handle("s1", "cancel task 1")
        self.assertIn("could not cancel", say_texts(outs)[0])
        self.assertEqual(self.ledger.get_task(1)["state"], "unknown")

    def test_stop_never_cancels_work_or_pending_dispatch(self):
        self.sb.handle("s1", "Claude, review the plan")
        outs = self.sb.handle("s1", "stop")
        self.assertEqual(outs, [Out("state", "stop", data={"action": "stop"})])
        self.clock.advance(2)
        self.sb.tick()
        self.assertEqual(len(self.claude.dispatch_calls), 1)  # still sent
        self.assertEqual(self.claude.cancelled, [])
        self.assertEqual(self.ledger.get_task(1)["state"], "running")

    def test_stop_keeps_the_report(self):
        self.dispatch_and_send("Claude, review the plan")
        self.sb.handle("s1", "status")
        self.sb.handle("s1", "stop")
        outs = self.sb.handle("s1", "next")
        self.assertIn("Claude, task 1", say_texts(outs)[0])

    def test_hang_up_clears_focus_and_report(self):
        self.dispatch_and_send("Claude, review the plan")
        self.sb.handle("s1", "status")
        outs = self.sb.handle("s1", "hang up")
        self.assertEqual(say_texts(outs), ["Goodbye."])
        self.assertEqual(outs[-1].kind, "state")
        self.assertEqual(outs[-1].data, {"call": "idle"})
        self.assertEqual(say_texts(self.sb.handle("s1", "next")),
                         ["There is no report to read."])
        self.assertIn("Who is that for?",
                      say_texts(self.sb.handle("s1", "and the tests")))


class TestNotAvailableYet(CoreCase):
    def test_connect_talk_ask_all(self):
        outs = self.sb.handle("s1", "put me through to Claude")
        self.assertEqual(say_texts(outs),
                         ["Claude isn't live right now and answers later. "
                          "Want to leave a message?"])
        outs = self.sb.handle("s1", "ask everyone what they think")
        self.assertEqual(say_texts(outs)[-1], "There is nobody to ask.")
        with mock.patch("switchboard.core.parse",
                        return_value=Route("talk", lanes=("paul",),
                                           text="hello")):
            outs = self.sb.handle("s1", "hello")
        self.assertEqual(say_texts(outs),
                         ["I'm not talking to Paul right now."])
        self.assertEqual(self.ledger.open_tasks(), [])
        self.assertEqual(self.claude.dispatch_calls, [])
        self.assertEqual(self.paul.conversations, [])

    def test_what_did_paul_do_this_week(self):
        said = say_texts(self.sb.handle("s1", "What did Paul do this week?"))
        self.assertEqual(said, ["Paul did no tasks this week, so there is"
                                " no cost to report."])
        self.assertEqual(self.ledger.open_tasks(), [])

    def test_approval_executes_nothing(self):
        self.dispatch_and_send("Claude, review the plan")
        outs = self.sb.handle("s1", "approve 2")
        self.assertIn("needs a tap on its card", say_texts(outs)[0])
        self.assertIn("I have not approved anything", say_texts(outs)[0])
        cards = [out for out in outs if out.kind == "card"]
        self.assertEqual(cards[0].data, {"approval": 2})
        # Nothing executed: task untouched, no new task, lane not called.
        self.assertEqual(self.ledger.get_task(1)["state"], "running")
        self.assertEqual(len(self.ledger.open_tasks()), 1)
        self.assertEqual(self.claude.cancelled, [])
        self.assertEqual(len(self.claude.dispatch_calls), 1)


if __name__ == "__main__":
    unittest.main()
