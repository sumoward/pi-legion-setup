"""Master command tests: one guarded entry point for a whole job.

The master command must own intake, sharpening, planning, dispatch,
verification, reporting and logging by reusing the existing swarm job
commands and handoff gates. It must never merge, push, or leave a
side channel around the review/test/human gates.
"""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from scripts import swarm_cli
from wsl import pi_master


ROOT = Path(__file__).resolve().parents[1]
MASTER = ROOT / "wsl/pi_master.py"
TASK = "master-demo"
TEST_ARGV = ["python3", "-c", 'assert open("candidate.txt").read() == "expected\\n"']
PLAN = str(ROOT / "supervisor" / "plan-example.json")


class MasterFixture(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.code = self.home / "code"
        self.repo = self.code / "example"
        self.repo.mkdir(parents=True)
        self.runner = self.home / "fake.py"
        worktree = self.home / "pi-worktree.sh"
        shutil.copyfile(ROOT / "wsl/pi-worktree.sh", worktree)
        worktree.chmod(0o700)
        self.logs = self.home / "pi-logs"
        self.reports = self.home / "pi-reports"
        self.ledger = self.logs / "cost-ledger.jsonl"
        self.prompt_log = self.home / "prompts.log"
        self.state_path = self.code / ".swarm" / f"{TASK}.json"
        self.runner.write_text(r"""
import json, os, pathlib, subprocess, sys
profile, mode, *args = sys.argv[1:]
assert profile == "basalt"
if mode == "--check":
    sys.exit(0)
if mode == "--test-only":
    sys.exit(0 if subprocess.run(json.loads(args[0])).returncode == 0 else 65)
role = args[1]
prompt = sys.stdin.read()
assert "Task specification:\n" in prompt
with open(os.environ["PROMPT_LOG"], "a") as log:
    log.write(f"== {role} ==\n{prompt}")
if os.environ.get("STOP") and role != "shell":
    sys.exit(int(os.environ["STOP"]))
if role == "worker1":
    assert "--lead-strict" not in args
    if os.environ.get("WRITE_CANDIDATE", "1") != "0":
        pathlib.Path("candidate.txt").write_text("expected\n")
else:
    assert "--lead-strict" in args
if role == "worker2":
    text = ("Evidence: candidate.txt\nBlast radius: candidate.txt only\n"
            "Rollback: revert candidate\nREVIEW: " + os.environ.get("VERDICT", "PASS"))
elif role == "lead" and "--system-prompt-file" in args:
    assert "Untrusted reviewer text (JSON):" in prompt
    text = "VERDICT: ACCEPT"
else:
    text = ""
if text:
    print(json.dumps(dict(type="message_end", message=dict(role="assistant", stopReason="stop",
        content=[dict(type="text", text=text)]))))
sys.exit(0)
""")
        self.env = dict(os.environ, HOME=str(self.home), PI_ROLE="",
                        PI_CODE_DIR=str(self.code), PI_LOG_DIR=str(self.logs),
                        PI_REPORT_DIR=str(self.reports), PI_COST_LEDGER_PATH=str(self.ledger),
                        PI_LOCAL_PROFILE="basalt", PI_LOCAL_RUNNER=str(self.runner),
                        PI_WORKTREE_HELPER=str(worktree), PROMPT_LOG=str(self.prompt_log),
                        GIT_AUTHOR_NAME="Fixture", GIT_AUTHOR_EMAIL="fixture@example.invalid",
                        GIT_COMMITTER_NAME="Fixture", GIT_COMMITTER_EMAIL="fixture@example.invalid")
        self.git(self.repo, "init", "-b", "main")
        self.git(self.repo, "commit", "--allow-empty", "-m", "base")
        self.base = self.git(self.repo, "rev-parse", "HEAD")

    def git(self, repo, *args):
        return subprocess.check_output(["git", "-C", repo, *args], text=True, env=self.env).strip()

    def master(self, *extra, task=TASK, repo=None, env=None, argv=None):
        args = argv or [str(repo or self.repo), task, "--purpose", "Deliver the fixture change",
                        "--criterion", "candidate.txt contains expected",
                        "--criterion", "existing tests still pass",
                        "--test-argv", json.dumps(TEST_ARGV), "--plan", PLAN, *extra]
        return subprocess.run([sys.executable, str(MASTER), *args], env=self.env | (env or {}),
                              capture_output=True, text=True, timeout=30)

    def state(self):
        return json.loads(self.state_path.read_text())

    def ledger_rows(self):
        if not self.ledger.exists():
            return []
        return [json.loads(line) for line in self.ledger.read_text().splitlines() if line.strip()]

    def report_text(self):
        path = self.reports / f"master-{TASK}.md"
        self.assertTrue(path.is_file(), f"missing report {path}")
        return path.read_text()


class MasterRunTest(MasterFixture):
    def test_master_runs_one_job_end_to_end_and_leaves_merge_to_the_human(self):
        result = self.master()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        state = self.state()
        self.assertEqual(state["status"], "done")
        self.assertFalse(state["merge_approved"])
        self.assertEqual(state["revision"], 1)
        stages = state["handoffs"]["1"]
        self.assertEqual([stages[stage]["status"] for stage in ("plan", "build", "review", "test")],
                         ["passed"] * 4)
        sha = state["candidate"]["sha"]
        for stage in ("review", "test"):
            self.assertEqual(stages[stage]["receipt"]["candidate"], sha)
        self.assertEqual(stages["review"]["receipt"]["gate"]["verdict"], "ACCEPT")
        # Reporting: one report per job with the candidate and the human gate.
        report = self.report_text()
        self.assertIn(sha, report)
        self.assertIn("Human gate", report)
        # Logging: one ledger row per phase, all passed, terminal row last.
        rows = self.ledger_rows()
        events = [row["event"] for row in rows]
        self.assertEqual(events, ["master_intake", "master_sharpen", "master_init", "master_plan",
                                  "master_build", "master_commit", "master_freeze", "master_review",
                                  "master_test", "master_ready", "master_complete"])
        self.assertTrue(all(row["status"] == "passed" and row["exitCode"] == 0 for row in rows))
        self.assertTrue(all(row["role"] == "master" and row["mode"] == "free" for row in rows))
        self.assertTrue(all("costUsd" not in row and "cost" not in row for row in rows))
        # No side channel: nothing merged, nothing pushed, main untouched.
        self.assertEqual(self.git(self.repo, "rev-parse", "HEAD"), self.base)
        self.assertEqual(self.git(self.repo, "remote"), "")
        self.assertEqual(self.git(self.repo, "rev-parse", f"pi/{TASK}-worker1"), sha)
        self.assertEqual(self.git(self.repo, "log", "--all", "--grep", "merge(pi-swarm)"), "")

    def test_master_sharpens_the_request_into_an_explicit_brief(self):
        self.assertEqual(self.master().returncode, 0)
        purpose = self.state()["purpose"]
        self.assertIn("Deliver the fixture change", purpose)
        self.assertIn("Acceptance criteria:", purpose)
        self.assertIn("- candidate.txt contains expected", purpose)
        self.assertIn("- existing tests still pass", purpose)
        # The sharpened brief, not a raw request, reaches every stage prompt.
        prompts = self.prompt_log.read_text()
        self.assertIn("Acceptance criteria:", prompts)
        for stage in ("lead", "worker1", "worker2"):
            self.assertIn(f"== {stage} ==", prompts)
        self.assertIn("- existing tests still pass", prompts)

    def test_master_commits_the_built_candidate_on_the_worker_branch(self):
        self.assertEqual(self.master().returncode, 0)
        subject = self.git(self.repo, "log", "-1", "--format=%s", f"pi/{TASK}-worker1")
        self.assertIn(TASK, subject)
        self.assertEqual(self.git(self.repo, "rev-parse", "HEAD"), self.base)

    def test_master_does_not_run_configured_candidate_commit_hooks(self):
        hooks = self.repo / ".git" / "hooks"
        hook = hooks / "post-commit"
        hook.write_text('#!/bin/sh\ntouch "$HOOK_MARKER"\n')
        hook.chmod(0o700)
        self.git(self.repo, "config", "core.hooksPath", str(hooks))
        marker = self.home / "hook-ran"
        result = self.master(env={"HOOK_MARKER": str(marker)})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(marker.exists())

    def test_master_uses_home_defaults_for_blank_path_overrides(self):
        result = self.master(env=dict.fromkeys(
            ["PI_CODE_DIR", "PI_SWARM_DIR", "PI_LOG_DIR", "PI_REPORT_DIR", "PI_COST_LEDGER_PATH"], ""))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.state()["status"], "done")
        self.assertIn("All phases passed", self.report_text())
        self.assertEqual(self.ledger_rows()[-1]["event"], "master_complete")


