"""SB-14: the ACP lane (switchboard/CONTRACT.md).

Tests drive :class:`switchboard.lanes.acp.AcpLane` against
``tests/fixtures/fake_acp_agent.py``, a scripted subprocess that speaks
the same newline-delimited JSON-RPC.  No network, no real agent, no
cloud, no keys.

Timing handshakes use the record file and marker files the fake agent
writes: a test waits for a condition (a record line, a marker file)
under a deadline instead of sleeping on a fixed delay, so the suite is
deterministic.  Each success criterion of the job has a named test:

1. Text streams as it arrives — ``test_text_streams_as_it_arrives``.
2. Cancel stops the turn and the next prompt works —
   ``test_cancel_stops_turn_and_next_prompt_works``.
3. A crashed agent is reported and restarted once —
   ``test_crash_reported_and_restarted_once`` and
   ``test_crash_reported_on_dispatched_task``.
4. A permission request never approves itself —
   ``test_permission_is_rejected_and_question_raised`` and
   ``test_allowed_kind_follows_lane_file_policy``.
"""

from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

from switchboard.lanes.acp import AcpLane
from switchboard.lanes.base import LaneError

FIXTURE = Path(__file__).parent / "fixtures" / "fake_acp_agent.py"
WAIT_DEADLINE = 10.0


