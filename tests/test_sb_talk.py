"""SB-15 live conversation mode: connect, talk and switchboard.

No network and no real sleeping: fake lanes, a fake clock advanced by
hand, and background answer threads waited for with ``settle()`` (a
bounded join, not a sleep).

Ledger convention pinned here (open question 3 of the plan): a cut-off
answer is marked with a " [cut off]" suffix on its turns row, not an
events row -- live answers have no task id, and events require one.
"""
import json
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from switchboard.core import BUSY_MESSAGE, Out, Switchboard
from switchboard.lanes.base import LaneError
from switchboard.lanes.fake import FakeTalkLane, FakeWorkLane
from switchboard.lanes.local_chat import LocalChatLane
from switchboard.ledger import Ledger


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def now(self):
        return self.t

    def advance(self, seconds):
        self.t += seconds


class RecordingLedger(Ledger):
    """A ledger that also keeps every add_turn call for assertions."""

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


class StallingTalkLane(FakeTalkLane):
    """Streams one piece, then stalls until interrupted.

    ``started`` fires once the first piece has been read, so a test
    knows the answer is running before it barges in.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, hang=True, **kwargs)
        self.started = threading.Event()

    def _converse(self, session, text):
        inner = super()._converse(session, text)

        def wrapped():
            for piece in inner:
                self.started.set()
                yield piece

        return wrapped()


class MemoryTalkLane(FakeTalkLane):
    """Keeps one history per session and echoes everything said in it.

    Proves two sessions never share history: each reply only contains
    the text its own session fed the lane.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.histories = {}

    def _converse(self, session, text):
        history = self.histories.setdefault(session, [])
        history.append(text)
        reply = "You said " + "; ".join(history)
        words = reply.split()
        pieces = [word + " " for word in words[:-1]] + [words[-1]]
        stop = threading.Event()
        with self._lock:
            self.conversations.append((session, text))
            self._stop[self._session_key(session)] = stop
        return self._stream(session, stop, pieces)


class BusyTalkLane(FakeTalkLane):
    """The lane reports the local model is busy (SB-13's exact words)."""

    def _converse(self, session, text):
        raise LaneError(BUSY_MESSAGE)
        yield  # pragma: no cover - makes this a generator


def say_texts(outs):
    return [out.text for out in outs if out.kind == "say"]


class TalkCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ledger = RecordingLedger(str(Path(self.tmp.name) / "ledger.db"))
        self.clock = FakeClock()
        self.qwen = FakeTalkLane("qwen", "Qwen",
                                 reply="All is well in the lane")
        self.paul = FakeTalkLane("paul", "Paul")
        self.claude = FakeWorkLane("claude", "Claude")  # live=False
        self.sb = Switchboard(self.ledger,
                              {"qwen": self.qwen, "paul": self.paul,
                               "claude": self.claude},
                              self.clock)
        self.addCleanup(self.ledger.close)
        self.addCleanup(self.tmp.cleanup)

    def connect(self, session="s1", lane="qwen"):
        return self.sb.handle(session, f"put me through to {lane}")


class TestConnect(TalkCase):
    def test_connect_says_who_is_on_the_line(self):
        outs = self.connect()
        self.assertEqual(say_texts(outs), ["Qwen is on the line."])
        states = [out for out in outs if out.kind == "state"]
        self.assertEqual(states[0].text, "listening")
        self.assertEqual(states[0].data, {"connected": "qwen"})
        self.assertEqual(outs[0].lane, "qwen")

    def test_connect_to_a_missing_lane_is_spoken(self):
        outs = self.connect(lane="gemini")
        self.assertEqual(say_texts(outs), ["Gemini is not available."])

    def test_connect_to_the_same_lane_twice(self):
        self.connect()
        outs = self.connect()
        self.assertEqual(say_texts(outs), ["Qwen is already on the line."])

    def test_switching_lanes_says_who_is_on_the_line(self):
        self.connect()
        outs = self.connect(lane="paul")
        self.assertEqual(say_texts(outs), ["Paul is on the line."])
        self.assertEqual(self.sb._sessions["s1"].connected, "paul")

    def test_switchboard_leaves_the_conversation(self):
        self.connect()
        outs = self.sb.handle("s1", "switchboard")
        texts = say_texts(outs)
        self.assertIn("Leaving Qwen.", texts)
        self.assertIn("Switchboard. Who would you like?", texts)
        self.assertIsNone(self.sb._sessions["s1"].connected)
        # Not talking any more: the next utterance is a hold, not talk.
        self.qwen.conversations.clear()
        outs = self.sb.handle("s1", "hello there")
        self.assertIn("Who is that for?", say_texts(outs))
        self.assertEqual(self.qwen.conversations, [])

    def test_hang_up_ends_the_conversation(self):
        self.connect()
        outs = self.sb.handle("s1", "hang up")
        self.assertEqual(say_texts(outs), ["Goodbye."])
        self.assertIsNone(self.sb._sessions["s1"].connected)
        outs = self.sb.handle("s1", "hello there")
        self.assertIn("Who is that for?", say_texts(outs))


