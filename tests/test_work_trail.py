import json
import os
from pathlib import Path
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
import io

from scripts import work_trail


def sample_task(**overrides):
    task = {
        "id": "audit-me",
        "prompt": "Implement the trail and report results",
        "repo": "/home/op/code/demo",
        "localProfile": "basalt",
        "acceptanceCriteria": ["All existing tests pass"],
        "verifyArgv": ["python3", "-m", "unittest"],
        "timeoutSec": 600,
        "idempotent": False,
    }
    task.update(overrides)
    return task


SAMPLE_EVIDENCE = {"worktree": "/wt", "branch": "pi/audit-me", "logFile": "/log",
                   "profile": "basalt", "provider": "basalt", "model": "qwen4"}
SAMPLE_TRAIL = {"commands": ["pi_local.py basalt --check -> rc 0"],
                "decisions": ["submission requested local profile 'basalt'"],
                "alternatives": ["other verified local profiles (ollama) were available"]}


class WorkTrailTests(unittest.TestCase):
    def build(self, **kwargs):
        task = kwargs.pop("task", sample_task())
        evidence = kwargs.pop("evidence", dict(SAMPLE_EVIDENCE))
        outcome = kwargs.pop("outcome", ("done", "success", "build handoff", 0))
        trail = kwargs.pop("trail", dict(SAMPLE_TRAIL))
        return work_trail.build_record(task, task.get("id", "audit-me"), "a" * 32,
                                       evidence, outcome, trail)

    def test_record_covers_required_audit_fields(self):
        record = self.build()
        self.assertEqual(record["trailVersion"], work_trail.TRAIL_VERSION)
        self.assertEqual(record["taskId"], "audit-me")
        self.assertEqual(record["lease"], "a" * 32)
        self.assertIsInstance(record["ts"], str)
        self.assertEqual(record["attempts"], 0)
        inputs = record["inputs"]
        self.assertEqual(inputs["prompt"], "Implement the trail and report results")
        self.assertEqual(inputs["repo"], "/home/op/code/demo")
        self.assertEqual(inputs["localProfile"], "basalt")
        self.assertIsNone(inputs["model"])
        self.assertEqual(inputs["acceptanceCriteria"], ["All existing tests pass"])
        self.assertEqual(inputs["verifyArgv"], ["python3", "-m", "unittest"])
        self.assertEqual(inputs["timeoutSec"], 600)
        self.assertIs(inputs["idempotent"], False)
        self.assertEqual(record["decisions"], SAMPLE_TRAIL["decisions"])
        self.assertEqual(record["alternatives"], SAMPLE_TRAIL["alternatives"])
        self.assertEqual(record["commands"], SAMPLE_TRAIL["commands"])
        self.assertEqual(record["evidence"]["worktree"], "/wt")
        self.assertEqual(record["evidence"]["logFile"], "/log")
        self.assertEqual(record["cost"], {"mode": "free", "costUsd": 0.0, "costKnown": True,
                                          "provider": "basalt", "model": "qwen4"})
        self.assertEqual(record["outcome"], {"state": "done", "reason": "success",
                                             "detail": "build handoff", "exitCode": 0})
        self.assertTrue(record["uncertainty"])

    def test_prompt_falls_back_and_is_capped(self):
        record = self.build(task=sample_task(prompt=None, purpose="  a\nb  ", title="ignored"))
        self.assertEqual(record["inputs"]["prompt"], "a b")
        long_run = self.build(task=sample_task(prompt="x" * (work_trail.MAX_PROMPT_CHARS + 50)))
        self.assertLessEqual(len(long_run["inputs"]["prompt"]), work_trail.MAX_PROMPT_CHARS + 1)
        self.assertTrue(long_run["inputs"]["prompt"].endswith("…"))

    def test_done_run_owes_review_and_tests(self):
        notes = " ".join(self.build()["uncertainty"])
        self.assertIn("independent review and tests still required", notes)

    def test_run_without_model_ran_states_absent_spend(self):
        evidence = {k: v for k, v in SAMPLE_EVIDENCE.items() if k not in {"provider", "model"}}
        evidence.update(provider="", model="")
        record = self.build(evidence=evidence, outcome=("held", "profile_unavailable", "held", 69))
        notes = " ".join(record["uncertainty"])
        self.assertIn("no model ran", notes)
        self.assertIn("restored before resubmission", notes)

    def test_uncertain_and_cancelled_runs_keep_their_notes(self):
        record = self.build(outcome=("failed", "ambiguous_side_effect", "lead review", 1))
        self.assertIn("lead review required", " ".join(record["uncertainty"]))
        record = self.build(outcome=("cancelled", "cancelled", "operator stopped run", None))
        self.assertIn("operator cancelled", " ".join(record["uncertainty"]))

    def test_append_latest_roundtrip_keeps_order_and_skips_damage(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "nested" / "work-trail.jsonl"
            records = [self.build(task=sample_task(id=f"run-{i}"), trail=dict(SAMPLE_TRAIL))
                       for i in range(3)]
            for record in records:
                work_trail.append(path, record)
            path.open("a").write("not json\n[\"list\"]\n")
            latest = work_trail.latest(path, 2)
            self.assertEqual([record["taskId"] for record in latest], ["run-1", "run-2"])
            self.assertEqual(work_trail.latest(path, 10)[0]["taskId"], "run-0")
            self.assertEqual(work_trail.latest(Path(temp) / "missing.jsonl"), [])

    def test_morning_text_is_a_short_decision_log_sample(self):
        records = [self.build(task=sample_task(id=f"run-{i}"),
                              trail={"commands": [],
                                     "decisions": [f"decision {i}", "extra ignored", "also ignored"],
                                     "alternatives": []})
                   for i in range(3)]
        text = work_trail.morning_text(records[-2:], source="/tmp/trail.jsonl")
        self.assertIn("run-1", text)
        self.assertIn("run-2", text)
        self.assertNotIn("run-0", text)
        self.assertIn("decision 1", text)
        self.assertIn("decision 2", text)
        self.assertNotIn("also ignored", text)
        self.assertIn("/tmp/trail.jsonl", work_trail.morning_text([], source="/tmp/trail.jsonl"))
        self.assertIn("No work-trail runs", work_trail.morning_text([]))

    def test_morning_cli_prints_sample_from_env_path(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "trail.jsonl"
            work_trail.append(path, self.build())
            previous = os.environ.get("PI_WORK_TRAIL_PATH")
            os.environ["PI_WORK_TRAIL_PATH"] = str(path)

            def restore():
                if previous is None:
                    os.environ.pop("PI_WORK_TRAIL_PATH", None)
                else:
                    os.environ["PI_WORK_TRAIL_PATH"] = previous

            self.addCleanup(restore)
            with redirect_stdout(io.StringIO()) as out:
                rc = work_trail.main(["morning", "1"])
            self.assertEqual(rc, 0)
            self.assertIn("audit-me", out.getvalue())
            self.assertIn("done", out.getvalue())
            with redirect_stderr(io.StringIO()) as err:
                self.assertEqual(work_trail.main(["morning", "0"]), 2)
            self.assertIn("usage", err.getvalue())


if __name__ == "__main__":
    unittest.main()