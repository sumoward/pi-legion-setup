import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import unittest

from supervisor import work_trail

if __package__:
    from .test_supervisor import COMPLETE_PLAN, ROOT, SupervisorFixture
else:
    from test_supervisor import COMPLETE_PLAN, ROOT, SupervisorFixture


class WorkTrailTest(SupervisorFixture, unittest.TestCase):
    def records(self):
        path = self.root / "logs/work-trail.jsonl"
        return [json.loads(row) for row in path.read_text().splitlines()]

    def test_successful_run_is_recorded_and_shown_in_the_morning_log(self):
        self.assertIn("No work-trail runs", self.command("morning").stdout)
        self.submit("audited", prompt="Audit the trail", verifyArgv=["python3", "-m", "unittest"])
        self.command("once")
        record, = self.records()
        self.assertEqual(record["taskId"], "audited")
        self.assertEqual(record["inputs"]["prompt"], "Audit the trail")
        self.assertEqual(record["inputs"]["plan"], COMPLETE_PLAN)
        self.assertEqual(record["outcome"]["status"], "needs_review")
        self.assertEqual(record["verification"], "passed")
        self.assertEqual([(step["run"].split()[0], step["exit"]) for step in record["commands"]],
                         [("pi_local.py", 0), ("pi-worktree.sh", 0), ("pi_local.py", 0)])
        self.assertIn('--headless --verify-argv ["python3", "-m", "unittest"]', record["commands"][-1]["run"])
        self.assertEqual([row["chose"] for row in record["decisions"]],
                         ["local profile basalt", "the headless runner"])
        self.assertIn("PI_HERDR_ENABLED", record["decisions"][1]["why"])
        self.assertEqual(record["evidence"]["branch"], "pi/audited")
        self.assertTrue(Path(record["evidence"]["logFile"]).exists())
        self.assertEqual((record["cost"]["mode"], record["cost"]["costUsd"]), ("free", 0.0))
        self.assertGreaterEqual(record["cost"]["seconds"], 0)
        self.assertEqual(record["uncertainty"], ["no tester or judge has seen this work"])
        sample = self.command("morning").stdout
        for text in ("audited: needs_review (not_reviewed)", "\n    asked: Audit the trail", "\n    tests: passed",
                     "chose the headless runner, not visible Herdr panes", "open: no tester or judge has seen this work"):
            self.assertIn(text, sample)

    def test_unverified_and_failed_runs_do_not_claim_tests(self):
        for key in ("plain", "test-failed", "uncertain"):
            extra = {} if key == "plain" else {"verifyArgv": ["true"]}
            self.submit(key, **extra)
        self.command("once")
        rows = {row["taskId"]: row for row in self.records()}
        self.assertEqual(rows["plain"]["verification"], "not requested")
        self.assertIn("untested", " ".join(rows["plain"]["uncertainty"]))
        self.assertEqual(rows["test-failed"]["verification"], "failed")
        self.assertEqual(rows["uncertain"]["verification"], "not run")
        self.assertEqual(rows["uncertain"]["commands"][-1]["exit"], 1)
        self.assertEqual(rows["uncertain"]["decisions"][-1]["why"], "side effects are unknown")

    def test_repeated_held_runs_take_one_morning_entry(self):
        self.submit("waiting", localProfile="ollama")
        self.submit("other")
        self.command("once")
        self.command("once")
        sample = self.command("morning", "2").stdout
        self.assertEqual(sample.count("waiting: held"), 1)
        self.assertIn("[2 runs]", sample)
        self.assertIn("other: needs_review", sample)
        self.assertIn("tests: not reached", sample)
        self.assertNotIn("other: needs_review", self.command("morning", "1").stdout)

    def test_stale_claim_recovery_is_recorded_with_the_interrupted_command(self):
        self.command("status")
        claim = {"lease": "a" * 32, "at": "2026-01-01T00:00:00+00:00", "evidence": {
            "logFile": "/log", "commands": [{"run": "pi_local.py basalt --headless", "exit": None}]}}
        (self.queue / "claimed/orphan.json").write_text(json.dumps({"id": "orphan", "_claim": claim}))
        self.command("once")
        record, = self.records()
        self.assertEqual(record["outcome"]["reason"], "ambiguous_side_effect")
        self.assertEqual(record["commands"], claim["evidence"]["commands"])
        self.assertIn("inspect the log", record["uncertainty"][0])

    def test_unwritable_trail_does_not_disturb_the_queue(self):
        self.env["PI_WORK_TRAIL_PATH"] = str(self.root)
        self.submit("survives")
        result = self.command("once")
        self.assertIn("work trail not written", result.stderr)
        self.assertEqual(self.receipt("needs_review", "survives")["result"]["status"], "needs_review")

    def test_damaged_lines_and_terminal_escapes(self):
        path = self.root / "trail.jsonl"
        good = {"taskId": "t", "outcome": {"status": "done", "detail": "\x1b]0;owned\x07ok"}}
        path.write_text('not json\n[]\n{"taskId": "x"}\n' + json.dumps(good) + "\n" + '{"trunc')
        entries = work_trail.latest(path, 5)
        self.assertEqual(entries, [(good, 1)])
        text = work_trail.morning_text(entries, path)
        self.assertNotIn("\x1b", text)
        self.assertNotIn("\x07", text)
        with self.assertRaises(ValueError):
            work_trail.latest(path, 0)

    def test_record_after_a_partial_write_is_kept(self):
        path = self.root / "logs/work-trail.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{"trunc')
        for key in ("first", "second"):
            self.submit(key)
            self.command("once")
        self.assertEqual([record["taskId"] for record, _ in work_trail.latest(path, 5)], ["first", "second"])
        lines = path.read_text().split("\n")
        self.assertEqual((lines[0], lines[-1], len(lines)), ('{"trunc', "", 4))

    def test_installer_file_list_is_enough_to_start_the_supervisor(self):
        launcher = (ROOT / "scripts/04-tmux-launcher.ps1").read_text(encoding="utf-8-sig")
        block = re.search(r"\$localFiles = @\((.*?)\)", launcher, re.S).group(1)
        runtime = self.root / "runtime"
        for name in re.findall(r'"([^"]+)"', block):
            (runtime / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(ROOT / name, runtime / name)
        subprocess.run([sys.executable, "-I", runtime / "supervisor/pi_supervisor.py", "morning"],
                       env=self.env, cwd=runtime, check=True, capture_output=True)


if __name__ == "__main__":
    unittest.main()