class TestReservedPhrases(TalkCase):
    def test_reserved_phrases_work_while_connected(self):
        self.connect()
        outs = self.sb.handle("s1", "stop")
        self.assertEqual(outs, [Out("state", "stop", data={"action": "stop"})])
        outs = self.sb.handle("s1", "status")
        self.assertEqual(say_texts(outs)[0], "No tasks yet.")
        outs = self.sb.handle("s1", "next")
        # status built a one-line report; next is already at its end.
        self.assertEqual(say_texts(outs), ["That is the end of the report."])
        outs = self.sb.handle("s1", "cancel task 9")
        self.assertEqual(say_texts(outs), ["There is no task 9."])
        # Still on the line through all of them.
        self.assertEqual(self.sb._sessions["s1"].connected, "qwen")

    def test_everything_but_control_goes_to_the_connected_lane(self):
        self.connect()
        outs = self.sb.handle("s1", "Claude, review the plan")
        # A leading name is talk text while connected, not a dispatch.
        self.assertEqual(outs[0].text, "thinking")
        self.assertEqual(self.claude.dispatch_calls, [])
        self.sb.settle("s1")
        self.assertEqual(self.qwen.conversations,
                         [("s1", "Claude, review the plan")])
        self.assertEqual(self.ledger.open_tasks(), [])


class TestTalkFlow(TalkCase):
    def test_talk_streams_the_answer_through_speakable(self):
        self.connect()
        self.sb.handle("s1", "how are you")
        self.sb.settle("s1")
        outs = self.sb.tick("s1")
        texts = say_texts(outs)
        self.assertTrue(texts)
        self.assertIn("All is well in the lane", " ".join(texts))
        self.assertTrue(all(out.lane == "qwen" for out in outs))
        self.assertEqual(self.qwen.conversations, [("s1", "how are you")])

    def test_user_and_lane_turns_are_logged(self):
        self.connect()
        self.sb.handle("s1", "how are you")
        self.sb.settle("s1")
        turns = self.ledger.turns("s1")
        self.assertEqual([(t["speaker"], t["text"]) for t in turns],
                         [("user", "put me through to qwen"),
                          ("switchboard", "Qwen is on the line."),
                          ("user", "how are you"),
                          ("qwen", "All is well in the lane")])
        self.assertEqual(turns[3]["lane"], "qwen")

    def test_a_lane_that_raises_becomes_a_spoken_failure(self):
        bad = FakeTalkLane("qwen", "Qwen", fail=True)
        sb = Switchboard(self.ledger, {"qwen": bad}, self.clock)
        sb.handle("s1", "put me through to qwen")
        sb.handle("s1", "hello")
        sb.settle("s1")
        outs = sb.tick("s1")
        self.assertEqual(say_texts(outs), ["Qwen could not answer."])
        # No answer turn was logged; only the connect and the user turns.
        self.assertEqual([t["speaker"] for t in self.ledger.turns("s1")],
                         ["user", "switchboard", "user"])

    def test_busy_lane_says_the_exact_words(self):
        sb = Switchboard(self.ledger, {"qwen": BusyTalkLane("qwen", "Qwen")},
                         self.clock)
        sb.handle("s1", "put me through to qwen")
        sb.handle("s1", "are you busy")
        sb.settle("s1")
        self.assertEqual(say_texts(sb.tick("s1")), [BUSY_MESSAGE])


