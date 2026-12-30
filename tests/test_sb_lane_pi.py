"""SB-05: Pi Swarm lane against a real temporary supervisor queue.

Every lane here is pointed at a queue inside a TemporaryDirectory
(explicit queue_dir, which also sets PI_QUEUE_DIR for the supervisor
subprocess), so the real ~/pi-queue is never touched.
"""

import json
import os
from pathlib import Path
import tempfile
import unittest

from switchboard.lanes.base import LaneError
from switchboard.lanes.pi_queue import PiQueueLane, external_id_for

# Variables that could redirect the supervisor at a real queue/logs.
PI_ENV = [name for name in os.environ if name.startswith("PI_")]


class PiLaneFixture(unittest.TestCase):
    def setUp(self):
        base = tempfile.TemporaryDirectory()
        self.addCleanup(base.cleanup)
        self.root = Path(base.name)
        self.queue = self.root / "queue"
        self.repo = self.root / "repo"
        (self.repo / ".git").mkdir(parents=True)
        self.env = {name: None for name in PI_ENV}

    def lane(self, **kwargs):
        kwargs.setdefault("queue_dir", self.queue)
        kwargs.setdefault("repo", self.repo)
        kwargs.setdefault("env", self.env)
        return PiQueueLane(**kwargs)

    def write_record(self, state, external_id, **record):
        folder = self.queue / state
        folder.mkdir(parents=True, exist_ok=True)
        payload = {"id": external_id, "title": "tidy the shed"} | record
        (folder / f"{external_id}.json").write_text(json.dumps(payload))
        return payload

    def queued_records(self):
        folder = self.queue / "queued"
        return [json.loads(path.read_text())
                for path in sorted(folder.glob("*.json"))] if folder.exists() else []


class DispatchTest(PiLaneFixture):
    def test_real_temporary_queue_accepts_the_job(self):
        lane = self.lane()
        external_id = lane.dispatch({
            "client_id": "call-1-task-1",
            "title": "tidy the shed",
            "prompt": "Tidy the shed and report what changed.",
        })
        self.assertEqual(external_id, external_id_for("call-1-task-1"))
        records = self.queued_records()
        self.assertEqual(len(records), 1)
        record = records[0]
        self.assertEqual(record["id"], external_id)
        self.assertEqual(record["clientId"], "call-1-task-1")
        self.assertEqual(record["prompt"], "Tidy the shed and report what changed.")
        self.assertEqual(record["repo"], str(self.repo))
        # A full plan object went through the supervisor's plan gate.
        plan = record["plan"]
        for field in ("why", "how", "successCriteria", "nonGoals",
                      "inputs", "stopConditions", "assumptions"):
            self.assertTrue(plan[field], field)
        events = lane.poll(external_id)
        self.assertEqual([(event.kind, event.key) for event in events],
                         [("progress", f"{external_id}:queued")])

    def test_dispatch_is_idempotent_on_client_id(self):
        task = {"client_id": "same-task", "title": "tidy", "prompt": "Tidy."}
        first = self.lane().dispatch(task)
        # Same lane, then a fresh lane (restart): still one queued job.
        lane = self.lane()
        self.assertEqual(lane.dispatch(task), first)
        self.assertEqual(lane.dispatch(task), first)
        self.assertEqual(len(self.queued_records()), 1)

    def test_client_ids_that_sanitise_alike_still_differ(self):
        self.assertNotEqual(external_id_for("Task A!"), external_id_for("task-a?"))
        long_a = "x" * 60 + "-a"
        long_b = "x" * 60 + "-b"
        self.assertNotEqual(external_id_for(long_a), external_id_for(long_b))
        for client_id in ("Task A!", long_a):
            self.assertLessEqual(len(external_id_for(client_id)), 40)

    def test_supplied_plan_is_used_and_gate_refusal_is_a_failure(self):
        plan = {
            "why": "w", "how": "h", "successCriteria": ["s"],
            "nonGoals": ["n"], "inputs": ["i"], "stopConditions": ["stop"],
            "assumptions": ["a"],
        }
        self.lane().dispatch({"client_id": "planned", "title": "t",
                               "prompt": "p", "plan": plan})
        self.assertEqual(self.queued_records()[0]["plan"], plan)
        with self.assertRaises(LaneError):
            self.lane().dispatch({"client_id": "unplanned", "title": "t",
                                   "prompt": "p", "plan": {"why": "only why"}})
        self.assertEqual(len(self.queued_records()), 1)

    def test_registry_style_command_with_trailing_submit(self):
        # The lane file spells the dispatch command whole, with a
        # repo-relative script path; cancel must still work.
        lane = self.lane(
            id="pi", name="Pi",
            command=["python3", "supervisor/pi_supervisor.py", "submit"])
        external_id = lane.dispatch(
            {"client_id": "registry-style", "title": "tidy", "prompt": "Tidy."})
        self.assertEqual(len(self.queued_records()), 1)
        self.assertTrue(lane.cancel(external_id))

    def test_dispatch_without_words_refuses(self):
        with self.assertRaises(LaneError):
            self.lane().dispatch({"client_id": "empty", "title": "", "prompt": ""})
        self.assertEqual(self.queued_records(), [])


