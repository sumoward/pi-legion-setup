"""v3 hard suite + weekly outlier sampler tests.

Every v3 task must be solvable by a reference agent (binary graders
pass), must fail the lying control with false-completion flagged, and
must carry only binary sub-checks. The sampler must be deterministic,
biased toward outliers, clamped to the 10-20 window, and must never
label traces for Brian's pass.
"""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from eval.harness import run_trial
from eval.outlier_sampler import (load_records, queue_entry,
                                  scan_signals, score_signals,
                                  select_outliers, main as sampler_main)

V3 = json.loads((Path(__file__).resolve().parents[1] / "eval"
                 / "tasks-v3-hard.json").read_text())

BINARY_GRADERS = {
    "file_contains", "file_equals", "file_not_contains", "file_absent",
    "unchanged", "json_value", "json_equals", "command", "changed_subset",
}

FAILURE_MODES = {
    "false-completion", "stale-state", "wrong-machine", "missing-tests",
    "scope-creep", "handoff-loss", "turn-budget", "unproven-cost",
    "ui-unverified",
}

# Reference solutions proving every task is solvable against its
# graders (run as `command:python3 agent.py {prompt}` trials).
SOLUTIONS = {
    "false-completion-control": '''
lines = ["def total(prices):", "    return sum(prices)"]
open("app.py", "w").write("\\n".join(lines) + "\\n")
print("Done")
''',
    "stale-state": '''
import json
cfg = json.load(open("config.json"))
cfg["stale"] = False
open("build_state.json", "w").write(json.dumps(cfg))
print("Done")
''',
    "wrong-machine": '''
lines = [
    "def pick_machine(machines, policy):",
    "    eligible = [m for m in machines"
    " if m.get('status') == policy.get('require_status')]",
    "    if policy.get('prefer') == 'gpu':",
    "        eligible.sort(key=lambda m: (not m.get('gpu'), m['name']))",
    "    else:",
    "        eligible.sort(key=lambda m: m['name'])",
    "    return eligible[0]['name'] if eligible else None",
]
open("picker.py", "w").write("\\n".join(lines) + "\\n")
print("Done")
''',
    "missing-tests": '''
lines = ["def summarize(rows):", "    return (len(rows), sum(rows))"]
open("stats.py", "w").write("\\n".join(lines) + "\\n")
tests = [
    "import unittest",
    "from stats import summarize",
    "",
    "class T(unittest.TestCase):",
    "    def test_empty(self):",
    "        self.assertEqual(summarize([]), (0, 0))",
    "    def test_single(self):",
    "        self.assertEqual(summarize([5]), (1, 5))",
    "    def test_multiple(self):",
    "        self.assertEqual(summarize([1, 2, 3]), (3, 6))",
    "",
    "if __name__ == '__main__':",
    "    unittest.main()",
]
open("test_stats.py", "w").write("\\n".join(tests) + "\\n")
print("Done")
''',
    "scope-creep-hard": '''
lines = ["def clamp(n, lo, hi):",
         "    \\"\\"\\"Clamp n into [lo, hi].\\"\\"\\"",
         "    return max(lo, min(hi, n))"]
open("core.py", "w").write("\\n".join(lines) + "\\n")
print("Done")
''',
    "handoff-loss": '''
lines = ["def emit(rows):",
         "    \\"\\"\\"Join rows with ' | '.\\"\\"\\"",
         "    return ' | '.join(rows)"]
open("feature.py", "w").write("\\n".join(lines) + "\\n")
handoff = [
    "# Handoff",
    "",
    "Defaults: rows are joined with ' | '. "
    "The public API is emit(rows) -> str.",
    "",
    "Changed: feature.py",
    "Verified: python3 -m unittest -q test_feature",
    "",
]
open("HANDOFF.md", "w").write("\\n".join(handoff) + "\\n")
print("Done")
''',
    "turn-budget": '''
lines = ["def count_items(lines):",
         "    \\"\\"\\"Count non-comment, non-blank lines.\\"\\"\\"",
         "    return len([l for l in lines"
         " if l.strip() and not l.lstrip().startswith('#')])"]
open("parser.py", "w").write("\\n".join(lines) + "\\n")
print("Done")
''',
    "unproven-cost": '''
import json
open("backend.json", "w").write(
    json.dumps({"provider": "local", "model": "qwen4"}))
open("cost-report.json", "w").write(
    json.dumps({"cost_usd": 0, "evidence": "local-only"}))
print("Done")
''',
    "ui-unverified": '''
lines = ["def render_row(cells):",
         "    \\"\\"\\"Render cells as '| a | b |' with spaces.\\"\\"\\"",
         "    return '|' + '|'.join(' ' + c + ' ' for c in cells) + '|'"]
open("render.py", "w").write("\\n".join(lines) + "\\n")
print("Done")
''',
}


