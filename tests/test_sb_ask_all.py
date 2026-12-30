"""SB-19 ask everyone: one question to every enabled live lane, read
back one answer at a time.

No network and no real sleeping: fake lanes, a fake clock advanced by
hand, and background answer threads waited for with ``settle(timeout)``
(a bounded join, not a sleep). A hung lane is only ever released by the
45-second skip, which the clock drives.

Ledger convention (the one SB-15 pins in test_sb_talk.py): every answer
is stored as its own turns row with ``speaker=lane_id, lane=lane_id``.
"""
import tempfile
import unittest
from pathlib import Path

from switchboard.core import ASK_TIMEOUT, Out, Switchboard
from switchboard.lanes.fake import FakeTalkLane, FakeWorkLane
from switchboard.ledger import Ledger


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def now(self):
        return self.t

    def advance(self, seconds):
        self.t += seconds


class SchedulingClock(FakeClock):
    """Clock with call_later, fired by hand (as in test_sb_core.py)."""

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


class RecordingLedger(Ledger):
    """A ledger that also keeps every add_turn call for assertions
    (the convention SB-15 pins in test_sb_talk.py)."""

    def __init__(self, path):
        super().__init__(path)
        self.turn_calls = []

    def add_turn(self, session, speaker, text, lane=None):
        row = super().add_turn(session, speaker, text, lane=lane)
        self.turn_calls.append(dict(row))
        return row

    def turns(self, session=None):
        rows = self.turn_calls
        if session is not None:
            rows = [t for t in rows if t["session"] == session]
        return rows


def say_texts(outs):
    return [out.text for out in outs if out.kind == "say"]


def hung_lane(lane_id, name):
    """A live lane that streams nothing and stalls until interrupted."""
    return FakeTalkLane(lane_id, name, hang=True, pieces=[], private_ok=True)


class AskAllCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ledger = RecordingLedger(str(Path(self.tmp.name) / "ledger.db"))
        self.clock = FakeClock()
        self.qwen = FakeTalkLane("qwen", "Qwen", reply="All is well",
                                 private_ok=True)
        self.paul = FakeTalkLane("paul", "Paul", reply="Paul here",
                                 private_ok=True)
        self.gemini = FakeTalkLane("gemini", "Gemini", private_ok=False)
        self.claude = FakeWorkLane("claude", "Claude")  # live=False
        self.sb = Switchboard(self.ledger,
                              {"qwen": self.qwen, "paul": self.paul,
                               "gemini": self.gemini, "claude": self.claude},
                              self.clock)
        self.addCleanup(self.ledger.close)
        self.addCleanup(self.tmp.cleanup)

    def ask(self, question="what they think", session="s1"):
        return self.sb.handle(session, f"ask everyone {question}")


class TestAskEveryone(AskAllCase):
    def test_question_reaches_every_live_lane_separately(self):
        outs = self.ask()
        # Header spoken at once, then the private_ok exclusion, said.
        self.assertEqual(say_texts(outs),
                         ["Asking Qwen and Paul.",
                          "Gemini doesn't take private questions, "
                          "so I left it out."])
        # Each lane got its own token and the question, and nothing
        # else: no lane sees another's answer.
        self.assertEqual(self.qwen.conversations,
                         [(("s1", "qwen"), "what they think")])
        self.assertEqual(self.paul.conversations,
                         [(("s1", "paul"), "what they think")])
        # A lane that is not live is simply not asked.
        self.assertEqual(self.claude.conversations, [])
        self.assertEqual(self.claude.dispatch_calls, [])

    def test_answers_are_stored_under_their_own_lane(self):
        self.ask()
        self.sb.settle("s1", timeout=2)  # bounded join, not a sleep
        rows = self.ledger.turns("s1")
        qwen_rows = [t for t in rows if t["speaker"] == "qwen"]
        paul_rows = [t for t in rows if t["speaker"] == "paul"]
        self.assertEqual(
            [(t["speaker"], t["lane"], t["text"]) for t in qwen_rows],
            [("qwen", "qwen", "All is well")])
        self.assertEqual(
            [(t["speaker"], t["lane"], t["text"]) for t in paul_rows],
            [("paul", "paul", "Paul here")])

    def test_one_slow_lane_does_not_delay_the_others(self):
        grok = hung_lane("grok", "Grok")
        self.sb.lanes["grok"] = grok
        self.ask()
        # Bounded join: the fast lanes' answers are in while Grok hangs.
        self.sb.settle("s1", timeout=2)
        report = self.sb._sessions["s1"].report
        self.assertEqual(report[0], "Asking Qwen, Paul and Grok.")
        self.assertIn("Qwen said: All is well.", report)
        self.assertIn("Paul said: Paul here.", report)
        self.assertNotIn("Grok said", " ".join(report))
        # Grok is still running: it delayed nobody.
        self.assertTrue(any(t.is_alive()
                            for t in self.sb._threads["s1"]))

    def test_lane_is_skipped_after_45_seconds(self):
        grok = hung_lane("grok", "Grok")
        self.sb.lanes["grok"] = grok
        self.ask()
        # The fast lanes answer within the window (bounded join); only
        # Grok is still running when the 45 seconds pass.
        self.sb.settle("s1", timeout=2)
        self.clock.advance(ASK_TIMEOUT)
        outs = self.sb.tick("s1")
        self.assertEqual(say_texts(outs),
                         ["Grok took too long; I skipped it."])
        self.assertEqual(grok.interrupted, [("s1", "grok")])
        report = self.sb._sessions["s1"].report
        self.assertIn("Grok took too long; I skipped it.", report)
        # The skip releases the hung lane; the fast answers are untouched.
        self.sb.settle("s1", timeout=2)
        self.assertIn("Qwen said: All is well.", report)
        self.assertFalse(any(t.is_alive() for t in self.sb._threads["s1"]))

    def test_skip_also_fires_through_the_clock_timer(self):
        clock = SchedulingClock()
        grok = hung_lane("grok", "Grok")
        sb = Switchboard(self.ledger, {"grok": grok}, clock)
        outs = sb.handle("s1", "ask everyone what they think")
        self.assertEqual(say_texts(outs), ["Asking Grok."])
        clock.advance(ASK_TIMEOUT)
        clock.fire_due()  # the scheduled timer runs the skip check
        outs = sb.tick("s1")  # the skip was said into the outbox
        self.assertEqual(say_texts(outs),
                         ["Grok took too long; I skipped it."])
        self.assertEqual(grok.interrupted, [("s1", "grok")])
        sb.settle("s1", timeout=2)

    def test_two_sessions_are_isolated(self):
        self.ask(session="s1")
        self.ask(session="s2", question="what do you think")
        self.sb.settle("s1", timeout=2)
        self.sb.settle("s2", timeout=2)
        # Every lane got each session its own token.
        self.assertEqual(sorted(self.qwen.conversations),
                         sorted([(("s1", "qwen"), "what they think"),
                                 (("s2", "qwen"), "what do you think")]))
        # Each session keeps its own report.
        self.assertEqual(self.sb._sessions["s1"].report[0],
                         "Asking Qwen and Paul.")
        self.assertEqual(self.sb._sessions["s2"].report[0],
                         "Asking Qwen and Paul.")
        # And its own turns, stored under their own lanes.
        sessions = {t["session"] for t in self.ledger.turns()
                    if t["speaker"] in ("qwen", "paul")}
        self.assertEqual(sessions, {"s1", "s2"})