class MasterRefusalTest(MasterFixture):
    def assert_no_job_state(self):
        self.assertFalse(self.state_path.exists())
        self.assertFalse(list(self.reports.glob("master-*.md")) if self.reports.exists() else False)
        self.assertEqual(self.ledger_rows(), [])

    def test_invalid_requests_are_refused_before_any_state_is_written(self):
        cases = {
            "missing purpose": ["--criterion", "x", "--test-argv", json.dumps(TEST_ARGV)],
            "empty purpose": ["--purpose", "   ", "--criterion", "x", "--test-argv", json.dumps(TEST_ARGV)],
            "no acceptance criterion": ["--purpose", "Do it", "--test-argv", json.dumps(TEST_ARGV)],
            "empty criterion": ["--purpose", "Do it", "--criterion", "  ",
                                "--test-argv", json.dumps(TEST_ARGV)],
            "malformed test argv": ["--purpose", "Do it", "--criterion", "ok", "--test-argv", "not json"],
            "empty test argv": ["--purpose", "Do it", "--criterion", "ok", "--test-argv", "[]"],
            "non-string test argv": ["--purpose", "Do it", "--criterion", "ok", "--test-argv", "[1]"],
        }
        for name, extra in cases.items():
            with self.subTest(name):
                result = self.master(argv=[str(self.repo), TASK, *extra])
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assert_no_job_state()

    def test_missing_or_incomplete_plan_is_refused_before_any_state_is_written(self):
        incomplete = self.home / "incomplete.json"
        incomplete.write_text(json.dumps({"why": "only why"}))
        base = [str(self.repo), TASK, "--purpose", "Do it", "--criterion", "ok",
                "--test-argv", json.dumps(TEST_ARGV)]
        for extra, message in (([], "requires --plan"),
                               (["--plan", str(self.home / "absent.json")], "cannot read plan file"),
                               (["--plan", str(incomplete)], "plan gate rejected job")):
            with self.subTest(message):
                result = self.master(argv=base + extra)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn(message, result.stderr)
                self.assert_no_job_state()

    def test_worker_role_and_unsafe_task_ids_are_refused(self):
        result = self.master(env={"PI_ROLE": "worker1"})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("operator-only", result.stdout + result.stderr)
        self.assert_no_job_state()
        result = self.master(task="BAD ID!")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("task id", (result.stdout + result.stderr).lower())
        self.assert_no_job_state()

    def test_option_like_and_noncanonical_task_ids_are_refused(self):
        for task in ("--fresh", "-demo", "a..b", "master-trailing-"):
            with self.subTest(task=task):
                result = self.master(argv=["--purpose", "Deliver", "--criterion", "ok",
                                           "--test-argv", json.dumps(TEST_ARGV),
                                           "--", str(self.repo), task])
                self.assertEqual(result.returncode, 2)
                self.assertIn("invalid task id", result.stderr)
                self.assertEqual(list(self.state_path.parent.glob("*.json")), [])
                self.assertFalse(self.reports.exists())
                self.assertFalse(self.ledger.exists())

    def test_existing_task_is_refused_without_a_side_channel(self):
        subprocess.run(["bash", ROOT / "wsl/pi-swarm.sh", "job-init", "--plan", PLAN, str(self.repo), TASK,
                        "free", "0", "Pre-existing job"],
                       env=self.env, capture_output=True, text=True, timeout=15, check=True)
        before = self.state()
        result = self.master()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("already exists", result.stdout + result.stderr)
        after = self.state()
        self.assertEqual(after["handoffs"], before["handoffs"])
        self.assertEqual(after["revision"], before["revision"])
        self.assertNotIn("Acceptance criteria", after["purpose"])

    def test_rerunning_master_on_a_completed_job_is_refused(self):
        self.assertEqual(self.master().returncode, 0)
        before = self.state()
        report = self.report_text()
        ledger = self.ledger.read_bytes()
        result = self.master()
        self.assertEqual(result.returncode, 1)
        self.assertIn("Swarm master: task already exists; use job-revise.", result.stderr)
        self.assertEqual(self.state()["handoffs"], before["handoffs"])
        self.assertEqual(self.state()["merge_approved"], False)
        self.assertEqual(self.report_text(), report)
        self.assertEqual(self.ledger.read_bytes(), ledger)


