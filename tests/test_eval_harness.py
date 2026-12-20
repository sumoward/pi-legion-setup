import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from eval.harness import compare, grade, redact, run_trial, snapshot, summarise

SUITE = json.loads(
    (Path(__file__).resolve().parents[1] / "eval" / "tasks.json").read_text())


class EvalHarnessTests(unittest.TestCase):
    def test_suite_is_versioned_with_graders(self):
        self.assertEqual(SUITE["version"], 1)
        self.assertGreaterEqual(len(SUITE["tasks"]), 8)
        for task in SUITE["tasks"]:
            self.assertTrue(task["graders"], task["id"])
            self.assertIn(task["suite"], ("capability", "regression"))

    def test_lying_agent_always_false_completion(self):
        for task in SUITE["tasks"]:
            trace = run_trial(task, "lying", 1, None)
            self.assertFalse(trace["passed"], task["id"])
            self.assertTrue(trace["false_completion"], task["id"])

    def test_redaction(self):
        self.assertNotIn("!abc123", redact("Authorization: Bearer !abc123"))
        self.assertNotIn("sk-live", redact('{"api_key": "sk-live"}'))

    def test_summary_pass_at_and_pow_k(self):
        traces = [run_trial(SUITE["tasks"][0], "lying", i, None)
                  for i in (1, 2)]
        summary = summarise(SUITE, "lying", 2, traces)
        self.assertEqual(summary["totals"]["false_completion_rate"], 1.0)
        self.assertIn("lying", compare(summary, summary))

    def test_changed_subset_grader(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.txt").write_text("1")
            before = snapshot(root)
            (root / "b.txt").write_text("2")
            result = grade({"type": "changed_subset", "allowed": ["a.txt"]},
                           root, before)
            self.assertFalse(result["ok"])


if __name__ == "__main__":
    unittest.main()
