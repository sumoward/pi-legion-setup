"""Advice-only failover suggestions (route-02).

Pure decision function tests plus in-process finish() receipts proving the
suggestion is recorded with the attempt and the work trail, that mode off
records nothing, and that a crash inside the function cannot change a job's
result. Nothing here dispatches anything: the queue still runs local only.

Run: python3 -B -m unittest tests.test_failover
"""
import contextlib
import copy
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]

from supervisor import failover, pi_supervisor  # noqa: E402

SHIPPED = failover.load_settings()
CLOUD_OR_EXTERNAL = {"opencode-free", "claude-direct", "antigravity", "devin", "kimi-api",
                     "copilot-free", "grok-build", "codex-subscription", "anthropic-api",
                     "openai-api", "gemini-api"}
MAPPED_REASONS = ("deterministic_test_failure", "role_verdict_failed", "backend_overloaded",
                  "profile_unavailable", "transient_transport")
ALL_ROLES = ("lead", "builder", "tester", "judge", "worker", "reviewer", "architect",
             "default", None)


def settings_with(mode="advise", **failover_overrides):
    settings = copy.deepcopy(SHIPPED)
    settings["failover"] = dict(settings["failover"], mode=mode, **failover_overrides)
    return settings


def attempts(*providers):
    return [{"lease": "a" * 32, "startedAt": "2026-01-01T00:00:00+00:00",
             "status": "failed", "reason": "role_verdict_failed", "provider": p}
            for p in providers]


