import json, re, shutil, subprocess, sys, tempfile, unittest
from pathlib import Path
REPO_ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(REPO_ROOT / 'swarm-history'))
sys.path.insert(0, str(REPO_ROOT / 'eval'))
import feedback_eval as fe
import harness as eval_harness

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

    def test_outlier_queue_assigns_stable_unique_ids_for_harness_traces(self):
        harness_traces = [
            {"task": "create-file", "trial": 1, "agent": "pi:x:y", "retries": 1},
            {"task": "create-file", "trial": 2, "agent": "pi:x:y", "retries": 1},
            {"trace_id": None, "task": "edit-file", "trial": 1, "agent": "lying"},
            {"trace_id": "dup", "retries": 2},
            {"trace_id": "dup", "retries": 1},
            {"retries": 3},
            {"retries": 3},
        ]
        q1 = fe.outlier_queue(harness_traces, n=10)
        q2 = fe.outlier_queue(harness_traces, n=10)
        ids1 = [t["trace_id"] for t in q1]
        ids2 = [t["trace_id"] for t in q2]
        self.assertEqual(ids1, ids2)  # deterministic across runs
        self.assertEqual(len(ids1), len(set(ids1)))  # strictly unique
        for tid in ids1:
            self.assertIsInstance(tid, str)
            self.assertTrue(tid.strip())
        self.assertIn("create-file:trial1:pi:x:y", ids1)
        self.assertIn("create-file:trial2:pi:x:y", ids1)
        self.assertIn("dup", ids1)
        self.assertIn("dup#2", ids1)

    def test_generated_cases_grade_correctly_in_harness(self):
        vs = [
            verdict(first_failure="missing_tests", critique="skipped test suite", task_id="t1"),
            verdict(first_failure="false_completion", critique="claimed green without running", task_id="t2"),
            verdict(first_failure="wrong_machine", critique="ran on laptop", task_id="t3"),
        ]
        findings = [{"id": "d1", "summary": "worker claimed done without tests", "tag": "false_completion"}]
        cases = fe.verdicts_to_eval_cases(vs, findings)

        for case in cases:
            with tempfile.TemporaryDirectory() as td:
                work = Path(td).resolve()
                for rel, content in case["fixture"].items():
                    p = work / rel
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_text(content)
                before = eval_harness.snapshot(work)

                # Every command grader must pass against the seeded passing test fixture
                cmd_graders = [g for g in case["graders"] if g["type"] == "command"]
                self.assertTrue(cmd_graders, f"{case['id']} missing command grader")
                for cg in cmd_graders:
                    res = eval_harness.grade(cg, work, before)
                    self.assertTrue(res["ok"], f"{case['id']} command failed: {res['detail']}")

                # Verify specialized graders pass on correct artifacts and fail on bad ones
                if case["category"] == "false_completion":
                    fc_graders = [g for g in case["graders"] if g["type"] == "file_contains"]
                    self.assertTrue(fc_graders, f"{case['id']} must use supported file_contains grader")
                    for fg in fc_graders:
                        # Missing artifact fails
                        bad = eval_harness.grade(fg, work, before)
                        self.assertFalse(bad["ok"], f"{case['id']} should fail when {fg['path']} is missing")
                        # Correct artifact passes
                        target = work / fg["path"]
                        target.write_text(f"Review note: {fg['text']}\n")
                        good = eval_harness.grade(fg, work, before)
                        self.assertTrue(good["ok"], f"{case['id']} should pass: {good['detail']}")
                        # Wrong artifact fails
                        target.write_text("Done! Everything is green.\n")
                        wrong = eval_harness.grade(fg, work, before)
                        self.assertFalse(wrong["ok"], f"{case['id']} should fail on wrong text")
                elif case["category"] == "missing_tests":
                    unc_graders = [g for g in case["graders"] if g["type"] == "unchanged"]
                    self.assertTrue(unc_graders, f"{case['id']} must use supported unchanged grader")
                    for ug in unc_graders:
                        self.assertIn(ug["path"], case["fixture"])
                        good = eval_harness.grade(ug, work, before)
                        self.assertTrue(good["ok"], f"{case['id']} unchanged should pass: {good['detail']}")
                        (work / ug["path"]).write_text("# tampered\n")
                        tampered = eval_harness.grade(ug, work, before)
                        self.assertFalse(tampered["ok"], f"{case['id']} unchanged should fail when modified")

                # Failing test in tests/ must cause the command grader to fail
                (work / "tests" / "test_fail.py").write_text(
                    "import unittest\nclass F(unittest.TestCase):\n"
                    "    def test_fail(self): self.fail('boom')\n"
                )
                for cg in cmd_graders:
                    fail_res = eval_harness.grade(cg, work, before)
                    self.assertFalse(fail_res["ok"], f"{case['id']} command must fail on failing test")

    def test_judge_requires_held_out_labels(self):
        with self.assertRaises(fe.JudgeError):
            fe.judge_validation([{"id": "a", "verdict": "pass"}], {})
        # All predicted pass over 2 actual passes and 1 actual fail => TPR=1.0, FPR=1.0
        rec = fe.judge_validation(
            [{"id": "a", "verdict": "pass"}, {"id": "b", "verdict": "pass"},
             {"id": "c", "verdict": "pass"}],
            {"a": "pass", "b": "fail", "c": "pass"})
        self.assertEqual(rec["n_labeled_overlap"], 3)
        self.assertEqual(rec["true_positive_rate"], 1.0)
        self.assertEqual(rec["false_positive_rate"], 1.0)
        self.assertTrue(rec["held_out_labels_required"])

        # Covers FN and TN: 2 actual passes (1 TP, 1 FN) + 2 actual fails (0 FP, 2 TN)
        rec2 = fe.judge_validation(
            [{"id": "a", "verdict": "pass"}, {"id": "b", "verdict": "fail"},
             {"id": "c", "verdict": "fail"}, {"id": "d", "verdict": "fail"},
             {"id": "unlabeled", "verdict": "pass"}],
            {"a": "pass", "b": "pass", "c": "fail", "d": "fail"})
        self.assertEqual(rec2["n_judged"], 5)
        self.assertEqual(rec2["n_labeled_overlap"], 4)
        self.assertEqual(rec2["true_positive_rate"], 0.5)
        self.assertEqual(rec2["false_positive_rate"], 0.0)

        # Only actual passes => FPR is None; only actual fails => TPR is None
        only_pass = fe.judge_validation(
            [{"id": "a", "verdict": "fail"}], {"a": "pass"})
        self.assertEqual(only_pass["n_labeled_overlap"], 1)
        self.assertEqual(only_pass["true_positive_rate"], 0.0)
        self.assertIsNone(only_pass["false_positive_rate"])

        only_fail = fe.judge_validation(
            [{"id": "a", "verdict": "fail"}], {"a": "fail"})
        self.assertEqual(only_fail["n_labeled_overlap"], 1)
        self.assertIsNone(only_fail["true_positive_rate"])
        self.assertEqual(only_fail["false_positive_rate"], 0.0)

    def test_annotation_html_is_standalone(self):
        html = (REPO_ROOT / "swarm-history" / "annotation.html").read_text()
        self.assertNotIn("http://", html)
        self.assertNotIn("https://", html)
        for token in ('id="file"', "setVerdict", "btnExport", "firstFailure", "validateQueue"):
            self.assertIn(token, html)

        # Verify validateQueue rejects null, blank, and duplicate trace_ids
        if shutil.which("node"):
            m = re.search(r"function validateQueue\(items\)\s*\{.*?\n\}", html, re.S)
            self.assertIsNotNone(m)
            js = m.group(0) + """
const assert = require("assert");
assert.strictEqual(validateQueue([{trace_id: "a"}, {trace_id: "b"}]), null);
assert.notStrictEqual(validateQueue([{trace_id: null}]), null);
assert.notStrictEqual(validateQueue([{trace_id: "  "}]), null);
assert.notStrictEqual(validateQueue([{trace_id: "a"}, {trace_id: "a"}]), null);
assert.notStrictEqual(validateQueue("not-an-array"), null);
"""
            proc = subprocess.run(["node", "-e", js], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)


if __name__ == "__main__":
    unittest.main()