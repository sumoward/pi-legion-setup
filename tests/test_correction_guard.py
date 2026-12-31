"""Correction-to-guard loop: every recorded failure needs a permanent guard."""

import io
from contextlib import redirect_stdout
import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import Mock

from scripts import swarm_cli

ROOT = Path(swarm_cli.__file__).resolve().parents[1]
SUPERVISOR = ROOT / "supervisor" / "pi-supervisor.sh"

if __package__:
    from .test_supervisor import SupervisorFixture
else:
    from test_supervisor import SupervisorFixture


def load_ledger(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


class CorrectionGuardTest(SupervisorFixture, unittest.TestCase):
    """Runs the real supervisor binary against the shared queue fixture."""

    def run_supervisor(self, *args, payload=None):
        return subprocess.run([SUPERVISOR, *args], input=payload, text=True,
                              capture_output=True, env=self.env, timeout=15)

    @property
    def ledger(self):
        return self.root / "logs" / "corrections.jsonl"

    def fail_job(self, key="uncertain"):
        self.submit(key)
        self.run_supervisor("once")
        self.assertTrue((self.queue / "failed" / f"{key}.json").exists(),
                        f"fixture job {key} did not land in failed/")

    def correct(self, key="uncertain", **overrides):
        fields = {"root-cause": "runner exited 1 on an empty prompt",
                  "fix": "reject empty prompts before dispatch",
                  "guard-kind": "test",
                  "guard-id": "sb-review-routing",
                  "guard": "regression test: empty prompt is refused"}
        fields.update(overrides)
        argv = ["correct", key]
        for name, value in fields.items():
            argv += [f"--{name}", value]
        return self.run_supervisor(*argv)

    def test_correct_records_failure_root_cause_fix_and_guard(self):
        self.fail_job("uncertain")
        result = self.correct()
        self.assertEqual(result.returncode, 0, result.stderr)
        entries = load_ledger(self.ledger)
        self.assertEqual(len(entries), 1)
        entry = entries[0]
        self.assertEqual(entry["taskId"], "uncertain")
        self.assertEqual(entry["failure"]["reason"], "ambiguous_side_effect")
        self.assertEqual(entry["rootCause"], "runner exited 1 on an empty prompt")
        self.assertEqual(entry["fix"], "reject empty prompts before dispatch")
        self.assertEqual(entry["guard"],
                         {"kind": "test", "description": "regression test: empty prompt is refused",
                          "id": "sb-review-routing"})
        self.assertIn("recordedAt", entry)
        reports = list((self.root / "reports").glob("*.md"))
        self.assertEqual(len(reports), 1)
        self.assertIn("corrected", reports[0].read_text(encoding="utf-8"))

    def test_correct_normalizes_the_task_id(self):
        result = self.correct("Job One!")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(load_ledger(self.ledger)[0]["taskId"], "job-one")

    def test_correct_appends_after_record_without_trailing_newline(self):
        self.fail_job()
        original = {"taskId": "earlier", "rootCause": "missing input", "fix": "validate input",
                    "guard": {"kind": "check", "description": "reject missing input"}}
        self.ledger.write_text(json.dumps(original), encoding="utf-8")

        result = self.correct()
        self.assertEqual(result.returncode, 0, result.stderr)
        listed = self.run_supervisor("guards")
        self.assertEqual(listed.returncode, 0, listed.stderr)
        self.assertIn("not enforced", listed.stdout)  # the old id-less entry
        entries = load_ledger(self.ledger)
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0], original)
        self.assertEqual(entries[1]["taskId"], "uncertain")

    def test_correct_without_a_failed_entry_records_no_failure_snapshot(self):
        result = self.correct("already-cleaned")
        self.assertEqual(result.returncode, 0, result.stderr)
        entry = load_ledger(self.ledger)[0]
        self.assertIsNone(entry["failure"])

    def test_correct_rejects_incomplete_records(self):
        cases = [
            ("correct", "uncertain", "--root-cause", "", "--fix", "fix", "--guard-kind", "test", "--guard", "g"),
            ("correct", "uncertain", "--root-cause", "cause", "--fix", "   ", "--guard-kind", "check", "--guard", "g"),
            ("correct", "uncertain", "--root-cause", "cause", "--fix", "fix", "--guard-kind", "prompt", "--guard", " "),
            ("correct", "", "--root-cause", "cause", "--fix", "fix", "--guard-kind", "prompt", "--guard", "g"),
            ("correct", "!!!", "--root-cause", "cause", "--fix", "fix", "--guard-kind", "routing", "--guard", "g"),
        ]
        for argv in cases:
            with self.subTest(argv=argv[1]):
                result = self.run_supervisor(*argv)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(self.ledger.exists())

    def test_correct_rejects_an_unknown_guard_kind(self):
        result = self.correct(**{"guard-kind": "vibes"})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("invalid choice", result.stderr)
        self.assertFalse(self.ledger.exists())

    def test_correct_refuses_test_and_check_kinds_without_a_tracked_guard_id(self):
        self.fail_job("uncertain")
        cases = [
            ["--guard-kind", "test"],
            ["--guard-kind", "check"],
            ["--guard-kind", "test", "--guard-id", "no-such-guard"],
            ["--guard-kind", "check", "--guard-id", "no-such-guard"],
        ]
        for extra in cases:
            argv = ["correct", "uncertain", "--root-cause", "cause", "--fix", "fix", "--guard", "g", *extra]
            result = self.run_supervisor(*argv)
            self.assertNotEqual(result.returncode, 0, argv)
            self.assertIn("guard", result.stderr.lower())
            self.assertFalse(self.ledger.exists(), "a refused correction must record nothing")

    def test_prompt_and_routing_kinds_stay_unenforced_without_a_guard_id(self):
        result = self.correct("prompt-kind", **{"guard-kind": "prompt"})
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.correct("routing-kind", **{"guard-kind": "routing"})
        self.assertEqual(result.returncode, 0, result.stderr)
        entries = load_ledger(self.ledger)
        self.assertEqual([entry["guard"]["kind"] for entry in entries], ["prompt", "routing"])
        self.assertNotIn("id", entries[0]["guard"])
        listed = self.run_supervisor("guards")
        self.assertEqual(listed.returncode, 0, listed.stderr)
        self.assertIn("not enforced", listed.stdout)

    def test_guards_run_executes_the_tracked_guards(self):
        result = self.run_supervisor("guards", "--run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("sb-review-routing", result.stdout)
        self.assertIn("passed", result.stdout)

    def test_guards_passes_when_every_failure_has_a_guard(self):
        self.fail_job("uncertain")
        result = self.correct()
        self.assertEqual(result.returncode, 0, result.stderr)
        listed = self.run_supervisor("guards")
        self.assertEqual(listed.returncode, 0, listed.stderr)
        self.assertIn("uncertain", listed.stdout)
        self.assertIn("regression test: empty prompt is refused", listed.stdout)
        self.assertIn("[test]", listed.stdout)

    def test_guards_fails_when_a_recorded_failure_has_no_guard(self):
        self.fail_job("uncertain")
        listed = self.run_supervisor("guards")
        self.assertEqual(listed.returncode, 1)
        self.assertIn("uncertain", listed.stdout + listed.stderr)
        self.assertIn("no guard", (listed.stdout + listed.stderr).lower())

    def test_one_guard_per_task_id_covers_repeat_failed_files(self):
        self.fail_job("uncertain")
        receipt = (self.queue / "failed" / "uncertain.json").read_text(encoding="utf-8")
        (self.queue / "failed" / "uncertain-repeat.json").write_text(receipt, encoding="utf-8")
        self.assertEqual(self.correct().returncode, 0)
        listed = self.run_supervisor("guards")
        self.assertEqual(listed.returncode, 0, listed.stderr)

    def test_guards_passes_on_an_empty_queue(self):
        listed = self.run_supervisor("guards")
        self.assertEqual(listed.returncode, 0, listed.stderr)
        self.assertFalse(self.ledger.exists())

    def test_guards_fails_closed_on_a_malformed_ledger(self):
        self.fail_job("uncertain")
        self.correct()
        self.ledger.write_text("{not json}\n", encoding="utf-8")
        listed = self.run_supervisor("guards")
        self.assertEqual(listed.returncode, 1)
        self.assertIn("corrections ledger", listed.stderr)

    def test_guards_fails_closed_on_an_unreadable_failed_entry(self):
        self.run_supervisor("status")  # creates the standard queue layout
        (self.queue / "failed" / "junk.json").write_text("not json", encoding="utf-8")
        listed = self.run_supervisor("guards")
        self.assertEqual(listed.returncode, 1)
        self.assertIn("junk.json", listed.stdout + listed.stderr)

    def test_corrections_path_env_override(self):
        custom = self.root / "custom-corrections.jsonl"
        self.env["PI_CORRECTIONS_PATH"] = str(custom)
        self.fail_job("uncertain")
        self.assertEqual(self.correct().returncode, 0, "correct failed")
        self.assertTrue(custom.exists())
        self.assertFalse(self.ledger.exists())
        listed = self.run_supervisor("guards")
        self.assertEqual(listed.returncode, 0, listed.stderr)
        self.assertEqual(len(load_ledger(custom)), 1)


class GuardRoutingTest(unittest.TestCase):
    """The swarm CLI must expose the loop without executing anything here."""

    def call(self, args, run):
        with redirect_stdout(io.StringIO()):
            return swarm_cli.main(args, run=run)

    def test_guards_and_correct_route_to_the_supervisor(self):
        run = Mock(return_value=subprocess.CompletedProcess([], 0))
        self.assertEqual(self.call(["job", "guards"], run), 0)
        run.assert_called_once_with(["bash", str(ROOT / "supervisor/pi-supervisor.sh"), "guards"])
        run.reset_mock()
        self.assertEqual(self.call(["job", "correct", "t1", "--root-cause", "r", "--fix", "f",
                                    "--guard-kind", "test", "--guard", "g"], run), 0)
        run.assert_called_once_with(["bash", str(ROOT / "supervisor/pi-supervisor.sh"), "correct", "t1",
                                     "--root-cause", "r", "--fix", "f", "--guard-kind", "test", "--guard", "g"])

    def test_discovery_lists_the_guard_commands(self):
        run = Mock()
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(swarm_cli.main(["job", "--json"], run=run), 0)
        jobs = json.loads(out.getvalue())["groups"]["job"]
        self.assertIn("guards", jobs)
        self.assertIn("correct", jobs)
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
