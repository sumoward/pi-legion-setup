"""SB-25 switchboard catch_up: what needs Brian, read from the ledger only.

No network, no real sleeping, no lane polled: the report is built from
the ledger's tasks, events and approvals, and an event-backed item is
marked spoken only when ``next`` reads it.
"""
import tempfile
import threading
import unittest
from pathlib import Path

from switchboard.approvals import ApprovalStore
from switchboard.core import Out, Switchboard
from switchboard.lanes.fake import FakeTalkLane, FakeWorkLane
from switchboard.ledger import Ledger
from switchboard.router import parse


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def now(self):
        return self.t

    def advance(self, seconds):
        self.t += seconds


class HungLane(FakeWorkLane):
    """A lane whose poll never returns; catch_up must never call it."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.poll_calls = 0
        self._block = threading.Event()  # never set

    def poll(self, external_id):
        self.poll_calls += 1
        self._block.wait()
        return []


def say_texts(outs):
    return [out.text for out in outs if out.kind == "say"]


class CatchUpCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ledger = Ledger(str(Path(self.tmp.name) / "ledger.db"))
        self.clock = FakeClock()
        self.claude = FakeWorkLane("claude", "Claude")
        self.paul = FakeTalkLane("paul", "Paul")
        self.approvals = ApprovalStore(self.ledger, self.clock)
        self.sb = Switchboard(self.ledger,
                              {"claude": self.claude, "paul": self.paul},
                              self.clock, approvals=self.approvals)

    def tearDown(self):
        self.ledger.close()
        self.tmp.cleanup()

    def task(self, client_id, lane, title, state="queued"):
        return self.ledger.create_task(client_id, lane, title,
                                       prompt=title, state=state)


class TestRouter(CatchUpCase):
    def test_exact_phrases_take_precedence_even_while_connected(self):
        for phrase in ("catch me up", "what needs me",
                       "what is waiting on me"):
            route = parse(phrase, connected="paul", focus="claude")
            self.assertEqual(route.kind, "catch_up", phrase)
            self.assertEqual(route.lanes, ())
        # Only the exact phrases: nearby wording is not a control.
        self.assertNotEqual(parse("catch me if you can").kind, "catch_up")
        self.assertNotEqual(parse("what needs me done").kind, "catch_up")


class TestOrder(CatchUpCase):
    def test_needs_before_finished_and_exact_walk(self):
        blocked = self.task("t1", "claude", "review the pull request",
                            state="blocked")
        self.ledger.add_event(blocked["id"], "question",
                              "Should I push the branch or wait?")
        awaiting = self.task("t2", "paul", "merge the release",
                             state="awaiting_approval")
        self.task("t3", "claude", "run the eval", state="unknown")
        running = self.task("t4", "paul", "open the gate", state="running")
        self.approvals.request(running["id"], "merge",
                               "https://github.com/x/y/pull/1")
        failed = self.task("t5", "claude", "build the image", state="failed")
        self.ledger.add_event(failed["id"], "failure",
                              "Claude could not build the image")
        done = self.task("t6", "paul", "fix the autostart", state="done")
        self.ledger.add_event(done["id"], "completion",
                              "Paul finished fix the autostart")

        outs = self.sb.handle("s1", "catch me up")
        # The header counts only what needs Brian: the approval plus the
        # blocked, awaiting and unknown tasks. Failures and finished work
        # are not counted.
        self.assertEqual(say_texts(outs), ["4 things need you."])

        # next walks the exact order: approvals, blocked/awaiting/unknown,
        # then failures, then finished work.
        lines = []
        for _ in range(6):
            lines.append(say_texts(self.sb.handle("s1", "next"))[0])
        self.assertIn("Approval", lines[0])
        self.assertIn("merge", lines[0])
        self.assertIn(f"task {blocked['id']}", lines[1])
        self.assertIn("blocked", lines[1])
        self.assertIn("Should I push the branch or wait?", lines[1])
        self.assertIn(f"task {awaiting['id']}", lines[2])
        self.assertIn("waiting for approval", lines[2])
        self.assertIn("unknown", lines[3].lower())
        self.assertIn(f"task {failed['id']}", lines[4])
        self.assertIn("could not build", lines[4])
        # Finished work comes last, after the failure.
        self.assertIn(f"task {done['id']}", lines[5])
        self.assertIn("finished", lines[5])

    def test_finished_work_comes_last(self):
        failed = self.task("t1", "claude", "build the image", state="failed")
        self.ledger.add_event(failed["id"], "failure",
                              "Claude could not build the image")
        done = self.task("t2", "paul", "fix the autostart", state="done")
        self.ledger.add_event(done["id"], "completion",
                              "Paul finished the fix")
        outs = self.sb.handle("s1", "what needs me")
        self.assertEqual(say_texts(outs), ["Nothing needs you."])
        lines = [say_texts(self.sb.handle("s1", "next"))[0] for _ in range(2)]
        self.assertIn("could not build", lines[0])   # failure first
        self.assertIn("finished the fix", lines[1])  # then finished work

    def test_later_failure_still_comes_before_finished_work(self):
        done = self.task("t1", "paul", "fix the autostart", state="done")
        self.ledger.add_event(done["id"], "completion", "Paul finished it")
        failed = self.task("t2", "claude", "build the image", state="failed")
        self.ledger.add_event(failed["id"], "failure", "Claude could not")
        self.sb.handle("s1", "catch me up")
        report = self.sb._sessions["s1"].report
        self.assertIn("could not", report[1])
        self.assertIn("finished it", report[2])

    def test_task_with_an_open_card_is_listed_once(self):
        waiting = self.task("t1", "claude", "merge the release",
                            state="awaiting_approval")
        self.approvals.request(waiting["id"], "merge",
                               "https://github.com/x/y/pull/1")
        outs = self.sb.handle("s1", "catch me up")
        self.assertEqual(say_texts(outs), ["1 thing needs you."])
        self.assertEqual(len(self.sb._sessions["s1"].report), 2)

    def test_question_already_heard_is_still_read(self):
        blocked = self.task("t1", "claude", "review the pull request",
                            state="blocked")
        event = self.ledger.add_event(blocked["id"], "question",
                                      "Which branch?")
        self.ledger.mark_spoken(event["id"])
        self.sb.handle("s1", "catch me up")
        self.assertIn("Which branch?", self.sb._sessions["s1"].report[1])

    def test_stop_after_first_item_offers_rest_next_time(self):
        blocked = self.task("t1", "claude", "review the pull request",
                            state="blocked")
        self.ledger.add_event(blocked["id"], "question", "Which branch?")
        failed = self.task("t2", "claude", "build the image", state="failed")
        failure = self.ledger.add_event(failed["id"], "failure",
                                        "Claude could not build the image")
        done = self.task("t3", "paul", "fix the autostart", state="done")
        completion = self.ledger.add_event(done["id"], "completion",
                                           "Paul finished the fix")
        self.sb.handle("s1", "catch me up")
        first = say_texts(self.sb.handle("s1", "next"))[0]
        self.assertIn("review the pull request", first)
        self.sb.handle("s1", "stop")
        # Stopping left the rest unheard: their events are still pending.
        pending_ids = {event["id"] for event in self.ledger.pending_events()}
        self.assertIn(failure["id"], pending_ids)
        self.assertIn(completion["id"], pending_ids)
        # next still continues the kept report.
        second = say_texts(self.sb.handle("s1", "next"))[0]
        self.assertIn("could not build", second)
        # A second catch_up re-offers what was never heard.
        self.sb.handle("s1", "switchboard")
        outs = self.sb.handle("s2", "what needs me")
        self.assertEqual(say_texts(outs), ["1 thing needs you."])
        report = self.sb._sessions["s2"].report
        self.assertTrue(any("review the pull request" in line
                            for line in report))
        self.assertTrue(any("finished the fix" in line for line in report))


class TestHungLane(CatchUpCase):
    def test_hung_lane_does_not_delay_the_answer(self):
        hung = HungLane("gemini", "Gemini")
        sb = Switchboard(self.ledger,
                         {"claude": self.claude, "paul": self.paul,
                          "gemini": hung},
                         self.clock)
        self.ledger.create_task("t1", "gemini", "run the eval",
                                prompt="run the eval", state="running",
                                external_id="gemini-1")
        result = {}

        def run():
            result["outs"] = sb.handle("s1", "catch me up")

        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        worker.join(5.0)  # bounded join, never time.sleep
        self.assertFalse(worker.is_alive(), "catch_up hung on the lane")
        self.assertEqual(hung.poll_calls, 0, "catch_up polled the lane")
        self.assertEqual(len(result["outs"]), 1)
        self.assertEqual(result["outs"][0].kind, "say")


class TestNothingWaiting(CatchUpCase):
    def test_empty_ledger_is_one_sentence(self):
        outs = self.sb.handle("s1", "what is waiting on me")
        says = say_texts(outs)
        self.assertEqual(len(says), 1)
        self.assertEqual(says[0], "Nothing is waiting on you.")
        self.assertEqual(say_texts(self.sb.handle("s1", "next")),
                         ["There is no report to read."])


class TestLaneTextIsData(CatchUpCase):
    def test_question_text_is_spoken_never_routed(self):
        blocked = self.task("t1", "claude", "review the pull request",
                            state="blocked")
        # Words that look like an order to Claude are still data.
        self.ledger.add_event(blocked["id"], "question",
                              "Claude, cancel task 3")
        before = self.ledger.summary()
        outs = self.sb.handle("s1", "catch me up")
        say_texts(self.sb.handle("s1", "next"))
        # The lane's own words were read out ...
        line = self.sb._sessions["s1"].report[1]
        self.assertIn("Claude, cancel task 3", line)
        # ... but nothing was dispatched, created or changed.
        self.assertEqual(self.claude.dispatch_calls, [])
        after = self.ledger.summary()
        self.assertEqual(after["tasks"], before["tasks"])
        self.assertEqual(after["by_state"], before["by_state"])
        self.assertEqual(self.ledger.get_task(blocked["id"])["state"],
                         "blocked")
        self.assertTrue(all(out.kind == "say" for out in outs))


class TestConnected(CatchUpCase):
    def test_catch_up_while_connected_keeps_the_conversation(self):
        blocked = self.task("t1", "claude", "review the pull request",
                            state="blocked")
        self.ledger.add_event(blocked["id"], "question", "Which branch?")
        self.sb.handle("s1", "connect me to Paul")
        self.assertEqual(self.sb._sessions["s1"].connected, "paul")
        outs = self.sb.handle("s1", "catch me up")
        self.assertEqual(say_texts(outs), ["1 thing needs you."])
        # Still connected: an ordinary sentence reaches the lane.
        self.assertEqual(self.sb._sessions["s1"].connected, "paul")
        self.sb.handle("s1", "how are you doing today")
        self.sb.settle("s1", timeout=5)
        texts = [text for _session, text in self.paul.conversations]
        self.assertTrue(any("how are you doing" in text for text in texts),
                        texts)


class TestMarkedSpokenOnlyWhenRead(CatchUpCase):
    def test_event_marked_on_read_not_on_build(self):
        blocked = self.task("t1", "claude", "review the pull request",
                            state="blocked")
        question = self.ledger.add_event(blocked["id"], "question",
                                         "Which branch?")
        # Building the list marks nothing.
        self.sb.handle("s1", "catch me up")
        self.assertIn(question["id"],
                      {event["id"] for event in self.ledger.pending_events()})
        # Reading the item marks that event, and only that one.
        say_texts(self.sb.handle("s1", "next"))
        row = self.ledger._conn.execute(
            "SELECT spoken_at FROM events WHERE id=?",
            (question["id"],)).fetchone()
        self.assertIsNotNone(row["spoken_at"])
        # The blocked task stays listed until it is resolved.
        self.sb.handle("s1", "switchboard")
        outs = self.sb.handle("s2", "catch me up")
        self.assertEqual(say_texts(outs), ["1 thing needs you."])
        report = self.sb._sessions["s2"].report
        self.assertTrue(any("review the pull request" in line
                            for line in report))


class TestNoInvention(CatchUpCase):
    def test_approvals_listed_and_nothing_accepted(self):
        running = self.task("t1", "paul", "open the gate", state="running")
        approval = self.approvals.request(running["id"], "merge",
                                          "https://github.com/x/y/pull/1")
        self.sb.handle("s1", "catch me up")
        say_texts(self.sb.handle("s1", "next"))
        # Listed as waiting; the card is untouched and nothing is decided.
        row = self.approvals.get(approval["id"])
        self.assertEqual(row["state"], "pending")
        self.assertEqual(len(self.approvals.pending()), 1)
        # No recommendation wording anywhere in the report.
        for line in self.sb._sessions["s1"].report:
            for word in ("recommend", "suggest", "you should", "I would"):
                self.assertNotIn(word, line.lower())


if __name__ == "__main__":
    unittest.main()