class TestSessionIsolation(TalkCase):
    def test_two_sessions_never_share_history(self):
        lane = MemoryTalkLane("qwen", "Qwen")
        sb = Switchboard(self.ledger, {"qwen": lane}, self.clock)
        sb.handle("s1", "put me through to qwen")
        sb.handle("s1", "alpha")
        sb.handle("s2", "put me through to qwen")
        sb.handle("s2", "beta")
        sb.settle()
        first = " ".join(say_texts(sb.tick("s1")))
        second = " ".join(say_texts(sb.tick("s2")))
        self.assertIn("alpha", first)
        self.assertNotIn("beta", first)
        self.assertIn("beta", second)
        self.assertNotIn("alpha", second)
        # The lane itself kept one history per session token.
        self.assertEqual(lane.histories, {"s1": ["alpha"], "s2": ["beta"]})
        # And the ledger turns stay apart too.
        self.assertIn("alpha", [t["text"] for t in self.ledger.turns("s1")])
        self.assertNotIn("beta", [t["text"] for t in self.ledger.turns("s1")])
        self.assertIn("beta", [t["text"] for t in self.ledger.turns("s2")])

    def test_two_sessions_do_not_share_a_connection(self):
        self.connect("s1")
        outs = self.sb.handle("s2", "hello there")
        # s2 is not on the line: its utterance is a hold, not talk.
        self.assertIn("Who is that for?", say_texts(outs))
        self.assertEqual(self.qwen.conversations, [])
        self.assertEqual(self.sb._sessions["s2"].connected, None)
        self.assertEqual(self.sb._sessions["s1"].connected, "qwen")


class TestGiveThatToPaul(TalkCase):
    def _answer(self, session="s1"):
        self.connect(session)
        self.sb.handle(session, "how are you")
        self.sb.settle(session)
        self.sb.tick(session)  # drain the spoken answer

    def test_read_back_then_task_with_the_two_second_window(self):
        self._answer()
        outs = self.sb.handle("s1", "give that to paul")
        texts = say_texts(outs)
        self.assertIn("Right, from Qwen: All is well in the lane.", texts[0])
        self.assertIn("I'll give that to Paul.", texts[0])
        self.assertEqual(texts[1], "Paul, task 1, All is well in the lane")
        # Inside the window: "no" stops it before the lane sees it.
        self.clock.advance(1.0)
        outs = self.sb.handle("s1", "no")
        self.assertIn("Cancelled Paul, task 1.", say_texts(outs))
        self.clock.advance(5)
        self.sb.tick()
        self.assertEqual(self.paul.dispatch_calls, [])
        self.assertEqual(self.ledger.get_task(1)["state"], "cancelled")

    def test_the_task_is_sent_after_the_window(self):
        self._answer()
        self.sb.handle("s1", "give that to paul")
        self.clock.advance(2)
        self.sb.tick()
        self.assertEqual(len(self.paul.dispatch_calls), 1)
        task = self.paul.dispatch_calls[0]
        self.assertEqual(task["prompt"], "All is well in the lane")
        self.assertEqual(self.ledger.get_task(1)["prompt"],
                         "All is well in the lane")
        self.assertEqual(self.ledger.get_task(1)["lane"], "paul")

    def test_give_that_uses_the_last_answer(self):
        self.connect()
        self.qwen.reply = "First answer"
        self.sb.handle("s1", "one")
        self.sb.settle("s1")
        self.sb.tick("s1")
        self.qwen.reply = "The second answer is the one"
        self.sb.handle("s1", "two")
        self.sb.settle("s1")
        self.sb.tick("s1")
        outs = self.sb.handle("s1", "give that to paul")
        self.assertIn("Right, from Qwen: The second answer is the one. "
                      "I'll give that to Paul.", say_texts(outs))

    def test_give_that_with_no_answer_yet(self):
        self.connect()
        outs = self.sb.handle("s1", "give that to paul")
        self.assertEqual(say_texts(outs), ["There is no answer to give yet."])
        self.assertEqual(self.ledger.open_tasks(), [])
        self.assertEqual(self.paul.dispatch_calls, [])

    def test_give_that_to_a_missing_lane(self):
        self._answer()
        outs = self.sb.handle("s1", "give that to grok")
        self.assertEqual(say_texts(outs)[-1], "Grok is not available yet.")
        self.assertEqual(self.ledger.open_tasks(), [])

    def test_give_that_to_the_lane_on_the_line(self):
        self.connect("s1", "paul")
        self.sb.handle("s1", "how are you")
        self.sb.settle("s1")
        self.sb.tick("s1")  # drain the spoken answer
        outs = self.sb.handle("s1", "give that to paul")
        self.assertEqual(say_texts(outs),
                         ["Paul is already on the line."])
        self.assertEqual(self.ledger.open_tasks(), [])