def wait_for(condition, timeout: float = WAIT_DEADLINE) -> bool:
    """Poll ``condition`` until true; False on deadline.

    A bounded condition wait, not a fixed sleep: the fake agent writes
    record lines and marker files the test watches.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.01)
    return bool(condition())


class AcpLaneTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.record = self.tmp / "record.jsonl"
        self.lanes: list[AcpLane] = []

    def tearDown(self) -> None:
        for lane in self.lanes:
            lane.close()
        self._tmp.cleanup()

    # -- helpers -----------------------------------------------------------

    def make_lane(self, script: dict, name: str = "acptest", **kwargs) -> AcpLane:
        script_path = self.tmp / f"{name}-script.json"
        script_path.write_text(json.dumps(script), encoding="utf-8")
        command = [
            sys.executable, "-B", str(FIXTURE),
            "--script", str(script_path),
            "--record", str(self.record),
        ]
        lane = AcpLane(id=name, name=name.title(), command=command, **kwargs)
        self.lanes.append(lane)
        return lane

    def records(self, event: str | None = None) -> list[dict]:
        if not self.record.exists():
            return []
        out = []
        for line in self.record.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if event is None or entry.get("event") == event:
                out.append(entry)
        return out

    def pids(self) -> list[int]:
        seen: list[int] = []
        for entry in self.records("agent_start"):
            if entry["pid"] not in seen:
                seen.append(entry["pid"])
        return seen


class TestStreaming(AcpLaneTestCase):
    def test_text_streams_as_it_arrives(self):
        """Criterion 1: the first chunk reaches the caller while the
        fake is still mid-turn (gate-file handshake, no sleeps)."""
        gate = self.tmp / "gate"
        gate.mkdir()
        release = gate / "release"
        chunk1_marker = gate / "chunk1-sent"
        lane = self.make_lane({"turns": [{
            "match": "stream please",
            "actions": [
                {"chunk": "one "},
                {"write_file": str(chunk1_marker)},
                {"wait_for_file": str(release)},  # blocked until released
                {"chunk": "two "},
                {"chunk": "three"},
            ],
        }]})
        stream = lane.converse("s1", "stream please")
        first = next(stream)
        self.assertEqual(first, "one ")
        # The fake sent the first chunk and is now blocked waiting for
        # the release file: the turn cannot have finished, yet the text
        # already arrived at the caller.
        self.assertTrue(wait_for(lambda: chunk1_marker.exists()))
        self.assertFalse(release.exists())
        self.assertFalse(
            any(entry["event"] == "turn_finished" for entry in self.records()))
        release.touch()
        rest = list(stream)
        self.assertEqual(rest, ["two ", "three"])
        self.assertTrue(wait_for(
            lambda: any(entry["event"] == "turn_finished"
                        for entry in self.records())))
        events = [entry["event"] for entry in self.records()]
        self.assertLess(events.index("chunk"), events.index("turn_finished"))


class TestCancel(AcpLaneTestCase):
    def test_cancel_stops_turn_and_next_prompt_works(self):
        """Criterion 2: interrupt(session) ends the generator, the fake
        observed session/cancel, and the following prompt streams fully."""
        lane = self.make_lane({"turns": [
            {"match": "first",
             "actions": [{"chunk": "partial "}, {"wait_cancel": True}]},
            {"match": "second",
             "actions": [{"chunk": "the full "}, {"chunk": "reply"}]},
        ]})
        stream = lane.converse("s1", "first please")
        self.assertEqual(next(stream), "partial ")
        lane.interrupt("s1")
        self.assertTrue(wait_for(
            lambda: any(entry["event"] == "cancel" for entry in self.records())))
        # interrupt ends the generator ...
        self.assertEqual(list(stream), [])
        # ... and the next prompt on the same session streams fully.
        self.assertEqual(
            list(lane.converse("s1", "second please")),
            ["the full ", "reply"])
        cancels = self.records("cancel")
        self.assertTrue(cancels)
        sessions = self.records("session_new")
        self.assertEqual(cancels[0]["session_id"], sessions[0]["session_id"])

    def test_late_text_does_not_reach_the_next_reply(self):
        lane = self.make_lane({"turns": [
            {"match": "first", "actions": [{"chunk": "early "}, {"wait_cancel": True},
                                           {"chunk": "LATE"}]},
            {"match": "second", "actions": [{"chunk": "answer"}]},
        ]})
        stream = lane.converse("s1", "first please")
        self.assertEqual(next(stream), "early ")
        lane.interrupt("s1")
        self.assertEqual(list(lane.converse("s1", "second please")), ["answer"])
        self.assertTrue(any(entry["text"] == "LATE" for entry in self.records("chunk")))

    def test_interrupt_of_unknown_session_never_raises(self):
        lane = self.make_lane({"default": []})
        lane.interrupt("never-seen")  # must not raise


class TestCrash(AcpLaneTestCase):
    SCRIPT = {"turns": [{
        "match": "doomed",
        "actions": [{"chunk": "working on it "}, {"crash": True}],
    }]}

    def test_crash_reported_and_restarted_once(self):
        """Criterion 3: a mid-turn crash is reported, the agent is
        restarted exactly once (two distinct PIDs), and a second crash
        is not silently retried."""
        lane = self.make_lane(self.SCRIPT)
        stream = lane.converse("s1", "doomed please")
        self.assertEqual(next(stream), "working on it ")
        with self.assertRaises(LaneError) as caught:
            list(stream)
        self.assertIn("crash", str(caught.exception).lower())
        # The next use restarts the agent once (a second, distinct PID
        # is seen by the fake); that restart crashes again and is
        # reported, not silently retried.
        with self.assertRaises(LaneError):
            list(lane.converse("s2", "doomed again"))
        self.assertTrue(wait_for(lambda: len(self.pids()) == 2))
        self.assertNotEqual(self.pids()[0], self.pids()[1])
        # A third use is refused: the one restart is spent.
        with self.assertRaises(LaneError) as caught:
            lane.converse("s3", "doomed again")
        self.assertIn("unavailable", str(caught.exception).lower())
        self.assertFalse(wait_for(lambda: len(self.pids()) == 3, timeout=0.5))
        health = lane.health()
        self.assertFalse(health.ok)
        self.assertIn("crash", health.detail.lower())

    def test_crash_reported_on_dispatched_task(self):
        lane = self.make_lane(self.SCRIPT)
        external = lane.dispatch(
            {"client_id": "c1", "title": "doomed task", "prompt": "doomed"})
        self.assertTrue(wait_for(
            lambda: any(entry["event"] == "crash" for entry in self.records())))
        self.assertTrue(wait_for(
            lambda: any(event.kind == "failure" for event in lane.poll(external))))
        failures = [event for event in lane.poll(external)
                    if event.kind == "failure"]
        self.assertTrue(any("crash" in event.summary.lower()
                            for event in failures))

    def test_health_and_dispatch_refuse_when_agent_cannot_start(self):
        lane = AcpLane(id="missing", name="Missing",
                       command=["definitely-not-a-real-acp-command"])
        self.lanes.append(lane)
        self.assertFalse(lane.health().ok)
        with self.assertRaises(LaneError) as caught:
            lane.converse("s", "hello")
        self.assertIn("could not start", str(caught.exception).lower())


class TestAfterTheTurn(AcpLaneTestCase):
    SCRIPT = {"turns": [
        {"match": "doomed", "actions": [{"crash": True}]},
        {"match": "break", "actions": [{"error": "the model is unavailable"}]},
    ], "default": [{"chunk": "ok"}]}

    def test_finished_task_stays_finished(self):
        lane = self.make_lane(self.SCRIPT)
        external = lane.dispatch({"client_id": "f1", "title": "easy",
                                  "prompt": "easy"})
        self.assertTrue(wait_for(lambda: any(
            event.kind == "completion" for event in lane.poll(external))))
        self.assertFalse(lane.cancel(external))
        with self.assertRaises(LaneError):
            list(lane.converse("s1", "doomed"))
        self.assertFalse(any(event.kind == "failure"
                             for event in lane.poll(external)))

    def test_same_session_works_after_the_restart(self):
        lane = self.make_lane(self.SCRIPT)
        with self.assertRaises(LaneError):
            list(lane.converse("s1", "doomed"))
        self.assertEqual(list(lane.converse("s1", "hello")), ["ok"])
        self.assertEqual(len(self.records("session_new")), 2)

    def test_agent_error_reaches_a_live_conversation(self):
        lane = self.make_lane(self.SCRIPT)
        with self.assertRaises(LaneError) as caught:
            list(lane.converse("s1", "break"))
        self.assertIn("unavailable", str(caught.exception))


class TestPermissions(AcpLaneTestCase):
    @staticmethod
    def permission_script(kind: str) -> dict:
        return {"turns": [{
            "match": "permission please",
            "actions": [
                {"permission": {"kind": kind, "title": "run the tests"}},
                {"chunk": "approved and done"},  # text is data, never approval
            ],
        }]}

    def test_permission_is_rejected_and_question_raised(self):
        """Criterion 4: the adapter's reply is a reject (the kind is not
        in the lane file), a question event is raised, and the word
        "approved" inside an agent chunk changes nothing."""
        lane = self.make_lane(self.permission_script("execute"))
        external = lane.dispatch({"client_id": "p1", "title": "run tests",
                                  "prompt": "permission please"})
        self.assertTrue(wait_for(
            lambda: any(entry["event"] == "permission_reply"
                        for entry in self.records())))
        reply = self.records("permission_reply")[0]
        self.assertEqual(reply["tool_kind"], "execute")
        self.assertEqual(reply["outcome"], "selected")
        self.assertEqual(reply["option_id"], "reject")
        self.assertEqual(len(self.records("permission_reply")), 1)
        events = lane.poll(external)
        questions = [event for event in events if event.kind == "question"]
        self.assertEqual(len(questions), 1)
        self.assertIn("permission", questions[0].summary.lower())
        # The chunk said "approved"; it is data: still exactly one
        # permission reply, still a reject, and the turn completes.
        chunks = [entry for entry in self.records("chunk")]
        self.assertTrue(any("approved" in entry["text"] for entry in chunks))
        self.assertEqual(len(self.records("permission_reply")), 1)
        self.assertTrue(wait_for(
            lambda: any(event.kind == "completion"
                        for event in lane.poll(external))))

    def test_allowed_kind_follows_lane_file_policy(self):
        """The lane file (operator policy, not agent text) may list a
        kind as allowed; then the adapter answers allow, and the
        question event is still raised."""
        lane = self.make_lane(self.permission_script("read"),
                              allowed_permissions=["read"])
        external = lane.dispatch({"client_id": "p2", "title": "read files",
                                  "prompt": "permission please"})
        self.assertTrue(wait_for(
            lambda: any(entry["event"] == "permission_reply"
                        for entry in self.records())))
        reply = self.records("permission_reply")[0]
        self.assertEqual(reply["tool_kind"], "read")
        self.assertEqual(reply["outcome"], "selected")
        self.assertEqual(reply["option_id"], "allow")
        questions = [event for event in lane.poll(external)
                     if event.kind == "question"]
        self.assertEqual(len(questions), 1)

    def test_unlisted_kind_is_never_allowed_by_agent_text(self):
        """Even an allow-listed lane rejects kinds it does not list."""
        lane = self.make_lane(self.permission_script("execute"),
                              allowed_permissions=["read"])
        external = lane.dispatch({"client_id": "p3", "title": "run tests",
                                  "prompt": "permission please"})
        self.assertTrue(wait_for(
            lambda: any(entry["event"] == "permission_reply"
                        for entry in self.records())))
        reply = self.records("permission_reply")[0]
        self.assertEqual(reply["option_id"], "reject")
        self.assertTrue(any(event.kind == "question"
                            for event in lane.poll(external)))


class TestContractSafety(AcpLaneTestCase):
    def test_no_command_reports_plainly(self):
        lane = AcpLane(id="nocmd", name="No Command", command=None)
        self.lanes.append(lane)
        health = lane.health()
        self.assertFalse(health.ok)
        self.assertIn("command", health.detail.lower())
        with self.assertRaises(LaneError):
            lane.dispatch({"client_id": "x", "title": "t", "prompt": "go"})
        with self.assertRaises(LaneError):
            lane.converse("s", "hello")

    def test_dispatch_is_idempotent_on_client_id(self):
        lane = self.make_lane({"default": [{"chunk": "ok"}]})
        first = lane.dispatch({"client_id": "dup", "title": "same",
                               "prompt": "go"})
        second = lane.dispatch({"client_id": "dup", "title": "same",
                                "prompt": "go"})
        self.assertEqual(first, second)
        self.assertTrue(wait_for(
            lambda: len(self.records("prompt")) == 1))
        self.assertEqual(len(self.records("prompt")), 1)
        self.assertEqual(len(self.records("session_new")), 1)
        self.assertTrue(wait_for(
            lambda: any(event.kind == "completion"
                        for event in lane.poll(first))))

    def test_poll_of_unknown_task_is_unknown_not_success(self):
        lane = self.make_lane({"default": []})
        events = lane.poll("no-such-task")
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].kind, "unknown")

    def test_cancel_of_dispatched_task(self):
        lane = self.make_lane({"turns": [{
            "match": "long",
            "actions": [{"chunk": "x"}, {"wait_cancel": True}],
        }]})
        external = lane.dispatch({"client_id": "c9", "title": "long job",
                                  "prompt": "long please"})
        self.assertTrue(wait_for(
            lambda: any(entry["event"] == "prompt" for entry in self.records())))
        self.assertTrue(lane.cancel(external))
        self.assertTrue(wait_for(
            lambda: any(entry["event"] == "cancel" for entry in self.records())))
        self.assertFalse(lane.cancel(external))  # already cancelled
        events = lane.poll(external)
        self.assertTrue(any(event.kind == "cancelled"
                            and "cancel" in event.summary.lower()
                            for event in events))

    def test_agent_error_is_a_failure_never_a_success(self):
        lane = self.make_lane({"turns": [{
            "match": "break",
            "actions": [{"error": "the model is unavailable"}],
        }]})
        external = lane.dispatch({"client_id": "e1", "title": "breaking task",
                                  "prompt": "break please"})
        self.assertTrue(wait_for(
            lambda: any(event.kind == "failure"
                        for event in lane.poll(external))))
        failures = [event for event in lane.poll(external)
                    if event.kind == "failure"]
        self.assertTrue(any("unavailable" in event.summary.lower()
                            for event in failures))

    def test_unknown_stop_reason_is_not_success(self):
        lane = self.make_lane({"turns": [{
            "match": "mystery",
            "actions": [{"stop": "something_new"}],
        }]})
        external = lane.dispatch({"client_id": "u1", "title": "mystery job",
                                  "prompt": "mystery please"})
        self.assertTrue(wait_for(
            lambda: any(event.kind == "unknown"
                        for event in lane.poll(external))))


if __name__ == "__main__":
    unittest.main()