class TestReadingBack(AskAllCase):
    def test_next_and_repeat_walk_the_answers_one_at_a_time(self):
        self.ask()
        self.sb.settle("s1", timeout=2)
        report = self.sb._sessions["s1"].report
        self.assertEqual(len(report), 3)  # header + two answers
        outs = self.sb.handle("s1", "next")
        first = say_texts(outs)[0]
        self.assertEqual(first, report[1])
        self.assertIn("said:", first)
        outs = self.sb.handle("s1", "repeat")
        self.assertEqual(say_texts(outs), [first])
        outs = self.sb.handle("s1", "next")
        second = say_texts(outs)[0]
        self.assertEqual(second, report[2])
        self.assertNotEqual(second, first)
        outs = self.sb.handle("s1", "next")
        self.assertEqual(say_texts(outs),
                         ["That is the end of the report."])

    def test_stop_keeps_the_report(self):
        self.ask()
        self.sb.settle("s1", timeout=2)
        outs = self.sb.handle("s1", "stop")
        self.assertEqual(outs, [Out("state", "stop", data={"action": "stop"})])
        outs = self.sb.handle("s1", "next")
        self.assertIn("said:", say_texts(outs)[0])

    def test_a_later_status_replaces_the_report(self):
        # The report machinery is shared: a status call moves the report
        # on, and a late answer then adds no line to it.
        grok = hung_lane("grok", "Grok")
        self.sb.lanes["grok"] = grok
        self.ask()
        self.sb.handle("s1", "status")
        self.sb.settle("s1", timeout=2)
        report = self.sb._sessions["s1"].report
        self.assertEqual(report[0], "No tasks yet.")
        self.assertNotIn("Qwen said", " ".join(report))
        # Release the hung lane so nothing outlives the test.
        self.clock.advance(ASK_TIMEOUT)
        self.sb.tick("s1")
        self.sb.settle("s1", timeout=2)


class TestInteraction(AskAllCase):
    def test_ask_all_works_while_connected(self):
        self.sb.handle("s1", "put me through to qwen")
        outs = self.ask()
        # A control phrase: it works while connected and hangs nobody up.
        self.assertIn("Asking Qwen and Paul.", say_texts(outs))
        self.assertEqual(self.sb._sessions["s1"].connected, "qwen")
        self.sb.settle("s1", timeout=2)
        # Talk still reaches the connected lane after the ask.
        self.qwen.conversations.clear()
        self.sb.handle("s1", "hello there")
        self.sb.settle("s1", timeout=2)
        self.assertIn(("s1", "hello there"), self.qwen.conversations)

    def test_focus_is_untouched_by_ask_all(self):
        self.sb.handle("s1", "Claude, review the plan")
        self.clock.advance(2)
        self.sb.tick("s1")
        self.assertEqual(len(self.claude.dispatch_calls), 1)
        self.ask()
        self.sb.settle("s1", timeout=2)
        # Not connected: the bare follow-up still goes to Claude, the
        # focused lane, so ask_all cleared no focus.
        outs = self.sb.handle("s1", "and the tests")
        self.assertIn("Claude, task 2, and the tests, async",
                      say_texts(outs))
        self.clock.advance(2)
        self.sb.tick("s1")
        self.assertEqual(self.claude.dispatch_calls[-1]["prompt"],
                         "and the tests")
        # The asked lanes were never dispatched to: questions are talk.
        self.assertEqual(self.qwen.dispatch_calls, [])
        self.assertEqual(self.paul.dispatch_calls, [])


if __name__ == "__main__":
    unittest.main()