class TestMessageOffer(TalkCase):
    def test_a_live_false_lane_answers_later_and_offers_a_message(self):
        outs = self.connect(lane="claude")
        texts = say_texts(outs)
        self.assertIn("answers later", texts[0])
        self.assertIn("Want to leave a message?", texts[0])
        self.assertIsNone(self.sb._sessions["s1"].connected)
        self.assertEqual(self.sb._sessions["s1"].message_for, "claude")

    def test_the_next_utterance_becomes_the_message(self):
        self.connect(lane="claude")
        outs = self.sb.handle("s1", "fix the build")
        self.assertEqual(say_texts(outs),
                         ["Claude, task 1, fix the build, async"])
        self.assertEqual(self.ledger.get_task(1)["state"], "queued")
        self.clock.advance(2)
        self.sb.tick()
        self.assertEqual(self.claude.dispatch_calls[0]["prompt"],
                         "fix the build")
        self.assertEqual(self.ledger.get_task(1)["state"], "running")

    def test_control_phrases_leave_the_offer_standing(self):
        self.connect(lane="claude")
        outs = self.sb.handle("s1", "status")
        self.assertEqual(say_texts(outs)[0], "No tasks yet.")
        self.assertEqual(self.claude.dispatch_calls, [])
        outs = self.sb.handle("s1", "fix the build")
        self.assertIn("task 1", say_texts(outs)[0])

    def test_switchboard_clears_the_offer(self):
        self.connect(lane="claude")
        self.sb.handle("s1", "switchboard")
        outs = self.sb.handle("s1", "fix the build")
        self.assertIn("Who is that for?", say_texts(outs))
        self.assertEqual(self.claude.dispatch_calls, [])


class TestCutOff(TalkCase):
    def test_stop_marks_a_cut_off_answer_in_the_ledger(self):
        lane = StallingTalkLane("qwen", "Qwen", reply="One two three four")
        sb = Switchboard(self.ledger, {"qwen": lane}, self.clock)
        sb.handle("s1", "put me through to qwen")
        sb.handle("s1", "tell me something")
        self.assertTrue(lane.started.wait(5), "the answer never started")
        outs = sb.handle("s1", "stop")
        self.assertEqual(outs, [Out("state", "stop", data={"action": "stop"})])
        sb.settle("s1", timeout=5)
        turns = [t for t in self.ledger.turns("s1") if t["speaker"] == "qwen"]
        self.assertEqual(len(turns), 1)
        self.assertTrue(turns[0]["text"].endswith("[cut off]"))
        self.assertIn("One", turns[0]["text"])
        self.assertEqual(lane.interrupted, ["s1"])
        # What was heard is still spoken, through speakable.
        spoken = say_texts(sb.tick("s1"))
        self.assertTrue(spoken)
        self.assertIn("One", " ".join(spoken))

    def test_barge_in_cuts_off_the_running_answer(self):
        lane = StallingTalkLane("qwen", "Qwen", reply="One two three four")
        sb = Switchboard(self.ledger, {"qwen": lane}, self.clock)
        sb.handle("s1", "put me through to qwen")
        sb.handle("s1", "first question")
        self.assertTrue(lane.started.wait(5), "the answer never started")
        lane.started.clear()
        sb.handle("s1", "second question")  # barge-in: a new stream starts
        self.assertTrue(lane.started.wait(5), "the second answer never started")
        sb.handle("s1", "stop")             # end the second stream too
        sb.settle("s1", timeout=5)
        self.assertEqual(lane.conversations,
                         [("s1", "first question"), ("s1", "second question")])
        self.assertEqual(lane.interrupted, ["s1", "s1"])
        turns = [t for t in self.ledger.turns("s1") if t["speaker"] == "qwen"]
        self.assertEqual(len(turns), 2)
        for turn in turns:
            self.assertTrue(turn["text"].endswith("[cut off]"), turn["text"])

    def test_switchboard_cuts_off_a_running_answer(self):
        lane = StallingTalkLane("qwen", "Qwen", reply="One two three four")
        sb = Switchboard(self.ledger, {"qwen": lane}, self.clock)
        sb.handle("s1", "put me through to qwen")
        sb.handle("s1", "tell me something")
        self.assertTrue(lane.started.wait(5), "the answer never started")
        sb.handle("s1", "switchboard")
        sb.settle("s1", timeout=5)
        turns = [t for t in self.ledger.turns("s1") if t["speaker"] == "qwen"]
        self.assertEqual(len(turns), 1)
        self.assertTrue(turns[0]["text"].endswith("[cut off]"))
        self.assertEqual(lane.interrupted, ["s1"])



