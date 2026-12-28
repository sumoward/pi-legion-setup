import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from wsl.pi_handoff import CheckedMerge, Job, TaskState, complete, git, handoff, publish_merge


ROOT = Path(__file__).resolve().parents[1]


class StructuredJobTest(unittest.TestCase):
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
        self.log = self.home / "pi-logs"
        self.state_path = self.code / ".swarm/job.json"
        self.env = dict(os.environ, HOME=str(self.home), PI_ROLE="", PI_CODE_DIR=str(self.code),
                        PI_LOG_DIR=str(self.log), PI_LOCAL_PROFILE="basalt",
                        PI_LOCAL_RUNNER=str(self.runner), PI_WORKTREE_HELPER=str(worktree),
                        GIT_AUTHOR_NAME="Fixture", GIT_AUTHOR_EMAIL="fixture@example.invalid",
                        GIT_COMMITTER_NAME="Fixture", GIT_COMMITTER_EMAIL="fixture@example.invalid")
        self.runner.write_text(r"""
import json, os, pathlib, subprocess, sys, time
profile, mode, *args = sys.argv[1:]
assert profile == "basalt"
if mode == "--check":
    sys.exit(0)
if mode == "--test-only":
    sys.exit(0 if subprocess.run(json.loads(args[0])).returncode == 0 else 65)
role = args[1]
prompt = sys.stdin.read()
assert "Task specification:\nFixture\n\nStage assignment:\n" in prompt
def message(text):
    print(json.dumps(dict(type="message_end", message=dict(role="assistant", stopReason="stop",
        content=[dict(type="text", text=text)]))))
if role == "worker1":
    assert "--lead-strict" not in args
    pathlib.Path("candidate.txt").write_text("expected\n")
else:
    assert "--lead-strict" in args
if role == "worker2":
    assert pathlib.Path("candidate.txt").read_text() == "expected\n"
    while os.environ.get("WAIT") and not pathlib.Path(os.environ["WAIT"]).exists():
        time.sleep(.02)
    fields = os.environ.get("REVIEW_FIELDS", "full")
    text = "" if fields == "bare" else "Evidence: candidate.txt"
    if fields == "full":
        text += "\nBlast radius: candidate.txt only\nRollback: git revert"
    message(text + "\nREVIEW: " + os.environ.get("VERDICT", "PASS"))
elif role == "lead" and "Adversarial review interrogation" in prompt:
    text = "DISSENT: evidence was not independently re-run\n" if os.environ.get("JUDGE_DISSENT") else ""
    verdict = os.environ.get("JUDGE_VERDICT", "ACCEPT")
    message(text + ("" if verdict == "none" else "VERDICT: " + verdict))
sys.exit(int(os.environ.get("STOP", "0")))
""")
        self.git(self.repo, "init", "-b", "main")
        self.git(self.repo, "commit", "--allow-empty", "-m", "base")
        self.ok("job-init", str(self.repo), "job", "free", "0", "Fixture")
        self.wt = Path(self.state()["worktrees"]["worker1"])

    def git(self, repo, *args):
        return subprocess.check_output(["git", "-C", repo, *args], text=True, env=self.env).strip()

    def argv(self, *args):
        return ["bash", ROOT / "wsl/pi-swarm.sh", *args]

    def cmd(self, *args, **env):
        return subprocess.run(self.argv(*args), env=self.env | env, capture_output=True, text=True, timeout=10)

    def ok(self, *args, **env):
        result = self.cmd(*args, **env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout

    def refused(self, *args, contains, **env):
        result = self.cmd(*args, **env)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(contains, result.stdout + result.stderr)

    def state(self):
        return json.loads(self.state_path.read_text())

    def backlog(self):
        path = self.code / ".swarm" / "improvement-backlog.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def freeze(self):
        self.ok("delegate", "lead", "Plan")
        self.ok("delegate", "worker1", "Build")
        self.git(self.wt, "add", "candidate.txt")
        self.git(self.wt, "commit", "-m", "candidate")
        self.ok("job-freeze", "job")
        return self.git(self.wt, "rev-parse", "HEAD")

    def test_frozen_candidate_requires_two_independent_receipts_and_human(self):
        sha = self.freeze()
        self.refused("delegate", "worker1", "Duplicate", contains="duplicate")
        self.refused("job-done", "job", contains="separate passing review and test receipts")
        self.ok("delegate", "worker2", "Review")
        self.refused("job-done", "job", contains="separate passing review and test receipts")
        test = ["python3", "-c", 'assert open("candidate.txt").read() == "expected\\n"']
        self.ok("delegate", "shell", json.dumps(test))
        self.assertIn(sha, self.ok("job-done", "job", "Ready"))
        state = self.state()
        self.assertFalse(state["merge_approved"])
        for stage, role in (("review", "worker2"), ("test", "shell")):
            record = state["handoffs"]["1"][stage]
            self.assertEqual((record["task"], record["stage"], record["revision"], record["owner"]),
                             ("job", stage, 1, role))
            self.assertIn("acknowledgedAt", record)
            self.assertEqual(record["receipt"]["candidate"], sha)
            self.assertTrue(Path(record["receipt"]["logFile"]).is_file())
        self.refused("approve-merge", "job", PI_ROLE="worker1", contains="operator-only")
        self.git(self.wt, "commit", "--allow-empty", "-m", "drift")
        self.refused("approve-merge", "job", contains="receipts invalidated")
        records = self.state()["handoffs"]["1"]
        self.assertTrue(all("invalidatedAt" in records[s]["receipt"] for s in ("review", "test")))
        self.ok("job-revise", "job")
        self.assertEqual(self.state()["revision"], 2)

    def test_review_gate_requires_evidence_blast_radius_and_rollback(self):
        self.freeze()
        self.refused("delegate", "worker2", "Review", REVIEW_FIELDS="partial", contains="review gate")
        record = self.state()["handoffs"]["1"]["review"]
        self.assertEqual(record["status"], "stopped")
        self.assertNotIn("receipt", record)
        self.assertEqual(self.state()["status"], "blocked")
        self.ok("job-revise", "job")
        self.ok("delegate", "lead", "Plan")
        self.ok("delegate", "worker1", "Build")
        self.git(self.wt, "commit", "--allow-empty", "-m", "candidate revision 2")
        self.ok("job-freeze", "job")
        self.refused("delegate", "worker2", "Review", REVIEW_FIELDS="bare", contains="review gate")
        entries = self.backlog()
        self.assertEqual(len(entries), 2)
        entry = entries[-1]
        self.assertEqual((entry["revision"], entry["review"], entry["verdict"]), (2, "stopped", None))
        self.assertEqual((entry["evidence"], entry["blastRadius"], entry["rollback"]), ([], "", ""))
        self.assertEqual(entry["reason"], "independent review did not pass the review gate")

    def test_adversarial_interrogation_reject_blocks_receipt_and_records_dissent(self):
        self.freeze()
        self.refused("delegate", "worker2", "Review", JUDGE_VERDICT="REJECT", JUDGE_DISSENT="1",
                     contains="adversarial interrogation returned REJECT")
        record = self.state()["handoffs"]["1"]["review"]
        self.assertEqual(record["status"], "stopped")
        self.assertNotIn("receipt", record)
        entry = self.backlog()[-1]
        self.assertEqual((entry["review"], entry["verdict"]), ("stopped", "REJECT"))
        self.assertEqual(entry["dissent"], ["evidence was not independently re-run"])
        self.assertEqual(entry["reason"], "adversarial interrogation returned REJECT")

    def test_judge_without_verdict_fails_the_gate(self):
        self.freeze()
        self.refused("delegate", "worker2", "Review", JUDGE_VERDICT="none", contains="no verdict")
        self.assertNotIn("receipt", self.state()["handoffs"]["1"]["review"])
        self.assertIsNone(self.backlog()[-1]["verdict"])

    def test_passing_review_records_gate_receipt_and_backlog_verdict(self):
        sha = self.freeze()
        self.ok("delegate", "worker2", "Review", JUDGE_DISSENT="1")
        gate = self.state()["handoffs"]["1"]["review"]["receipt"]["gate"]
        self.assertEqual(gate, {"evidence": ["candidate.txt"], "blastRadius": "candidate.txt only",
                                "rollback": "git revert", "verdict": "ACCEPT",
                                "dissent": ["evidence was not independently re-run"]})
        entry = self.backlog()[-1]
        self.assertEqual((entry["task"], entry["revision"], entry["candidate"]), ("job", 1, sha))
        self.assertEqual((entry["review"], entry["verdict"]), ("passed", "ACCEPT"))
        self.assertEqual(entry["evidence"], ["candidate.txt"])
        self.assertEqual((entry["blastRadius"], entry["rollback"]), ("candidate.txt only", "git revert"))
        self.assertEqual(entry["dissent"], ["evidence was not independently re-run"])

    def test_failed_real_test_and_role_stop_never_mint_receipts(self):
        self.refused("delegate", "lead", "Plan", STOP="76", contains="hand off")
        self.assertEqual(self.state()["handoffs"]["1"]["plan"]["status"], "stopped")
        self.refused("delegate", "worker1", "Build", contains="blocked")
        self.ok("job-revise")
        self.freeze()
        self.refused("delegate", "shell", '["python3","-c","raise SystemExit(7)"]',
                     contains="test command failed")
        record = self.state()["handoffs"]["2"]["test"]
        self.assertNotIn("receipt", record)
        self.assertEqual(record["exitCode"], 65)

    def test_operator_can_recover_unapproved_legacy_job_with_same_id(self):
        state = self.state()
        for key in ("revision", "handoffs", "candidate"):
            state.pop(key)
        state.update(version=2, status="done", merge_recommendation="legacy approval request")
        self.state_path.write_text(json.dumps(state))
        self.refused("job-init", str(self.repo), "job", contains="Task already exists")
        self.refused("job-done", "job", contains="migrate-legacy")
        self.ok("job-revise", "job", "migrate-legacy")
        migrated = self.state()
        self.assertEqual((migrated["version"], migrated["id"], migrated["revision"]), (3, "job", 1))
        self.assertEqual(migrated["worktrees"], state["worktrees"])
        self.assertEqual(migrated["handoffs"], {"1": {}})
        self.assertFalse(migrated["merge_approved"])
        self.assertNotIn("legacy approval request", migrated["merge_recommendation"])
        self.ok("delegate", "lead", "Plan")

    def test_duplicate_running_review_and_completion_after_drift_are_rejected(self):
        self.freeze()
        allow = self.home / "continue"
        with subprocess.Popen(self.argv("delegate", "worker2", "Review"), env=self.env | {"WAIT": str(allow)},
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) as child:
            try:
                deadline = time.monotonic() + 5
                while "review" not in self.state()["handoffs"]["1"] and time.monotonic() < deadline:
                    time.sleep(.02)
                self.assertEqual(self.state()["handoffs"]["1"]["review"]["status"], "running")
                self.refused("delegate", "worker2", "Duplicate", contains="already running")
                self.refused("job-revise", contains="still running")
                self.git(self.repo, "commit", "--allow-empty", "-m", "base drift")
            finally:
                allow.touch()
            output, _ = child.communicate(timeout=10)
        self.assertNotEqual(child.returncode, 0)
        self.assertIn("drift", output)
        self.assertNotIn("receipt", self.state()["handoffs"]["1"]["review"])

    def test_review_cleanup_failure_never_records_a_passing_receipt(self):
        self.freeze()
        job = Job(self.state_path)

        def fail_cleanup(repo, *args):
            result = git(repo, *args)
            if args[:2] == ("worktree", "remove"):
                raise OSError("mock snapshot cleanup failure")
            return result

        with patch.dict(os.environ, self.env | {"VERDICT": "FAIL"}), \
                patch("wsl.pi_handoff.git", side_effect=fail_cleanup), job.stage_lock("review") as lease:
            with self.assertRaisesRegex(OSError, "cleanup failure"):
                job.stage("review", "Review", self.runner, self.log, None, lease)
        record = self.state()["handoffs"]["1"]["review"]
        self.assertEqual(record["status"], "stopped")
        self.assertNotIn("receipt", record)

    def test_owners_and_stale_revision_are_enforced(self):
        record = handoff("job", "review", 2, "worker2", "Review candidate")
        for revision, owner in ((1, "worker2"), (2, "worker1")):
            with self.assertRaisesRegex(ValueError, "stale"):
                complete(record, revision, owner, "passed")
        complete(record, 2, "worker2", "passed")
        with self.assertRaisesRegex(ValueError, "duplicate"):
            complete(record, 2, "worker2", "passed")

    def test_human_confirmation_merges_the_pinned_commit_only(self):
        sha = self.freeze()
        base = self.state()["candidate"]["base"]
        self.ok("delegate", "worker2", "Review")
        self.ok("delegate", "shell", '["python3","-c","assert True"]')
        self.ok("job-done", "job", "Ready")
        job = Job(self.state_path)
        for answer in ("n", "yes"):
            with patch.dict(os.environ, self.env), patch("wsl.pi_handoff.open", create=True,
                                                         side_effect=[io.StringIO(answer), io.StringIO()]):
                with job.locked() as state:
                    job.gate(state, "approve", "")
            self.assertEqual(self.state()["merge_approved"], answer == "yes")
        self.assertEqual(self.git(self.repo, "rev-parse", "HEAD^1"), base)
        self.assertEqual(self.git(self.repo, "rev-parse", "HEAD^2"), sha)
        self.assertEqual(self.git(self.repo, "rev-parse", "HEAD^{tree}"),
                         self.git(self.repo, "rev-parse", sha + "^{tree}"))
        self.assertEqual(self.git(self.repo, "status", "--porcelain"), "")

    def ready_for_approval(self):
        self.freeze()
        self.ok("delegate", "worker2", "Review")
        self.ok("delegate", "shell", '["python3","-c","assert True"]')
        self.ok("job-done", "job", "Ready")

    def approve(self):
        job = Job(self.state_path)
        with patch.dict(os.environ, self.env), \
                patch("wsl.pi_handoff.open", create=True, side_effect=[io.StringIO("yes"), io.StringIO()]), \
                job.locked() as state:
            job.gate(state, "approve", "")

    def test_approval_rejects_base_ref_advancing_at_publication(self):
        self.ready_for_approval()
        advanced = None

        def advance_base(repo, *args):
            nonlocal advanced
            git(repo, "commit", "--allow-empty", "-m", "Advance base after validation")
            advanced = git(repo, "rev-parse", "HEAD")
            return publish_merge(repo, *args)

        with patch("wsl.pi_handoff.publish_merge", side_effect=advance_base):
            with self.assertRaisesRegex(ValueError, "receipts invalidated"):
                self.approve()
        self.assertIsNotNone(advanced)
        self.assertEqual(self.git(self.repo, "rev-parse", "HEAD"), advanced)
        state = self.state()
        self.assertFalse(state["merge_approved"])
        self.assertEqual(state["status"], "blocked")
        for stage in ("review", "test"):
            self.assertEqual(state["handoffs"]["1"][stage]["receipt"]["invalidatedAt"],
                             state["candidate"]["invalidatedAt"])

    def test_locked_base_index_leaves_approval_retryable(self):
        self.ready_for_approval()
        base = self.state()["candidate"]["base"]
        lock = self.repo / ".git/index.lock"
        lock.touch()
        self.addCleanup(lock.unlink, missing_ok=True)
        with self.assertRaises(subprocess.CalledProcessError):
            self.approve()
        self.assertEqual(self.git(self.repo, "rev-parse", "HEAD"), base)
        self.assertEqual(self.git(self.repo, "status", "--porcelain"), "")
        self.assertFalse(self.state()["merge_approved"])
        lock.unlink()
        self.approve()
        self.assertTrue(self.state()["merge_approved"])
        self.assertEqual(self.git(self.repo, "status", "--porcelain"), "")

    def test_merge_hook_and_signing_config_can_veto_publication(self):
        self.ready_for_approval()
        base = self.state()["candidate"]["base"]
        hook = self.repo / ".git/hooks/pre-merge-commit"
        signer = self.home / "mock-signer"
        marker = self.home / "merge-invoked"
        for program in (hook, signer):
            program.write_text(f'#!/bin/sh\ntouch "{marker}"\nexit 1\n')
            program.chmod(0o700)
        with self.assertRaises(subprocess.CalledProcessError):
            self.approve()
        self.assertTrue(marker.exists())
        self.assertFalse(self.state()["merge_approved"])
        self.assertEqual(self.git(self.repo, "rev-parse", "HEAD"), base)
        marker.unlink()
        hook.unlink()
        self.env.update(GIT_CONFIG_COUNT="2", GIT_CONFIG_KEY_0="commit.gpgSign",
                        GIT_CONFIG_VALUE_0="true", GIT_CONFIG_KEY_1="gpg.program",
                        GIT_CONFIG_VALUE_1=str(signer))
        with self.assertRaises(subprocess.CalledProcessError):
            self.approve()
        self.assertTrue(marker.exists())
        self.assertFalse(self.state()["merge_approved"])
        self.assertEqual(self.git(self.repo, "rev-parse", "HEAD"), base)


class IllegalStateTests(unittest.TestCase):
    def receipts(self):
        return {stage: {"status": "passed", "revision": 1,
                        "receipt": {"candidate": "abc", "owner": owner, "exitCode": 0}}
                for stage, owner in (("review", "worker2"), ("test", "shell"))}

    def checked(self, stages, **candidate):
        return CheckedMerge({"sha": "abc", "base": "def", "baseBranch": "refs/heads/main", **candidate}, stages, 1)

    def test_task_states_are_closed(self):
        self.assertEqual([str(state) for state in TaskState],
                         ["queued", "claimed", "running", "waiting-approval", "done", "failed"])
        self.assertIs(TaskState.of_job("done"), TaskState.WAITING_APPROVAL)
        self.assertIs(TaskState.of_job("merged"), TaskState.DONE)
        with self.assertRaises(ValueError):
            TaskState.of_job("shipped")

    def test_unknown_job_status_is_never_saved(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "job.json"
            job = Job(path)
            job.repo = root
            with self.assertRaises(ValueError):
                job.save({"status": "shipped"})
            self.assertFalse(path.exists())

    def test_merge_needs_every_check(self):
        self.assertEqual(self.checked(self.receipts()).sha, "abc")
        for stage in ("review", "test"):
            for key, value in (("status", "stopped"), ("revision", 2), ("receipt", {})):
                stages = self.receipts()
                stages[stage][key] = value
                with self.assertRaises(ValueError):
                    self.checked(stages)
            for key, value in (("candidate", "old"), ("owner", "worker1"), ("exitCode", 1),
                               ("invalidatedAt", "now")):
                stages = self.receipts()
                stages[stage]["receipt"][key] = value
                with self.assertRaises(ValueError):
                    self.checked(stages)
        with self.assertRaises(ValueError):
            self.checked(self.receipts(), invalidatedAt="now")

    def test_publish_merge_refuses_unchecked_candidate(self):
        with self.assertRaises(TypeError):
            publish_merge(".", {"sha": "abc", "base": "def", "baseBranch": "refs/heads/main"}, "w", "m", "msg")
