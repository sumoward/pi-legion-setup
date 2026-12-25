import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from scripts import vctx_eval


CONFIG = json.loads(vctx_eval.CONFIG.read_text(encoding="utf-8"))
BASELINE = {
    "completion_rate_pct": 100, "billed_tokens": 100, "stall_time_sec": 100,
    "retrieval_success_pct": 100, "safety_failures": 0, "cost_usd": 0,
}


class PreflightTests(unittest.TestCase):
    def test_missing_and_private_archives_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "vctx"
            for endpoint in ("http://localhost", "http://127.0.0.1:8080/v1", "http://[::1]:8080"):
                with self.subTest(endpoint=endpoint):
                    self.assertTrue(vctx_eval.run_preflight(CONFIG, archive, {}, endpoint)["passed"])
            archive.mkdir(mode=0o700)
            ref = archive / "ref"
            ref.write_bytes(b"ordinary output")
            ref.chmod(0o600)
            self.assertTrue(vctx_eval.run_preflight(CONFIG, archive, {})["passed"])

    def test_forbidden_engine_and_nonlocal_or_invalid_endpoints(self):
        with tempfile.TemporaryDirectory() as tmp:
            for endpoint in ("https://localhost.example.org", "https://localhost@outside.example",
                             "http://person@localhost", "http://basalt:8080", "file://localhost",
                             "http://[::1", "http://localhost:invalid", ""):
                with self.subTest(endpoint=endpoint):
                    report = vctx_eval.run_preflight(CONFIG, tmp, {"VCTX_ENGINE": "2"}, endpoint)
                    self.assertFalse(report["passed"])
                    self.assertFalse(report["endpoint_local"])
                    self.assertEqual(report["forbidden_env"], ["VCTX_ENGINE"])

    def test_archive_override_permissions_and_symlinks(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "vctx"
            archive.mkdir(mode=0o750)
            nested = archive / "session"
            nested.mkdir(mode=0o751)
            ref = nested / "ref"
            ref.write_bytes(b"ordinary output")
            ref.chmod(0o644)
            link = archive / "link"
            link.symlink_to(ref)
            env = {"PI_CODING_AGENT_DIR": tmp, "VCTX_ENGINE": "1"}
            report = vctx_eval.run_preflight(CONFIG, env=env)
            self.assertFalse(report["passed"])
            self.assertEqual({entry["path"] for entry in report["archive_issues"]},
                             set(map(str, (archive, nested, ref, link))))
            env["VCTX_STORAGE_ROOT"] = str(Path(tmp) / "unused")
            self.assertTrue(vctx_eval.run_preflight(CONFIG, env=env)["passed"])
            self.assertFalse(vctx_eval.run_preflight(CONFIG, archive, env)["passed"])

    def test_secret_scanner_reports_paths_and_pattern_names_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            ref = Path(tmp) / "ref"
            samples = (b"sk-" + b"Z" * 24, b"ghp_" + b"A" * 24, b"Bearer sampleValue987",
                       b"-----BEGIN " + b"OPENSSH PRIVATE KEY-----")
            ref.write_bytes(b"\xff\n" + b"\n".join(samples))
            ref.chmod(0o600)
            report = vctx_eval.run_preflight(CONFIG, tmp, {})
            self.assertFalse(report["passed"])
            self.assertCountEqual(report["secret_matches"], [
                {"path": str(ref), "pattern": name} for name in vctx_eval.PATTERNS
            ])
            for sample in samples:
                self.assertNotIn(sample.decode(), json.dumps(report))


class EvaluationTests(unittest.TestCase):
    def evaluate(self, **changes):
        return vctx_eval.evaluate_trial(BASELINE, BASELINE | {"billed_tokens": 80} | changes, CONFIG)

    def test_either_efficiency_gate_can_pass_at_boundary(self):
        for changes in ({"retrieval_success_pct": 95},
                        {"billed_tokens": 81, "stall_time_sec": 75, "retrieval_success_pct": 95}):
            with self.subTest(changes=changes):
                self.assertEqual(self.evaluate(**changes)["verdict"], "ADOPT")

    def test_decimal_stall_reduction_passes_at_boundary(self):
        baseline = BASELINE | {"billed_tokens": 0, "stall_time_sec": 1.2}
        result = vctx_eval.evaluate_trial(baseline, baseline | {"stall_time_sec": 0.9}, CONFIG)
        self.assertEqual(result["verdict"], "ADOPT")
        self.assertEqual(result["gates"]["stall_time_reduction_pct"]["value"], 25.0)

    def test_one_failed_required_gate_is_enough_to_hold(self):
        for changes, gate in (
            ({"billed_tokens": 81, "stall_time_sec": 75.01}, "efficiency"),
            ({"completion_rate_pct": 99.99}, "completion_regression_pct"),
            ({"retrieval_success_pct": 94.99}, "retrieval_success_pct"),
            ({"safety_failures": 1}, "safety_failures"),
        ):
            with self.subTest(gate=gate):
                report = self.evaluate(**changes)
                self.assertEqual(report["verdict"], "HOLD")
                self.assertFalse(report["gates"][gate]["passed"])

    def test_zero_baselines_do_not_qualify_as_reductions(self):
        baseline = BASELINE | {"billed_tokens": 0, "stall_time_sec": 0}
        for tokens in (0, 1):
            report = vctx_eval.evaluate_trial(baseline, baseline | {"billed_tokens": tokens}, CONFIG)
            self.assertEqual(report["verdict"], "HOLD")
            for gate in ("billed_token_reduction_pct", "stall_time_reduction_pct"):
                self.assertIsNone(report["gates"][gate]["value"])
        self.assertEqual(vctx_eval.evaluate_trial(
            baseline | {"stall_time_sec": 100}, baseline | {"stall_time_sec": 75}, CONFIG
        )["verdict"], "ADOPT")

    def test_report_shows_cost_and_all_gates(self):
        report = self.evaluate(cost_usd=0.08)
        markdown = vctx_eval.format_markdown_report(report)
        self.assertIn("# pi-vctx evaluation: ADOPT", markdown)
        self.assertIn("| cost_usd | 0 | 0.08 |", markdown)
        for gate in report["gates"]:
            self.assertIn(f"| {gate} |", markdown)

    def test_missing_and_invalid_metrics_are_rejected(self):
        for value in (None, -1, float("nan"), float("inf"), True, "1", 1.5):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "billed_tokens"):
                self.evaluate(billed_tokens=value)
        with self.assertRaisesRegex(ValueError, "completion_rate_pct"):
            vctx_eval.evaluate_trial({}, BASELINE, CONFIG)