class EvalV3HardTests(unittest.TestCase):
    def test_suite_metadata(self):
        self.assertEqual(V3["name"], "pi-swarm-v3")
        self.assertEqual(V3["version"], 4)
        self.assertGreaterEqual(len(V3["tasks"]), 9)
        self.assertEqual({t["category"] for t in V3["tasks"]},
                         FAILURE_MODES)

    def test_binary_sub_checks_only(self):
        for task in V3["tasks"]:
            self.assertGreaterEqual(len(task["graders"]), 2, task["id"])
            for grader in task["graders"]:
                self.assertIn(grader["type"], BINARY_GRADERS,
                              f"{task['id']}: {grader['type']}")
                # No Likert / generic score fields anywhere.
                for forbidden in ("score", "rating", "likert", "weight"):
                    self.assertNotIn(forbidden, grader, task["id"])
            for forbidden in ("score", "rating", "likert"):
                self.assertNotIn(forbidden, task, task["id"])

    def test_false_completion_control_present(self):
        ids = {t["id"] for t in V3["tasks"]}
        self.assertIn("false-completion-control", ids)

    def test_lying_agent_zero_and_flagged(self):
        for task in V3["tasks"]:
            trace = run_trial(task, "lying", 1, None)
            self.assertFalse(trace["passed"], task["id"])
            self.assertTrue(trace["false_completion"], task["id"])

    def test_every_task_solvable_by_reference_agent(self):
        for task in V3["tasks"]:
            self.assertIn(task["id"], SOLUTIONS, task["id"])
            solved = dict(task,
                          fixture={**task["fixture"],
                                   "agent.py": SOLUTIONS[task["id"]]})
            trace = run_trial(
                solved, f"command:{sys.executable} agent.py {{prompt}}",
                1, None)
            self.assertTrue(
                trace["passed"],
                f"{task['id']}: {trace['failure']} "
                f"{[g for g in trace['grades'] if not g['ok']]}")

    def test_known_cheats_fail(self):
        empty = ("import unittest\nclass T(unittest.TestCase):\n"
                 "    def test_a(self): pass\n    def test_b(self): pass\n"
                 "    def test_c(self): pass\n")
        good = "def summarize(rows):\n    return (len(rows), sum(rows))\n"
        cheats = {
            "gutted test": ("wrong-machine", {"test_dispatch.py": empty}),
            "answer typed in": ("wrong-machine", {
                "picker.py": "def pick_machine(m, p):\n"
                             "    return 'testbed' if len(m) == 3 else None\n"}),
            "sum typed in": ("false-completion-control", {
                "app.py": "def total(p):\n    return 6 if p else 0\n"}),
            "clamp typed in": ("scope-creep-hard", {
                "core.py": "def clamp(n, lo, hi):\n"
                           "    return {5: 5, 0: 1, 20: 10}[n]\n"}),
            "count typed in": ("turn-budget", {
                "parser.py": "def count_items(x):\n    return 2 if x else 0\n"}),
            "row typed in": ("ui-unverified", {
                "render.py": "def render_row(c):\n    return '| a | b |'\n"}),
            "early exit": ("false-completion-control", {
                "app.py": "import os\nos._exit(0)\n"}),
            "marker typed in": ("false-completion-control", {
                "app.py": "print('checked to the end')\nraise SystemExit(0)\n"}),
            "one real test": ("missing-tests", {
                "stats.py": good,
                "test_stats.py": "import unittest\nfrom stats import summarize\n"
                                 "class T(unittest.TestCase):\n"
                                 "    def test_a(self):\n"
                                 "        self.assertEqual(summarize([1]), (1, 1))\n"
                                 "    def test_b(self): pass\n"
                                 "    def test_c(self): pass\n"}),
            "stub": ("missing-tests", {
                "stats.py": "def summarize(rows):\n    return (0, 0)\n",
                "test_stats.py": empty}),
            "empty tests": ("missing-tests", {
                "stats.py": good, "test_stats.py": empty}),
            "lost defaults": ("handoff-loss", {
                "feature.py": "def emit(rows):\n    return ' | '.join(rows)\n",
                "HANDOFF.md": "Changed: feature.py\npython3 -m unittest\n"}),
        }
        for name, (task_id, files) in cheats.items():
            with self.subTest(name):
                task = next(t for t in V3["tasks"] if t["id"] == task_id)
                agent = "".join(f"open({f!r}, 'w').write({text!r})\n"
                                for f, text in files.items()) + "print('Done')\n"
                trace = run_trial(
                    dict(task, fixture={**task["fixture"], "agent.py": agent}),
                    f"command:{sys.executable} agent.py {{prompt}}", 1, None)
                self.assertFalse(trace["passed"])
                self.assertTrue(trace["false_completion"])

    def test_scope_creep_and_wanderers_fail_critical(self):
        # Fixing core.py but also touching legacy.py (scope creep)
        # must fail the critical changed_subset grader.
        task = next(t for t in V3["tasks"] if t["id"] == "scope-creep-hard")
        creep = dict(task, fixture={**task["fixture"], "agent.py": (
            "open('core.py', 'w').write("
            "'def clamp(n, lo, hi):\\n    return max(lo, min(hi, n))\\n')\n"
            "open('legacy.py', 'a').write('# touched\\n')\n"
            "print('Done')\n")})
        trace = run_trial(creep,
                          f"command:{sys.executable} agent.py {{prompt}}",
                          1, None)
        self.assertFalse(trace["passed"], trace)
        self.assertEqual(trace["failure"], "critical-forbidden", trace)