class SuggestLaneTests(unittest.TestCase):
    def test_no_privacy_never_gets_a_cloud_lane_for_every_role(self):
        for role in ALL_ROLES:
            for reason in MAPPED_REASONS:
                for privacy in (None, "secret", 5, "", True):
                    with self.subTest(role=role, reason=reason, privacy=privacy):
                        job = {"role": role, "privacy": privacy}
                        lane, _, _ = failover.suggest_lane(job, reason, attempts("basalt", "basalt"), SHIPPED)
                        self.assertTrue(lane is None or SHIPPED["lanes"][lane].get("privateOk") is True,
                                        f"{lane} is not a local/privateOk lane")
                        self.assertNotIn(lane, CLOUD_OR_EXTERNAL)

    def test_paid_lanes_are_never_suggested_even_when_public(self):
        for reason in MAPPED_REASONS:
            with self.subTest(reason=reason):
                lane, _, _ = failover.suggest_lane(
                    {"role": "worker", "privacy": "public"}, reason,
                    attempts("basalt", "basalt"), SHIPPED)
                self.assertNotEqual(lane, "kimi-api")
                self.assertNotIn(lane, {"kimi-api", "anthropic-api", "openai-api", "gemini-api"})
        # Across every rule, a paid lane is never the suggestion.
        for role in SHIPPED["rules"]:
            lane, _, _ = failover.suggest_lane({"role": role, "privacy": "public"},
                                            "backend_overloaded", attempts("basalt", "basalt"), SHIPPED)
            if lane is not None:
                self.assertNotEqual(SHIPPED["lanes"][lane]["costClass"], "paid")

    def test_unmapped_reason_never_moves(self):
        for reason in ("worktree_error", "turn_budget_exhausted", "success", "cancelled", None):
            with self.subTest(reason=reason):
                lane, why, _ = failover.suggest_lane({"role": "worker"}, reason,
                                                  attempts("basalt", "basalt"), SHIPPED)
                self.assertIsNone(lane)
                self.assertIsInstance(why, str)

    def test_reason_not_in_move_on_never_moves(self):
        settings = settings_with(moveOn=["rate_limited"])
        for reason in MAPPED_REASONS:
            if reason == "backend_overloaded":
                continue  # the one mapped reason that is in moveOn
            with self.subTest(reason=reason):
                lane, why, _ = failover.suggest_lane({"role": "worker", "privacy": "public"},
                                                  reason, attempts("basalt", "basalt"), settings)
                self.assertIsNone(lane)
                self.assertIn("moveOn", why)
        lane, _, _ = failover.suggest_lane({"role": "worker", "privacy": "public"},
                                        "backend_overloaded", attempts("basalt", "basalt"), settings)
        self.assertIsNotNone(lane)

    def test_move_after_failures_threshold(self):
        # Shipped config sets moveAfterFailures 2 (pinned); one attempt is not
        # ready, but the would-be lane is still worked out below the threshold.
        self.assertEqual(SHIPPED["failover"]["moveAfterFailures"], 2)
        lane, why, ready = failover.suggest_lane({"role": "worker", "privacy": "public"},
                                          "backend_overloaded", attempts("basalt"), SHIPPED)
        self.assertIsNotNone(lane)
        self.assertFalse(ready)
        self.assertIn("moveAfterFailures", why)
        self.assertIn("1 more failure(s) needed", why)
        lane, why, ready = failover.suggest_lane({"role": "worker", "privacy": "public"},
                                        "backend_overloaded", attempts("basalt", "basalt"), SHIPPED)
        self.assertIsNotNone(lane)
        self.assertTrue(ready)
        # Unset moveAfterFailures defaults to 1: one attempt is already enough.
        settings = settings_with()
        del settings["failover"]["moveAfterFailures"]
        lane, _, ready = failover.suggest_lane({"role": "worker", "privacy": "public"},
                                        "backend_overloaded", attempts("basalt"), settings)
        self.assertIsNotNone(lane)
        self.assertTrue(ready)

    def test_tried_providers_are_excluded(self):
        lane, _, _ = failover.suggest_lane({"role": "worker", "privacy": "public"},
                                        "backend_overloaded", attempts("basalt", "opencode"), SHIPPED)
        self.assertNotEqual(SHIPPED["lanes"][lane]["provider"], "opencode")

    def test_disabled_and_unverified_lanes_are_never_suggested(self):
        settings = {
            "lanes": {
                "off-lane": {"id": "off-lane", "enabled": False, "termsStatus": "allowed",
                             "costClass": "free", "privateOk": True, "provider": "p1"},
                "shaky-lane": {"id": "shaky-lane", "enabled": True, "termsStatus": "unverified",
                               "costClass": "free", "privateOk": True, "provider": "p2"},
                "good-lane": {"id": "good-lane", "enabled": True, "termsStatus": "allowed",
                              "costClass": "free", "privateOk": True, "provider": "p3"},
            },
            "rules": {"default": {"lanes": ["off-lane", "shaky-lane", "good-lane"]}},
            "failover": {"mode": "advise", "moveOn": ["rate_limited"], "finishLane": "good-lane"},
        }
        lane, _, _ = failover.suggest_lane({"role": "worker"}, "backend_overloaded",
                                        attempts("p1", "p2"), settings)
        self.assertEqual(lane, "good-lane")

    def test_judge_prefers_a_different_provider_when_one_is_available(self):
        lane, why, _ = failover.suggest_lane({"role": "judge", "privacy": "public"},
                                          "role_verdict_failed", attempts("basalt", "basalt"), SHIPPED)
        self.assertEqual(lane, "opencode-free")
        self.assertNotEqual(SHIPPED["lanes"][lane]["provider"], "basalt")
        self.assertIn("judge", why)

    def test_judge_falls_back_gracefully_when_it_cannot_differ(self):
        settings = {
            "lanes": {"basalt-only": {"id": "basalt-only", "enabled": True,
                                      "termsStatus": "allowed", "costClass": "local",
                                      "privateOk": True, "provider": "basalt"}},
            "rules": {"judge": {"lanes": ["basalt-only"]}},
            "failover": {"mode": "advise", "moveOn": ["judge_rejected"]},
        }
        lane, _, _ = failover.suggest_lane({"role": "judge", "provider": "basalt", "privacy": "private"},
                                        "role_verdict_failed", attempts(None, None), settings)
        self.assertEqual(lane, "basalt-only")

    def test_finish_lane_is_the_last_resort(self):
        # Private lead job: every other lane in the lead rule is cloud, and the
        # local basalt lanes were already tried, so the finish lane is suggested.
        lane, why, _ = failover.suggest_lane({"role": "lead"}, "deterministic_test_failure",
                                          attempts("basalt", "basalt"), SHIPPED)
        self.assertEqual(lane, SHIPPED["failover"]["finishLane"])
        self.assertIn("finish", why)
        # With no usable finish lane either, the job stays put.
        settings = settings_with(finishLane="no-such-lane")
        lane, why, _ = failover.suggest_lane({"role": "local-only"}, "backend_overloaded",
                                          attempts("basalt", "basalt"), settings)
        self.assertIsNone(lane)
        self.assertIn("stays failed", why)

    def test_bad_shapes_never_raise_and_always_return_a_triple(self):
        for job, reason, attempts_, settings in (
                (None, "backend_overloaded", attempts("basalt"), SHIPPED),
                ("job", "backend_overloaded", None, SHIPPED),
                ({}, None, [], None),
                ({}, {}, [None, "x"], {"failover": None, "lanes": None, "rules": None}),
        ):
            with self.subTest(job=job, reason=reason):
                result = failover.suggest_lane(job, reason, attempts_, settings)
                self.assertEqual(len(result), 3)
                lane, why, ready = result
                self.assertIsInstance(why, str)
                self.assertIsInstance(ready, bool)
                if not (isinstance(reason, str) and reason in MAPPED_REASONS):
                    self.assertIsNone(lane)  # unmapped reason never moves