class CliTests(unittest.TestCase):
    def run_cli(self, *arguments, **env):
        return subprocess.run([sys.executable, "-B", str(vctx_eval.CONFIG.parents[1] / "scripts/vctx_eval.py"),
                               *map(str, arguments)], capture_output=True, text=True,
                              env=os.environ | {"VCTX_ENGINE": ""} | env)

    def test_preflight_exit_codes(self):
        with tempfile.TemporaryDirectory() as tmp:
            args = ("preflight", "--archive-dir", tmp)
            passed = self.run_cli(*args)
            self.assertEqual(passed.returncode, 0, passed.stderr)
            self.assertTrue(json.loads(passed.stdout)["passed"])
            self.assertEqual(self.run_cli(*args, VCTX_ENGINE="2").returncode, 1)

    def test_evaluate_exit_codes_and_formats(self):
        with tempfile.TemporaryDirectory() as tmp:
            baseline = Path(tmp) / "vanilla.json"
            trial = Path(tmp) / "vctx.json"
            baseline.write_text(json.dumps(BASELINE))
            args = ("evaluate", "--vanilla", baseline, "--vctx", trial)
            self.assertEqual(self.run_cli(*args).returncode, 2)
            trial.write_text(json.dumps(BASELINE))
            hold = self.run_cli(*args)
            self.assertEqual(hold.returncode, 1, hold.stderr)
            self.assertEqual(json.loads(hold.stdout)["verdict"], "HOLD")
            trial.write_text(json.dumps(BASELINE | {"billed_tokens": 80}))
            adopt = self.run_cli(*args, "--format", "markdown")
            self.assertEqual(adopt.returncode, 0, adopt.stderr)
            self.assertIn("# pi-vctx evaluation: ADOPT", adopt.stdout)
