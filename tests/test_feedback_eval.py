import json, sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parents[1] / 'swarm-history'))
import feedback_eval as fe

NOW_TS = "2026-12-22T10:00:00Z"


def verdict(**kw):
    base = dict(verdict="fail", critique="tests never ran", first_failure="missing_tests",
                reviewer="brian", timestamp=NOW_TS)
    base.update(kw)
    return fe.make_verdict(**base)


class T(unittest.TestCase):
    def test_binary_only_rejects_scores(self):
        with self.assertRaises(fe.VerdictError):
            fe.make_verdict(verdict="pass", critique="ok", score=8)
        with self.assertRaises(fe.VerdictError):
            fe.make_verdict(verdict="pass", critique="ok", quality_score=0.9)
        with self.assertRaises(fe.VerdictError):
            fe.make_verdict(verdict=4, critique="likert four")  # Likert number, not binary
        with self.assertRaises(fe.VerdictError):
            fe.make_verdict(verdict="maybe", critique="no")
        with self.assertRaises(fe.VerdictError):
            fe.make_verdict(verdict="fail", critique="fail without tag")
        v = fe.make_verdict(verdict="pass", critique="ok", ledger_cost=0, ledger_proven=False)
        self.assertIsNone(v["cost_usd"])  # $0 only when ledger-proven
        v2 = fe.make_verdict(verdict="pass", critique="ok", ledger_cost=0, ledger_proven=True)
        self.assertEqual(v2["cost_usd"], 0.0)

    def test_taxonomy_counts(self):
        vs = [verdict(first_failure="false_completion"),
              verdict(first_failure="false_completion"),
              verdict(first_failure="missing_tests"),
              fe.make_verdict(verdict="pass", critique="ok", timestamp=NOW_TS)]
        counts = fe.taxonomy_counts(vs)
        self.assertEqual(counts["false_completion"], 2)
        self.assertEqual(counts["missing_tests"], 1)
        self.assertEqual(counts["scope_creep"], 0)
        self.assertEqual(set(counts), set(fe.TAXONOMY))

    def test_conversion_and_control_case(self):
        vs = [verdict(first_failure="wrong_machine", critique="ran on laptop not worker1"),
              fe.make_verdict(verdict="pass", critique="fine", timestamp=NOW_TS)]
        findings = [{"id": "d1", "summary": "worker claimed done but no tests executed",
                     "tag": "false_completion"}]
        cases = fe.verdicts_to_eval_cases(vs, findings)
        keys = {"id", "category", "prompt", "fixture", "graders", "severity", "suite", "timeout"}
        for c in cases:
            self.assertEqual(set(c), keys)  # tasks-v2 shape
        controls = [c for c in cases if c["suite"] == "control"]
        self.assertEqual(len(controls), 1)  # lying/false-completion control preserved
        self.assertEqual(controls[0]["category"], "false_completion")
        derived = [c for c in cases if c["id"].startswith("derived-wrong_machine")]
        self.assertTrue(derived)
        self.assertIn("ran on laptop", derived[0]["prompt"])  # real failure, not synthetic
        self.assertTrue(any(c["id"].startswith("devin-d1") for c in cases))

    def test_validator_fails_closed(self):
        good = {"tests_run": ["python3 -m unittest tests/test_x.py -q"], "ledger_proven": True,
                "cost_usd": 0, "files_changed": ["swarm-history/feedback_eval.py"],
                "summary": "all green, receipts attached"}
        ok, viol = fe.validate_handoff(good)
        self.assertTrue(ok, viol)
        bad = {"tests_run": [], "ledger_proven": False, "cost_usd": 0,
               "files_changed": ["eval/harness.py"],
               "summary": "done api_key=abc123 everything merged"}
        ok, viol = fe.validate_handoff(bad)
        self.assertFalse(ok)
        for tag in ("missing_tests", "unproven_cost", "out_of_scope:eval/harness.py",
                    "secret_like_string"):
            self.assertIn(tag, viol)
        # missing text also fails closed
        ok, viol = fe.validate_handoff({"tests_run": ["t"], "ledger_proven": True,
                                        "cost_usd": 0, "files_changed": ["tests/a.py"],
                                        "summary": ""})
        self.assertFalse(ok)
        self.assertIn("missing_handoff_text", viol)

    def test_metrics_unknown_and_stale(self):
        from datetime import datetime, timezone
        now = datetime(2026, 12, 22, 12, 0, 0, tzinfo=timezone.utc)
        empty = fe.compute_metrics([], [], now=now)
        for name in ("pass_rate", "false_completion_rate", "cost_per_merged_pr",
                     "review_minutes_per_pr", "cache_hit_rate"):
            self.assertEqual(empty[name]["status"], "unknown")
            self.assertIsNone(empty[name]["value"])
        self.assertEqual(empty["freshness"]["status"], "unknown")

        fresh = [fe.make_verdict(verdict="pass", critique="ok", merged=True,
                                 reviewer_minutes=5, ledger_cost=0.5, ledger_proven=True,
                                 timestamp=NOW_TS)]
        m = fe.compute_metrics(fresh, [], now=now)
        self.assertEqual(m["pass_rate"]["status"], "ok")
        self.assertEqual(m["pass_rate"]["value"], 1.0)
        self.assertEqual(m["cost_per_merged_pr"]["value"], 0.5)
        self.assertEqual(m["review_minutes_per_pr"]["value"], 5.0)
        self.assertEqual(m["cache_hit_rate"]["status"], "unknown")  # no trace data

        # unproven merged PR cost must NOT be reported green
        unproven = [fe.make_verdict(verdict="pass", critique="ok", merged=True)]
        m2 = fe.compute_metrics(unproven, [], now=now)
        self.assertEqual(m2["cost_per_merged_pr"]["status"], "unknown")
        self.assertIsNone(m2["cost_per_merged_pr"]["value"])

        stale = [fe.make_verdict(verdict="pass", critique="ok",
                                 timestamp="2026-12-20T10:00:00Z")]
        m3 = fe.compute_metrics(stale, [], now=now)
        self.assertEqual(m3["freshness"]["status"], "stale")
        self.assertGreater(m3["freshness"]["age_seconds"], 3600)

    def test_outlier_ranking(self):
        traces = [
            {"trace_id": "t-quiet", "retries": 0, "duration_seconds": 60, "tokens": 100},
            {"trace_id": "t-429", "retries": 0, "duration_seconds": 100, "tokens": 100,
             "rate_limit_events": 3},
            {"trace_id": "t-negative", "verdict": "fail", "retries": 0,
             "duration_seconds": 60, "tokens": 100},
            {"trace_id": "t-long", "retries": 0, "duration_seconds": 6000, "tokens": 100},
        ]
        q = fe.outlier_queue(traces, n=2)
        self.assertEqual([t["trace_id"] for t in q], ["t-negative", "t-429"])
        self.assertGreater(q[0]["score"], q[1]["score"])  # ranked descending
        self.assertEqual(len(fe.outlier_queue(traces, n=10)), 4)

    def test_judge_requires_held_out_labels(self):
        with self.assertRaises(fe.JudgeError):
            fe.judge_validation([{"id": "a", "verdict": "pass"}], {})
        rec = fe.judge_validation(
            [{"id": "a", "verdict": "pass"}, {"id": "b", "verdict": "pass"},
             {"id": "c", "verdict": "pass"}],
            {"a": "pass", "b": "fail", "c": "pass"})
        self.assertEqual(rec["true_positive_rate"], 2 / 3)
        self.assertEqual(rec["false_positive_rate"], 1 / 3)
        self.assertTrue(rec["held_out_labels_required"])

    def test_annotation_html_is_standalone(self):
        html = (Path(__file__).parents[1] / "swarm-history" / "annotation.html").read_text()
        self.assertNotIn("http://", html)
        self.assertNotIn("https://", html)
        for token in ('id="file"', "setVerdict", "btnExport", "firstFailure"):
            self.assertIn(token, html)


if __name__ == "__main__":
    unittest.main()