class PollTest(PiLaneFixture):
    def poll_one(self, state, external_id="sb-job", **record):
        self.write_record(state, external_id, **record)
        events = self.lane().poll(external_id)
        self.assertEqual(len(events), 1)
        return events[0]

    def test_missing_record_is_unknown_not_success(self):
        lane = self.lane()
        events = lane.poll("sb-never-dispatched")
        self.assertEqual([event.kind for event in events], ["unknown"])
        self.assertNotIn("completion", [event.kind for event in events])
        # Polling is read-only: it does not create the queue.
        self.assertFalse(self.queue.exists())

    def test_failed_judge_is_reported_as_failure(self):
        event = self.poll_one(
            "failed",
            result={"status": "failed", "reason": "role_verdict_failed",
                    "detail": "role verdict failed (tester=pass, judge=fail)",
                    "roleVerdicts": {"tester": "pass", "judge": "fail"}})
        self.assertEqual(event.kind, "failure")
        self.assertIn("judge", event.summary)
        # Same verdict in a done record is still a failure, never success.
        event = self.poll_one(
            "done", "sb-job-2",
            result={"status": "done", "reason": "success",
                    "roleVerdicts": {"tester": "pass", "judge": "fail"}})
        self.assertEqual(event.kind, "failure")

    def test_done_is_completion_only_when_verified(self):
        event = self.poll_one(
            "done",
            result={"status": "done", "reason": "success",
                    "detail": "tester and judge passed",
                    "verification": "passed",
                    "roleVerdicts": {"tester": "pass", "judge": "pass"}})
        self.assertEqual(event.kind, "completion")
        # Done with no verdict evidence is unclear: a question.
        event = self.poll_one(
            "done", "sb-job-2",
            result={"status": "done", "reason": "success"})
        self.assertEqual(event.kind, "question")

    def test_needs_review_and_unclear_results_are_questions(self):
        event = self.poll_one(
            "needs_review",
            result={"status": "needs_review", "reason": "not_reviewed",
                    "detail": "built without a tester or judge"})
        self.assertEqual(event.kind, "question")
        # Result inside disagrees with the directory it sits in.
        event = self.poll_one(
            "done", "sb-job-2", result={"status": "banana"})
        self.assertEqual(event.kind, "question")
        # Held in the queue needs an operator look.
        event = self.poll_one(
            "queued", "sb-job-3",
            result={"status": "held", "reason": "profile_unavailable",
                    "detail": "selected local profile did not pass readiness"})
        self.assertEqual(event.kind, "question")

    def test_claimed_and_retry_are_progress_with_stable_keys(self):
        lane = self.lane()
        self.write_record("claimed", "sb-running")
        first = lane.poll("sb-running")
        second = lane.poll("sb-running")
        self.assertEqual([event.kind for event in first], ["progress"])
        self.assertEqual([event.key for event in first],
                         [event.key for event in second])

    def test_unreadable_record_is_a_question_not_success(self):
        folder = self.queue / "done"
        folder.mkdir(parents=True)
        (folder / "sb-broken.json").write_text("{not json")
        events = self.lane().poll("sb-broken")
        self.assertEqual([event.kind for event in events], ["question"])

    def test_record_text_is_redacted_in_summaries(self):
        event = self.poll_one(
            "failed",
            result={"status": "failed", "reason": "ambiguous_side_effect",
                    "detail": "runner said api_key=supersecretvalue123"})
        self.assertEqual(event.kind, "failure")
        self.assertNotIn("supersecretvalue123", event.summary)


class CancelAndHealthTest(PiLaneFixture):
    def test_cancel_queued_job_through_supervisor(self):
        lane = self.lane()
        external_id = lane.dispatch(
            {"client_id": "cancel-me", "title": "tidy", "prompt": "Tidy."})
        self.assertTrue(lane.cancel(external_id))
        self.assertTrue((self.queue / "cancelled" / f"{external_id}.json").exists())
        self.assertEqual([event.kind for event in lane.poll(external_id)],
                         ["cancelled"])
        # Already cancelled, and never existed: this call cancels nothing.
        self.assertFalse(lane.cancel(external_id))
        self.assertFalse(lane.cancel("sb-never-dispatched"))

    def test_health_ok_and_never_raises(self):
        self.assertTrue(self.lane().health().ok)
        broken = self.lane(supervisor=self.root / "no-such-supervisor.py")
        health = broken.health()
        self.assertFalse(health.ok)
        self.assertIn("not found", health.detail)

    def test_lane_identity(self):
        lane = self.lane()
        self.assertEqual((lane.id, lane.name, lane.live, lane.cost_class),
                         ("pi", "Pi Swarm", False, "free"))
        with self.assertRaises(LaneError):
            lane.converse("session", "hello")


if __name__ == "__main__":
    unittest.main()