class RealLaneTest(unittest.TestCase):
    """The real Qwen lane waits for the model inside ``converse``."""

    def setUp(self):
        self.asked = []
        self.free = threading.Event()  # set: the model answers
        self.status = 200
        case = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):  # noqa: N802
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                case.asked.append([m["content"] for m in body["messages"][1:]])
                if case.status == 200:
                    case.free.wait(10)
                try:
                    self.send_response(case.status)
                    self.end_headers()
                    if case.status == 200:
                        piece = {"choices": [{"delta": {"content": "Hello."}}]}
                        self.wfile.write(b"data: %s\n\ndata: [DONE]\n\n"
                                         % json.dumps(piece).encode())
                except OSError:
                    pass  # interrupted

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.daemon_threads = True
        thread = threading.Thread(target=server.serve_forever,
                                  kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.addCleanup(self.free.set)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        ledger = Ledger(Path(tmp.name) / "ledger.db")
        self.addCleanup(ledger.close)
        self.lane = LocalChatLane(
            id="qwen", name="Qwen", model="qwen4",
            url=f"http://127.0.0.1:{server.server_port}/v1")
        self.board = Switchboard(ledger, {"qwen": self.lane})
        self.board.handle("s", "connect me to Qwen")

    def wait_asked(self, count):
        deadline = time.monotonic() + 5
        while len(self.asked) < count and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(len(self.asked), count)

    def quick(self, text):
        started = time.monotonic()
        self.board.handle("s", text)
        self.assertLess(time.monotonic() - started, 1, text)

    def spoken(self):
        self.board.settle("s", timeout=5)
        return [out.text for out in self.board.tick("s") if out.kind == "say"]

    def test_stop_gets_through_while_the_model_thinks(self):
        self.quick("what is the time")
        self.wait_asked(1)
        self.quick("stop")
        self.assertEqual(self.spoken(), [])

    def test_a_new_question_replaces_one_still_being_thought_about(self):
        self.quick("first question")
        self.wait_asked(1)
        self.quick("second question")
        self.wait_asked(2)
        self.free.set()
        self.assertEqual(self.spoken(), ["Hello."])
        self.assertEqual(self.asked[1], ["second question"])

    def test_a_cut_before_the_lane_is_listening_still_counts(self):
        entered, go = threading.Event(), threading.Event()
        converse = self.lane.converse

        def late(token, text):
            entered.set()
            go.wait(5)
            return converse(token, text)

        self.lane.converse = late
        self.free.set()
        self.quick("first question")
        self.assertTrue(entered.wait(5))
        self.quick("stop")
        go.set()
        self.assertEqual(self.spoken(), [])

    def test_an_error_after_stop_is_not_spoken(self):
        entered, go = threading.Event(), threading.Event()

        def broken(token, text):
            entered.set()
            go.wait(5)
            raise LaneError("gone")

        self.lane.converse = broken
        self.quick("first question")
        self.assertTrue(entered.wait(5))
        self.quick("stop")
        go.set()
        self.assertEqual(self.spoken(), [])

    def test_a_stuck_lane_does_not_hold_up_another(self):
        self.board.lanes["claude"] = FakeTalkLane("claude", "Claude", reply="Here.")
        self.quick("first question")  # Qwen is still thinking
        self.wait_asked(1)
        self.lane.interrupt = lambda token: None  # and cannot be stopped
        self.quick("switchboard")
        self.quick("connect me to Claude")
        self.quick("are you there")
        deadline = time.monotonic() + 3
        said = []
        while "Here." not in said and time.monotonic() < deadline:
            said += [out.text for out in self.board.tick("s")]
            time.sleep(0.01)
        self.assertIn("Here.", said)

    def test_a_busy_model_says_so(self):
        self.status = 429
        self.quick("are you there")
        self.assertEqual(self.spoken(), ["the local model is busy"])


if __name__ == "__main__":
    unittest.main()