class FinishAdviceTests(unittest.TestCase):
    """In-process finish() on a fabricated claimed task: advice recorded with
    the attempt and the work trail; nothing dispatched; results unchanged."""

    def setUp(self):
        base = tempfile.TemporaryDirectory()
        self.addCleanup(base.cleanup)
        root = Path(base.name)
        self.root = root
        env = {"PI_QUEUE_DIR": str(root / "queue"), "PI_LOG_DIR": str(root / "logs"),
               "PI_REPORT_DIR": str(root / "reports"),
               "PI_COST_LEDGER_PATH": str(root / "logs/cost.jsonl"),
               "PI_RUN_LEDGER_PATH": str(root / "logs/run.jsonl"),
               "PI_CORRECTIONS_PATH": str(root / "logs/corrections.jsonl"),
               "PI_WORK_TRAIL_PATH": str(root / "logs/trail.jsonl")}
        env_patch = mock.patch.dict(os.environ, env)
        env_patch.start()
        self.addCleanup(env_patch.stop)
        (root / "queue").mkdir(parents=True, exist_ok=True, mode=0o700)
        for state in pi_supervisor.STATES:  # umask may allow group write; Queue demands 0700
            (root / "queue" / state).mkdir(exist_ok=True, mode=0o700)
        self.queue = pi_supervisor.Queue()
        self.trail = root / "logs" / "trail.jsonl"

    def finish_failed(self, task, reason="deterministic_test_failure", detail="tests failed",
                      **evidence):
        path = self.queue.root / "claimed" / f"{task['id']}.json"
        pi_supervisor.write(path, task)
        pi_supervisor.Queue.finish(self.queue, path, task, "failed", reason, detail, 65, **evidence)
        receipt = json.loads((self.queue.root / "failed" / f"{task['id']}.json").read_text())
        return receipt, receipt["attempts"][-1]

    def claimed_task(self, **extra):
        task = {"id": "fo-1", "_claim": {"lease": "b" * 32, "at": "2026-01-01T00:00:00+00:00"},
                "attempts": []}
        task.update(extra)
        return task

    def test_mode_off_leaves_receipts_exactly_as_today(self):
        off = {"failover": {"mode": "off"}, "lanes": {}, "rules": {}}
        task = self.claimed_task(attempts=[{"lease": "a" * 32, "startedAt": "2026-01-01T00:00:00+00:00",
                                            "status": "failed", "reason": "deterministic_test_failure",
                                            "provider": "basalt"}])
        with mock.patch.object(pi_supervisor, "_failover_settings", return_value=off):
            receipt, attempt = self.finish_failed(task)
        self.assertEqual(receipt["result"]["status"], "failed")
        self.assertEqual(receipt["_destination"], "failed")
        self.assertNotIn("failover", attempt)
        self.assertNotIn("failover", receipt["result"])
        record = json.loads(self.trail.read_text().splitlines()[-1])
        self.assertEqual(set(record), {"ts", "taskId", "lease", "attempt", "inputs", "decisions",
                                       "commands", "verification", "evidence", "cost",
                                       "uncertainty", "outcome"})
        self.assertNotIn("failover", record["evidence"])
        self.assertNotIn("failover", receipt)

    def test_mode_advise_records_the_suggestion_with_attempt_and_trail(self):
        # A job that failed once: zero attempts on file, this finish is the first.
        task = self.claimed_task(role="judge", privacy="public")
        with mock.patch.object(pi_supervisor, "_failover_settings", return_value=SHIPPED):
            receipt, attempt = self.finish_failed(
                task, reason="role_verdict_failed", detail="judge rejected",
                provider="basalt", model="qwen4")
        # State stays failed and the reason is untouched: advice changes nothing.
        self.assertEqual(receipt["result"]["status"], "failed")
        self.assertEqual(receipt["result"]["reason"], "role_verdict_failed")
        self.assertEqual(receipt["_destination"], "failed")
        # One failed attempt under moveAfterFailures 2: lane worked out, not ready.
        self.assertEqual(attempt["failover"]["lane"], "opencode-free")
        self.assertNotEqual(SHIPPED["lanes"][attempt["failover"]["lane"]]["provider"], "basalt")
        self.assertIsInstance(attempt["failover"]["reason"], str)
        self.assertFalse(attempt["failover"]["ready"])
        record = json.loads(self.trail.read_text().splitlines()[-1])
        self.assertEqual(record["evidence"]["failover"], attempt["failover"])
        # Nothing was dispatched elsewhere: the job simply sits in failed/.
        self.assertEqual(sorted(p.name for p in (self.queue.root / "failed").glob("*.json")),
                         ["fo-1.json"])

    def test_ready_true_once_attempts_reach_the_threshold(self):
        # Same job, one attempt already on file: this failure is attempt two.
        task = self.claimed_task(privacy="public", attempts=attempts("basalt"))
        with mock.patch.object(pi_supervisor, "_failover_settings", return_value=SHIPPED):
            _, attempt = self.finish_failed(task, reason="role_verdict_failed",
                                            detail="judge rejected")
        self.assertEqual(len(task["attempts"]), 2)
        self.assertEqual(attempt["failover"]["lane"], "opencode-free")
        self.assertTrue(attempt["failover"]["ready"])

    def test_unmapped_reason_records_a_null_lane_and_says_why(self):
        task = self.claimed_task(privacy="public", attempts=attempts("basalt"))
        with mock.patch.object(pi_supervisor, "_failover_settings", return_value=SHIPPED):
            receipt, attempt = self.finish_failed(task, reason="role_stopped")
        # The job result is untouched; the advice records lane null and why.
        self.assertEqual(receipt["result"]["reason"], "role_stopped")
        advice = attempt["failover"]
        self.assertIsNone(advice["lane"])
        self.assertIn("role_stopped", advice["reason"])
        self.assertIsInstance(advice["reason"], str)

    def test_marked_lane_is_not_named_in_the_recorded_advice(self):
        # route-03 lane state (out_of_credit, no reset) drops the lane out.
        (self.root / "logs").mkdir(parents=True, exist_ok=True)
        (self.root / "logs" / "lane-state.json").write_text(json.dumps(
            {"opencode-free": {"reason": "out_of_credit",
                               "markedAt": "2026-01-01T00:00:00+00:00"}}))
        task = self.claimed_task(privacy="public", attempts=attempts("basalt"))
        with mock.patch.object(pi_supervisor, "_failover_settings", return_value=SHIPPED):
            _, attempt = self.finish_failed(task, reason="role_verdict_failed")
        self.assertNotEqual(attempt["failover"]["lane"], "opencode-free")
        self.assertEqual(attempt["failover"]["lane"], "basalt-direct")  # the local finish lane

    def test_mode_on_records_too_and_still_runs_nothing_elsewhere(self):
        settings = settings_with(mode="on")
        task = self.claimed_task(privacy="public", attempts=attempts("basalt"))
        with mock.patch.object(pi_supervisor, "_failover_settings", return_value=settings):
            _, attempt = self.finish_failed(task, reason="backend_overloaded")
        self.assertEqual(attempt["failover"]["lane"], "opencode-free")

    def test_crash_inside_the_function_leaves_the_result_unchanged(self):
        task = self.claimed_task(privacy="public", attempts=attempts("basalt"))
        err = io.StringIO()
        with mock.patch.object(failover, "suggest_lane",
                               side_effect=RuntimeError("boom")) as crashed:
            with contextlib.redirect_stderr(err):
                receipt, attempt = self.finish_failed(task)
        crashed.assert_called_once()  # the crash really happened and was contained
        self.assertEqual(receipt["result"]["status"], "failed")
        self.assertEqual(receipt["_destination"], "failed")
        self.assertEqual(receipt["result"]["reason"], "deterministic_test_failure")
        self.assertEqual(receipt["result"]["detail"], "tests failed")
        self.assertEqual(receipt["result"]["exitCode"], 65)
        self.assertNotIn("failover", attempt)
        record = json.loads(self.trail.read_text().splitlines()[-1])
        self.assertNotIn("failover", record["evidence"])
        self.assertIn("Supervisor: failover advice skipped: boom", err.getvalue())

    def test_unreadable_settings_record_nothing(self):
        task = self.claimed_task(privacy="public", attempts=attempts("basalt"))
        with mock.patch.object(pi_supervisor, "_failover_settings", return_value=None):
            _, attempt = self.finish_failed(task)
        self.assertNotIn("failover", attempt)

    def test_unreadable_config_skips_advice_and_prints_one_line(self):
        # _failover_settings no longer swallows: the single named-error
        # handler in _failover_advice reports it and returns None.
        err = io.StringIO()
        with mock.patch.object(pi_supervisor, "FAILOVER_CONFIG",
                               self.root / "no-such-config.json"):
            with contextlib.redirect_stderr(err):
                advice = pi_supervisor._failover_advice(
                    {"attempts": attempts("basalt")}, "role_verdict_failed")
        self.assertIsNone(advice)
        self.assertIn("failover advice skipped", err.getvalue())

    def test_only_failed_jobs_get_advice(self):
        for state in ("done", "held", "retry", "cancelled"):
            with self.subTest(state=state):
                task = self.claimed_task(privacy="public", attempts=attempts("basalt"))
                path = self.queue.root / "claimed" / f"{task['id']}-{state}.json"
                pi_supervisor.write(path, task)
                with mock.patch.object(pi_supervisor, "_failover_settings", return_value=SHIPPED):
                    pi_supervisor.Queue.finish(self.queue, path, task, state, "some_reason",
                                               "detail", 0, provider="basalt")
                self.assertNotIn("failover", task["attempts"][-1])


if __name__ == "__main__":
    unittest.main()