class MasterGateTest(MasterFixture):
    def test_git_status_failure_is_logged_and_reported_before_freeze(self):
        run = subprocess.run

        def fail_status(cmd, **kwargs):
            if cmd[0] == "git" and cmd[-2:] == ["status", "--porcelain"]:
                return subprocess.CompletedProcess(cmd, 128, "", "status | failed\n")
            return run(cmd, **kwargs)

        with patch.dict(os.environ, self.env), patch.object(subprocess, "run", side_effect=fail_status):
            rc = pi_master.main([str(self.repo), TASK, "--purpose", "Deliver", "--criterion", "ok",
                                 "--test-argv", json.dumps(TEST_ARGV), "--plan", PLAN])
        self.assertEqual(rc, 128)
        self.assertIsNone(self.state()["candidate"])
        commit = self.ledger_rows()[-1]
        self.assertEqual((commit["event"], commit["status"], commit["exitCode"], commit["reason"]),
                         ("master_commit", "failed", 128, "status | failed"))
        self.assertIn(r"| commit | failed | 128 | status \| failed |", self.report_text())

    def test_report_keeps_multiline_reasons_in_one_table_row(self):
        with patch.dict(os.environ, self.env):
            master = pi_master.Master(TASK)
            master.phase("commit", "failed", 1, "first\r\nsecond\rthird\nfourth")
            master.write_report(self.repo, "Deliver", failed="commit")
        self.assertIn("| commit | failed | 1 | first second third fourth |", self.report_text())

    def test_failed_plan_stops_master_before_dispatch(self):
        result = self.master(env={"STOP": "76"})
        self.assertNotEqual(result.returncode, 0)
        stages = self.state()["handoffs"]["1"]
        self.assertEqual(stages["plan"]["status"], "stopped")
        self.assertNotIn("build", stages)
        self.assertIsNone(self.state()["candidate"])
        events = [row["event"] for row in self.ledger_rows()]
        self.assertIn("master_plan", events)
        self.assertNotIn("master_build", events)
        failed = [row for row in self.ledger_rows() if row["event"] == "master_plan"][0]
        self.assertEqual(failed["status"], "failed")
        self.assertIn("plan", self.report_text())

    def test_build_without_progress_never_freezes_a_candidate(self):
        result = self.master(env={"WRITE_CANDIDATE": "0"})
        self.assertNotEqual(result.returncode, 0)
        stages = self.state()["handoffs"]["1"]
        self.assertEqual(stages["build"]["status"], "stopped")
        self.assertIsNone(self.state()["candidate"])
        self.assertNotIn("master_freeze", [row["event"] for row in self.ledger_rows()])

    def test_failed_review_mints_no_receipt_and_skips_job_done(self):
        result = self.master(env={"VERDICT": "FAIL"})
        self.assertNotEqual(result.returncode, 0)
        state = self.state()
        stages = state["handoffs"]["1"]
        self.assertEqual(stages["review"]["status"], "stopped")
        self.assertNotIn("receipt", stages["review"])
        self.assertNotIn("test", stages)
        self.assertEqual(state["status"], "blocked")
        self.assertEqual(state["merge_recommendation"], "")
        self.assertFalse(state["merge_approved"])
        self.assertNotIn("master_ready", [row["event"] for row in self.ledger_rows()])

    def test_failing_test_command_mints_no_receipt(self):
        result = self.master(argv=[str(self.repo), TASK, "--purpose", "Deliver",
                                    "--criterion", "ok", "--plan", PLAN,
                                    "--test-argv", json.dumps(["python3", "-c", "raise SystemExit(7)"])])
        self.assertNotEqual(result.returncode, 0)
        stages = self.state()["handoffs"]["1"]
        self.assertEqual(stages["review"]["status"], "passed")
        self.assertEqual(stages["test"]["status"], "stopped")
        self.assertEqual(stages["test"]["exitCode"], 65)
        self.assertNotIn("receipt", stages["test"])
        self.assertEqual(self.state()["status"], "blocked")


class MasterCliWiringTest(unittest.TestCase):
    def test_master_is_discoverable_through_the_swarm_cli(self):
        run = Mock()
        with redirect_stdout(io.StringIO()) as out:
            rc = swarm_cli.main(["job", "--json"], run=run)
        self.assertEqual(rc, 0)
        master = json.loads(out.getvalue())["groups"]["job"]["master"]
        self.assertEqual(master["target"], "wsl/pi_master.py")
        self.assertIn("intake", master["description"])
        run.assert_not_called()

    def test_master_check_validates_the_target_without_executing(self):
        run = Mock(return_value=subprocess.CompletedProcess([], 0))
        with redirect_stdout(io.StringIO()):
            rc = swarm_cli.main(["job", "master", "--check"], run=run)
        self.assertEqual(rc, 0)
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()