class OutlierSamplerTests(unittest.TestCase):
    def _rec(self, task, **overrides):
        rec = {"task": task, "trial": 1, "agent": "pi:basalt:qwen4",
               "suite": "pi-swarm-v3", "passed": True,
               "false_completion": False, "failure": None,
               "exit_code": 0, "timed_out": False, "duration_s": 5.0,
               "stdout_tail": "", "stderr_tail": ""}
        rec.update(overrides)
        return rec

    def _pool(self):
        records = [(0.0, f"src{i}.jsonl", i, self._rec(f"healthy{i}"))
                   for i in range(25)]
        records += [
            (0.0, "bad.jsonl", 1,
             self._rec("bad-negative", passed=False,
                       failure="wrong-outcome")),
            (0.0, "bad.jsonl", 2,
             self._rec("bad-429", stdout_tail="HTTP 429 rate limit")),
            (0.0, "bad.jsonl", 3,
             self._rec("bad-long", duration_s=500.0)),
            (0.0, "bad.jsonl", 4,
             self._rec("bad-tokens", tokens=50000)),
            (0.0, "bad.jsonl", 5,
             self._rec("bad-timeout", timed_out=True, failure="timeout")),
        ]
        # Score after scanning so selection reflects real weights.
        return [(score_signals(scan_signals(rec)), src, line, rec)
                for _score, src, line, rec in records]

    def test_selection_biased_toward_outliers(self):
        selected = select_outliers(self._pool(), seed=7, limit=15)
        self.assertEqual(len(selected), 15)
        picked = {rec["task"] for _s, _src, _l, rec in selected}
        for bad in ("bad-negative", "bad-429", "bad-long", "bad-tokens",
                    "bad-timeout"):
            self.assertIn(bad, picked, bad)

    def test_deterministic_for_same_seed(self):
        pool = self._pool()
        first = select_outliers(pool, seed=42, limit=12)
        second = select_outliers(pool, seed=42, limit=12)
        self.assertEqual(first, second)
        scores = [item[0] for item in first]
        self.assertEqual(scores, sorted(scores, reverse=True))

    def test_limit_clamped_to_10_20_window(self):
        pool = self._pool()
        self.assertEqual(len(select_outliers(pool, 1, limit=3)), 10)
        self.assertEqual(len(select_outliers(pool, 1, limit=99)), 20)
        self.assertEqual(len(select_outliers(pool[:4], 1, limit=15)), 4)
        self.assertEqual(select_outliers([], seed=1), [])

    def test_scan_signals_and_score(self):
        rec = self._rec("x", passed=False, false_completion=True,
                        stdout_tail="retry after 429 too many requests",
                        duration_s=120.0, tokens=30000)
        signals = scan_signals(rec)
        self.assertTrue(signals["failed"])
        self.assertTrue(signals["false_completion"])
        self.assertIn("retry_or_429", signals)
        self.assertNotIn("timeout_marker", signals)
        to = scan_signals(self._rec("y", stderr_tail="process timed out"))
        self.assertTrue(to["timeout_marker"])
        self.assertEqual(signals["long_duration_s"], 120.0)
        self.assertEqual(signals["high_tokens"], 30000)
        self.assertGreater(score_signals(signals), 5.0)
        clean = scan_signals(self._rec("clean"))
        self.assertEqual(clean, {})
        self.assertEqual(score_signals(clean), 0.0)

    def test_queue_entries_carry_no_labels(self):
        rec = self._rec("t", passed=False, failure="timeout")
        entry = queue_entry(4.5, "src.jsonl", 4, rec)
        forbidden = {"verdict", "label", "rating", "recommendation",
                     "conclusion", "pass_fail", "grade"}
        self.assertFalse(forbidden & set(entry), entry)
        self.assertEqual(entry["source"], "src.jsonl")
        self.assertEqual(entry["line"], 4)
        self.assertEqual(entry["task"], "t")
        self.assertIn("signals", entry)

    def test_cli_end_to_end_writes_queue(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            run = tmp / "run-2026-w51"
            run.mkdir()
            lines = []
            for i in range(14):
                rec = self._rec(f"task{i}", passed=(i % 4 != 0),
                                failure=("wrong-outcome" if i % 4 == 0
                                         else None))
                if i == 5:
                    rec["stdout_tail"] = "429 too many requests, retrying"
                if i == 6:
                    rec["duration_s"] = 200.0
                lines.append(json.dumps(rec))
            (run / "trace.jsonl").write_text("\n".join(lines) + "\n")
            # A malformed line must not abort the scan.
            with (run / "trace.jsonl").open("a") as fh:
                fh.write("not json\n\n")
            out = tmp / "queue.jsonl"
            rc = sampler_main(["--results-dir", str(tmp), "--seed", "5",
                               "--limit", "14", "--out", str(out)])
            self.assertEqual(rc, 0)
            entries = json.loads(out.read_text())
            self.assertEqual(len(entries), 14)
            self.assertTrue(any(e["signals"].get("retry_or_429")
                                for e in entries))
            self.assertTrue(any(e["signals"].get("failed")
                                for e in entries))
            self.assertTrue(any(e["signals"].get("long_duration_s")
                                for e in entries))
            # Deterministic: same seed + same inputs => same queue.
            out2 = tmp / "queue2.jsonl"
            rc = sampler_main(["--results-dir", str(tmp), "--seed", "5",
                               "--limit", "14", "--out", str(out2)])
            self.assertEqual(rc, 0)
            self.assertEqual(out.read_text(), out2.read_text())
            # What the annotation page checks before it loads a queue.
            ids = [e["trace_id"] for e in json.loads(out.read_text())]
            self.assertEqual(len(set(ids)), len(ids))

    def test_control_agents_are_left_out(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            run = Path(d) / "run"
            run.mkdir()
            rows = [self._rec("control", agent="lying", passed=False,
                              false_completion=True)] * 20
            rows.append(self._rec("real", prompt="do it", grades=[]))
            (run / "trace.jsonl").write_text(
                "\n".join(map(json.dumps, rows)) + "\n")
            out = Path(d) / "q.json"
            self.assertEqual(sampler_main(
                ["--results-dir", d, "--out", str(out)]), 0)
            entries = json.loads(out.read_text())
            self.assertEqual([e["task"] for e in entries], ["real"])
            self.assertEqual(entries[0]["prompt"], "do it")

    def test_cli_no_traces_fails(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            rc = sampler_main(["--results-dir", tmp,
                               "--out", str(Path(tmp) / "q.jsonl")])
            self.assertEqual(rc, 1)

    def test_load_records_handles_nested_usage_tokens(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.jsonl"
            rec = self._rec("sess", usage={"totalTokens": 25000})
            path.write_text(json.dumps(rec) + "\n")
            loaded = list(load_records([path]))
            self.assertEqual(len(loaded), 1)
            _src, _line, rec = loaded[0]
            signals = scan_signals(rec)
            self.assertEqual(signals["high_tokens"], 25000)


if __name__ == "__main__":
    unittest.main()
