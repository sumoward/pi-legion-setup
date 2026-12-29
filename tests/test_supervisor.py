import fcntl
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]
SUPERVISOR = ROOT / "supervisor/pi-supervisor.sh"

# The plan gate requires every dispatched job to state a complete plan.
COMPLETE_PLAN = {
    "why": "fixture jobs exist to exercise the queue",
    "how": "run the fixture runner in an isolated worktree",
    "successCriteria": ["fixture events recorded in the test log"],
    "nonGoals": ["merge, push or publish"],
    "inputs": ["fixture git repository"],
    "stopConditions": ["runner exits nonzero"],
    "assumptions": ["the fixture runner is installed"],
}


class SupervisorFixture:
    def setUp(self):
        base = tempfile.TemporaryDirectory()
        self.addCleanup(base.cleanup)
        self.root = Path(base.name)
        self.queue = self.root / "queue"
        self.repo = self.root / "repo"
        (self.repo / ".git").mkdir(parents=True)
        self.events = self.root / "events"
        self.allow_slow = self.root / "allow"
        runner = self.root / "runner.py"
        runner.write_text("""import json, os, pathlib, sys, time
profile, mode, *_ = sys.argv[1:]
if mode == "--check":
    if profile == "ollama":
        print("Held: fixture profile unavailable")
        sys.exit(69)
    sys.exit(0)
key = sys.stdin.readline().strip().split()[-1]
def emit(event):
    with open(os.environ["TEST_EVENTS"], "a") as file:
        file.write(json.dumps([key, event, profile]) + "\\n")
emit("start")
if key == "b-slow":
    while not pathlib.Path(os.environ["TEST_ALLOW"]).exists():
        time.sleep(0.02)
if key.startswith("retry"):
    sys.exit(75)
if key == "test-failed":
    sys.exit(65)
if key == "uncertain":
    sys.exit(1)
if key == "role-cap":
    sys.exit(76)
if key.startswith("overload"):
    sys.exit(77)
if key.startswith("turns"):
    again = "earlier attempt ran out of turns" in sys.stdin.read()
    sys.exit(0 if again and key == "turns-once" else 78)
if key == "mixed-retries":
    attempts = sum(json.loads(line) == [key, "start", profile]
                   for line in pathlib.Path(os.environ["TEST_EVENTS"]).read_text().splitlines())
    sys.exit(75 if attempts % 2 else 77)
emit("end")
""")
        helper = self.root / "worktree"
        helper.write_text('#!/bin/bash\nset -eu\nmkdir -p "$2/$3"\nprintf "%s\\n" "$2/$3"\n')
        helper.chmod(0o755)
        self.env = {**os.environ, "PI_QUEUE_DIR": str(self.queue), "PI_REPORT_DIR": str(self.root / "reports"),
                    "PI_LOG_DIR": str(self.root / "logs"), "PI_LOCAL_RUNNER": str(runner),
                    "PI_WORKTREE_HELPER": str(helper), "PI_MAX_PARALLEL": "2",
                    "PI_HERDR_ENABLED": "0",
                    "PI_COST_LEDGER_PATH": str(self.root / "logs/ledger.jsonl"),
                    "TEST_EVENTS": str(self.events), "TEST_ALLOW": str(self.allow_slow)}

    def command(self, *args, payload=None):
        return subprocess.run([SUPERVISOR, *args], input=payload, text=True, capture_output=True,
                              check=True, env=self.env, timeout=15)

    def poller(self):
        child = subprocess.Popen([SUPERVISOR, "once"], stdout=subprocess.PIPE,
                                 stderr=subprocess.STDOUT, text=True, env=self.env)
        self.addCleanup(child.stdout.close)
        self.addCleanup(child.wait, 15)
        self.addCleanup(self.allow_slow.touch)
        return child

    def submit(self, key, **kwargs):
        payload = dict(id=key, repo=str(self.repo), localProfile="basalt", plan=COMPLETE_PLAN) | kwargs
        return self.command("submit", payload=json.dumps(payload))

    def event_list(self):
        return [json.loads(line) for line in self.events.read_text().splitlines()] if self.events.exists() else []

    def wait_for(self, callback):
        end = time.monotonic() + 6
        while time.monotonic() < end:
            if callback():
                return
            time.sleep(0.03)
        self.fail("fixture did not reach expected state")

    def receipt(self, state, key):
        return json.loads((self.queue / state / f"{key}.json").read_text())


class SupervisorTest(SupervisorFixture, unittest.TestCase):
    def test_renamed_completion_blocks_submission_and_file_drop(self):
        self.submit("completed")
        self.command("once")
        done = self.queue / "needs_review"
        (done / "completed.json").rename(done / "renamed.json")
        self.assertIn("Duplicate submission ignored", self.submit("completed").stdout)
        (self.queue / "queued" / "another-drop.json").write_text(
            json.dumps(dict(id="completed", repo=str(self.repo), localProfile="basalt", plan=COMPLETE_PLAN)))
        self.command("once")
        self.assertEqual(self.event_list().count(["completed", "start", "basalt"]), 1)
        self.assertEqual(len(list((self.queue / "duplicates").glob("*.json"))), 1)

    def test_out_of_turns_continues_once_then_stops(self):
        self.submit("turns-once")    # not idempotent: still one more go
        self.submit("turns-twice")
        self.command("once")
        self.assertEqual([(a["status"], a["reason"]) for a in self.receipt("needs_review", "turns-once")["attempts"]],
                         [("retry", "turn_budget_exhausted"), ("needs_review", "not_reviewed")])
        failed = self.receipt("failed", "turns-twice")
        self.assertEqual([(a["status"], a["reason"]) for a in failed["attempts"]],
                         [("retry", "turn_budget_exhausted"), ("failed", "turn_budget_exhausted")])

    def test_role_stop_is_a_single_acknowledged_handoff_without_retry(self):
        self.submit("role-cap", idempotent=True)
        self.command("once")
        entry = self.receipt("failed", "role-cap")
        self.assertEqual(entry["result"]["reason"], "role_stopped")
        self.assertEqual(len(entry["attempts"]), 1)
        attempt = entry["attempts"][0]
        record = attempt["handoff"]
        self.assertEqual((record["task"], record["stage"], record["revision"], record["owner"]),
                         ("role-cap", "build", attempt["lease"], "worker1"))
        self.assertEqual(record["status"], "stopped")
        self.assertIn("acknowledgedAt", record)
        self.assertIn("completedAt", record)
        # Execution started: resolved provider/model evidence persisted.
        self.assertEqual((entry["result"]["profile"],
                          entry["result"]["provider"],
                          entry["result"]["model"]),
                         ("basalt", "basalt", "qwen4"))
        self.assertEqual((attempt["provider"], attempt["model"]),
                         ("basalt", "qwen4"))
        self.assertEqual(self.event_list(), [["role-cap", "start", "basalt"]])

    def test_cancel_by_payload_id_preserves_renamed_pending_drops(self):
        self.submit("cancel-me")
        queued = self.queue / "queued"
        payload = (queued / "cancel-me.json").read_text()
        (queued / "cancel-me.json").rename(queued / "drop-a.json")
        (queued / "drop-b.json").write_text(payload)
        self.command("cancel", "cancel-me", "operator cancelled")
        self.command("cancel", "cancel-me", "repeat request")
        self.command("once")
        self.assertEqual(self.event_list(), [])
        self.assertEqual(self.receipt("cancelled", "cancel-me")["cancel"]["reason"], "operator cancelled")
        self.assertEqual(len(list((self.queue / "duplicates").glob("*.json"))), 1)

    def test_filename_collision_does_not_cancel_or_overwrite_another_task(self):
        self.submit("b-other")
        queued = self.queue / "queued"
        (queued / "b-other.json").rename(queued / "a-target.json")
        self.assertIn("Queued: a-target", self.submit("a-target").stdout)
        self.command("cancel", "a-target", "operator cancelled")
        self.assertEqual(json.loads((queued / "a-target.json").read_text())["id"], "b-other")
        self.command("once")
        self.assertEqual(self.receipt("cancelled", "a-target")["id"], "a-target")
        self.assertEqual(self.event_list(), [["b-other", "start", "basalt"], ["b-other", "end", "basalt"]])

    def test_conflicting_drops_hold_both_instead_of_claiming_first_filename(self):
        self.submit("target", prompt="original target")
        queued = self.queue / "queued"
        (queued / "00-copy.json").write_text(json.dumps(
            dict(id="target", repo=str(self.repo), localProfile="basalt", prompt="different target",
                 plan=COMPLETE_PLAN)))
        self.command("once")
        self.assertEqual(self.event_list(), [])
        for name, prompt in (("target", "original target"), ("00-copy", "different target")):
            receipt = self.receipt("queued", name)
            self.assertEqual(receipt["prompt"], prompt)
            self.assertEqual(receipt["result"]["status"], "held")
            self.assertEqual(receipt["result"]["reason"], "conflicting_payloads")

    def test_identical_drops_run_once_and_keep_duplicate_evidence(self):
        self.submit("target")
        queued = self.queue / "queued"
        (queued / "00-copy.json").write_bytes((queued / "target.json").read_bytes())
        self.command("once")
        self.assertEqual(self.event_list().count(["target", "start", "basalt"]), 1)
        self.assertEqual(len(list((self.queue / "duplicates").glob("*.json"))), 1)

    def test_malformed_pending_bookkeeping_is_rejected_without_blocking_refill(self):
        self.submit("z-valid")
        queued = self.queue / "queued"
        for key, metadata in (("a-attempts", {"attempts": None}), ("b-result", {"result": None})):
            (queued / f"{key}.json").write_text(json.dumps(
                dict(id=key, repo=str(self.repo), localProfile="basalt", plan=COMPLETE_PLAN) | metadata))
        (queued / "b-result-copy.json").write_text(json.dumps(
            dict(id="b-result", repo=str(self.repo), localProfile="basalt", plan=COMPLETE_PLAN)))
        self.command("once")
        self.assertCountEqual(self.event_list(), [
            [key, event, "basalt"] for key in ("b-result", "z-valid") for event in ("start", "end")
        ])
        rejected = [json.loads(path.read_text()) for path in (self.queue / "rejected").glob("invalid-*.json")]
        self.assertEqual({item["id"]: item.get("attempts", item.get("result")) for item in rejected},
                         {"a-attempts": None, "b-result": None})
        report = next((self.root / "reports").glob("*.md")).read_text()
        self.assertEqual(report.count("invalid_payload: malformed pending entry"), 2)
        self.assertIn("Queued: a-attempts", self.submit("a-attempts").stdout)
        self.command("once")
        self.assertEqual(self.receipt("needs_review", "a-attempts")["id"], "a-attempts")

    def test_parallel_claim_duplicate_submission_and_completion_driven_refill(self):
        for key in ("a-fast", "b-slow", "c-refill"):
            self.submit(key)
        poller = self.poller()
        self.wait_for(lambda: ["b-slow", "start", "basalt"] in self.event_list())
        self.assertIn("already owns refill", self.command("once").stdout)
        self.assertIn("Duplicate", self.submit("b-slow").stdout)
        self.wait_for(lambda: ["c-refill", "end", "basalt"] in self.event_list())
        self.assertNotIn(["b-slow", "end", "basalt"], self.event_list())
        self.allow_slow.touch()
        self.assertEqual(poller.wait(timeout=5), 0, poller.stdout.read())
        self.assertEqual(sum(e[1] == "start" for e in self.event_list()), 3)
        self.assertIn("Duplicate", self.submit("a-fast").stdout)
        self.assertEqual(len(self.receipt("needs_review", "a-fast")["attempts"]), 1)

    def test_live_and_stale_leases_never_replay(self):
        self.command("status")
        token = "a" * 32
        path = self.queue / "claimed" / "legacy.json"
        path.write_text(json.dumps({"id": "legacy", "_claim": {"lease": token, "at": "fixture",
                                                               "evidence": {"worktree": "keep"}}}))
        with (self.queue / "claimed" / f"{token}.lease").open("a") as lease:
            fcntl.flock(lease, fcntl.LOCK_EX)
            self.assertIn("Active jobs : 1 / 2", self.command("status").stdout)
            self.assertTrue(path.exists())
        self.command("once")
        result = self.receipt("failed", "legacy")["result"]
        self.assertEqual(result["reason"], "ambiguous_side_effect")
        self.assertEqual(result["worktree"], "keep")
        self.assertEqual(self.event_list(), [])

    def test_missing_lease_cannot_refill_while_a_pi_runner_is_alive(self):
        self.env["PI_MAX_PARALLEL"] = "1"
        self.submit("b-slow")
        self.submit("c-refill")
        original = self.poller()
        self.wait_for(lambda: ["b-slow", "start", "basalt"] in self.event_list())
        claim = self.receipt("claimed", "b-slow")["_claim"]
        lease = self.queue / "claimed" / f"{claim['lease']}.lease"
        with lease.open("r+") as old_inode:
            lease.unlink()
            with self.assertRaises(BlockingIOError):
                fcntl.flock(old_inode, fcntl.LOCK_EX | fcntl.LOCK_NB)
            # Simulate a new once with no in-memory child handles.
            original.kill()
            original.wait(timeout=5)
            poller = self.poller()
            self.assertIn("Active jobs : 1 / 1", self.command("status").stdout)
            time.sleep(0.45)
            os.kill(claim["childPgid"], 0)
            self.assertEqual(self.event_list(), [["b-slow", "start", "basalt"]])
            self.assertFalse(lease.exists())
            self.assertTrue((self.queue / "claimed" / "b-slow.json").exists())

        self.allow_slow.touch()
        self.assertEqual(poller.wait(timeout=5), 0, poller.stdout.read())
        self.assertEqual(self.event_list(), [
            ["b-slow", "start", "basalt"], ["b-slow", "end", "basalt"],
            ["c-refill", "start", "basalt"], ["c-refill", "end", "basalt"],
        ])
        self.assertEqual(self.receipt("needs_review", "b-slow")["result"]["reason"], "not_reviewed")

    def test_live_child_group_counts_even_without_worker_or_lease(self):
        self.command("status")
        path = self.queue / "claimed" / "orphan.json"
        token = "a" * 32
        with subprocess.Popen(["sleep", "15"], start_new_session=True) as runner:
            try:
                path.write_text(json.dumps({"id": "orphan", "_claim": {
                    "lease": token, "at": "fixture", "childPgid": runner.pid,
                }}))
                self.assertIn("Active jobs : 1 / 2", self.command("status").stdout)
            finally:
                runner.terminate()
        self.assertIn("Active jobs : 0 / 2", self.command("status").stdout)
        self.assertTrue(path.exists())
        self.assertFalse((self.queue / "claimed" / f"{token}.lease").exists())
        self.command("once")
        self.assertEqual(self.receipt("failed", "orphan")["result"]["reason"], "ambiguous_side_effect")

    def test_recycled_worker_and_runner_ids_do_not_keep_a_stale_lease_alive(self):
        self.command("status")
        with subprocess.Popen(["sleep", "15"], start_new_session=True) as unrelated:
            try:
                stat = Path(f"/proc/{unrelated.pid}/stat").read_text()
                different_start = int(stat.rsplit(")", 1)[1].split()[19]) + 1
                for key, fields in (
                        ("worker-reused", {"pid": unrelated.pid, "pgid": unrelated.pid, "pidStart": different_start}),
                        ("runner-reused", {"childPgid": unrelated.pid, "childPgidStart": different_start})):
                    path = self.queue / "claimed" / f"{key}.json"
                    path.write_text(json.dumps({"id": key, "_claim": {"at": "fixture", "lease": "f" * 32} | fields}))
                self.assertIn("Active jobs : 0 / 2", self.command("status").stdout)
                self.command("once")
                for key in ("worker-reused", "runner-reused"):
                    self.assertEqual(self.receipt("failed", key)["result"]["reason"], "ambiguous_side_effect")
                self.assertIsNone(unrelated.poll())
            finally:
                unrelated.terminate()

    def test_pause_drain_and_cancel_keep_evidence(self):
        self.command("pause", "operator checking profile")
        self.submit("a-pending")
        self.command("once")
        self.assertEqual(self.event_list(), [])
        self.command("cancel", "a-pending", "withdrawn")
        self.assertEqual(self.receipt("cancelled", "a-pending")["cancel"]["reason"], "withdrawn")
        self.submit("b-slow")
        self.command("resume", "profile checked")
        poller = self.poller()
        self.wait_for(lambda: ["b-slow", "start", "basalt"] in self.event_list())
        drain = subprocess.Popen([SUPERVISOR, "drain", "planned maintenance"], env=self.env)
        self.addCleanup(drain.wait, 15)
        self.wait_for(lambda: "draining" in self.command("status").stdout)
        self.assertIsNone(drain.poll())
        self.submit("c-pending")
        self.command("cancel", "b-slow", "operator stopped run")
        self.assertEqual(drain.wait(timeout=5), 0)
        self.assertEqual(poller.wait(timeout=5), 0, poller.stdout.read())
        receipt = self.receipt("cancelled", "b-slow")
        self.assertEqual(receipt["result"]["detail"], "operator stopped run")
        for field in ("worktree", "logFile"):
            self.assertTrue(Path(receipt["result"][field]).exists())
        self.assertEqual(self.event_list(), [["b-slow", "start", "basalt"]])
        self.assertEqual(self.receipt("queued", "c-pending")["id"], "c-pending")

    def test_only_transient_idempotent_attempts_retry_and_profile_holds(self):
        self.submit("retry-capped", idempotent=True)
        self.submit("retry-unsafe")
        self.submit("test-failed", idempotent=True, verifyArgv=["python3", "-m", "unittest"])
        self.submit("uncertain", idempotent=True)
        self.submit("unavailable", localProfile="ollama", idempotent=True)
        started = time.monotonic()
        self.command("once")
        self.assertGreaterEqual(time.monotonic() - started, 6)
        cap = self.receipt("failed", "retry-capped")["attempts"]
        self.assertEqual([a["status"] for a in cap], ["retry", "retry", "failed"])
        self.assertEqual([a.get("retryDelaySec") for a in cap], [2, 4, None])
        # Transient transport delivered no model request: the retry
        # attempts carry no provider/model claim.
        self.assertEqual([(a["provider"], a["model"]) for a in cap],
                         [("", ""), ("", ""), ("", "")])
        for key, reason in [("retry-unsafe", "transient_transport"),
                            ("test-failed", "deterministic_test_failure"), ("uncertain", "ambiguous_side_effect")]:
            attempts = self.receipt("failed", key)["attempts"]
            self.assertEqual([a["reason"] for a in attempts], [reason])
        # Deterministic test failure ran the model first: evidence kept.
        failed = self.receipt("failed", "test-failed")["result"]
        self.assertEqual((failed["provider"], failed["model"]),
                         ("basalt", "qwen4"))
        held = self.receipt("queued", "unavailable")
        self.assertEqual([a["reason"] for a in held["attempts"]], ["profile_unavailable"])
        # Held before execution: resolved profile only, no model claim.
        self.assertEqual((held["result"]["profile"],
                          held["result"]["provider"],
                          held["result"]["model"]),
                         ("ollama", "", ""))
        self.assertIn("fixture profile unavailable", Path(held["result"]["logFile"]).read_text())
        self.command("cancel", "unavailable", "profile not approved")
        self.assertEqual(self.receipt("cancelled", "unavailable")["result"]["reason"], "cancelled")

    def test_backend_overload_retries_only_idempotent_work_up_to_cap(self):
        self.submit("overload-capped", idempotent=True)
        self.submit("overload-unsafe")
        started = time.monotonic()
        self.command("once")
        self.assertGreaterEqual(time.monotonic() - started, 6)
        for key, statuses, delays in [
                ("overload-capped", ["retry", "retry", "failed"], [2, 4, None]),
                ("overload-unsafe", ["failed"], [None])]:
            with self.subTest(key=key):
                attempts = self.receipt("failed", key)["attempts"]
                self.assertEqual([a["status"] for a in attempts], statuses)
                self.assertEqual([a.get("retryDelaySec") for a in attempts], delays)
                self.assertEqual({(a["reason"], a["exitCode"]) for a in attempts}, {("backend_overloaded", 77)})

    def test_mixed_retryable_failures_share_the_attempt_cap(self):
        self.submit("mixed-retries", idempotent=True)
        self.command("once")
        attempts = self.receipt("failed", "mixed-retries")["attempts"]
        self.assertEqual([a["reason"] for a in attempts],
                         ["transient_transport", "backend_overloaded", "transient_transport"])
        self.assertEqual([a["status"] for a in attempts], ["retry", "retry", "failed"])
        self.assertEqual([a.get("retryDelaySec") for a in attempts], [2, 4, None])
        self.assertEqual(self.event_list(), [["mixed-retries", "start", "basalt"]] * 3)

    def test_resolved_provider_model_evidence_in_receipts(self):
        # Requested basalt runs basalt/qwen4; legacy and fallback/free
        # submissions resolve to ollama (env profile) and, being held
        # before execution, claim no provider/model.
        self.env["PI_LOCAL_PROFILE"] = "ollama"
        self.submit("completed")
        self.submit("legacy-ollama", localProfile=None,
                    model="ollama/qwen3.5:9b")
        self.submit("fallback-free", localProfile=None, model="fallback/free")
        self.command("once")
        done = self.receipt("needs_review", "completed")
        self.assertEqual((done["result"]["profile"],
                          done["result"]["provider"],
                          done["result"]["model"]),
                         ("basalt", "basalt", "qwen4"))
        self.assertIn("completedAt", done["result"])
        self.assertEqual((done["attempts"][-1]["provider"],
                          done["attempts"][-1]["model"]),
                         ("basalt", "qwen4"))
        for key in ("legacy-ollama", "fallback-free"):
            held = self.receipt("queued", key)
            self.assertEqual(held["result"]["status"], "held")
            self.assertEqual((held["result"]["profile"],
                              held["result"]["provider"],
                              held["result"]["model"]),
                             ("ollama", "", ""))

    def test_malformed_claimed_json_is_quarantined_without_halting_queue_or_replaying(self):
        self.command("status")
        live_token = "b" * 32
        live_path = self.queue / "claimed" / "live-job.json"
        live_path.write_text(json.dumps({
            "id": "live-job",
            "cancel": False,
            "_claim": {"lease": live_token, "at": "fixture"},
        }))
        raw_corrupt = "{\nnot json\n"
        (self.queue / "claimed" / "corrupt.json").write_text(raw_corrupt)
        self.submit("valid-job")

        with (self.queue / "claimed" / f"{live_token}.lease").open("a") as lease:
            fcntl.flock(lease, fcntl.LOCK_EX)
            status = self.command("status").stdout
            self.assertIn("Active jobs : 1 / 2", status)
            self.assertTrue(live_path.exists())
            self.assertEqual((self.queue / "claimed" / "corrupt.json").read_text(), raw_corrupt)

        self.command("once")
        self.assertFalse((self.queue / "claimed" / "corrupt.json").exists())
        self.assertEqual(self.event_list(), [["valid-job", "start", "basalt"], ["valid-job", "end", "basalt"]])
        self.assertEqual(list((self.queue / "queued").glob("*.json")), [])
        self.assertEqual(self.receipt("needs_review", "valid-job")["id"], "valid-job")

        quarantined = list((self.queue / "rejected").glob("claimed-*.json"))
        self.assertEqual(len(quarantined), 1)
        self.assertEqual(quarantined[0].read_text(), raw_corrupt)

        failed = self.receipt("failed", "corrupt")
        self.assertEqual(failed["id"], "corrupt")
        self.assertEqual(failed["result"]["status"], "failed")
        self.assertEqual(failed["result"]["reason"], "malformed_claim")
        self.assertEqual(failed["result"]["originalFile"], "corrupt.json")
        self.assertEqual(failed["result"]["quarantinedFile"], str(quarantined[0]))
        self.assertIn("JSONDecodeError", failed["result"]["error"])

        report = next((self.root / "reports").glob("*.md")).read_text()
        self.assertIn("malformed_claim", report)
        self.assertIn(quarantined[0].name, report)

        # Ambiguous claimed work must not be silently replayed on resubmission or file drop.
        self.assertIn("Duplicate submission ignored", self.submit("corrupt").stdout)
        (self.queue / "queued" / "corrupt-drop.json").write_text(
            json.dumps(dict(id="corrupt", repo=str(self.repo), localProfile="basalt")))
        self.command("once")
        self.assertEqual(self.event_list(), [["valid-job", "start", "basalt"], ["valid-job", "end", "basalt"]])
        self.assertEqual(len(list((self.queue / "duplicates").glob("*.json"))), 1)

    def test_structurally_malformed_claimed_entries_are_quarantined_and_unrelated_jobs_run(self):
        self.command("status")
        claimed = self.queue / "claimed"
        (claimed / "not-object.json").write_text(json.dumps(["bad"]))
        (claimed / "bad-dest.json").write_text(json.dumps({"id": "bad-dest", "_destination": "bogus"}))
        (claimed / "bad-claim.json").write_text(json.dumps({"id": "bad-claim", "_claim": "oops"}))
        (claimed / "null-claim.json").write_text(json.dumps({"id": "null-claim", "_claim": None}))
        (claimed / "bad-cancel.json").write_text(json.dumps({"id": "bad-cancel", "cancel": "oops"}))
        (claimed / "empty-cancel.json").write_text(json.dumps({"id": "empty-cancel", "cancel": {}}))
        (claimed / "bad-attempts.json").write_text(json.dumps({
            "id": "bad-attempts",
            "_claim": {"lease": "c" * 32, "at": "fixture"},
            "attempts": None,
        }))
        (claimed / "bad-lease-dir.json").write_text(json.dumps({
            "id": "bad-lease-dir",
            "_claim": {"lease": "d" * 32, "at": "fixture"},
        }))
        (claimed / f"{'d' * 32}.lease").mkdir()
        target = self.root / "external.json"
        target.write_text("{}")
        (claimed / "link-claim.json").symlink_to(target)

        self.submit("healthy-after")
        self.command("once")

        self.assertEqual(self.event_list(), [
            ["healthy-after", "start", "basalt"],
            ["healthy-after", "end", "basalt"],
        ])
        self.assertEqual(list(claimed.glob("*.json")), [])
        self.assertEqual(len(list((self.queue / "rejected").glob("claimed-*.json"))), 9)
        for key in ("not-object", "bad-dest", "bad-claim", "null-claim", "bad-cancel", "empty-cancel",
                    "bad-attempts", "bad-lease-dir", "link-claim"):
            receipt = self.receipt("failed", key)
            self.assertEqual(receipt["result"]["reason"], "malformed_claim")
            self.assertTrue(Path(receipt["result"]["quarantinedFile"]).exists()
                            or Path(receipt["result"]["quarantinedFile"]).is_symlink())
        self.assertTrue(target.exists())

    def test_quarantine_keeps_claim_if_failed_receipt_write_fails(self):
        self.command("status")
        claimed_path = self.queue / "claimed" / "unwritable-fail.json"
        claimed_path.write_text(json.dumps({"id": "unwritable-fail", "_claim": "bad"}))
        failed_dir = self.queue / "failed"
        failed_dir.chmod(0o500)
        self.addCleanup(failed_dir.chmod, 0o700)
        res = subprocess.run([SUPERVISOR, "once"], text=True, capture_output=True, env=self.env, timeout=15)
        self.assertNotEqual(res.returncode, 0)
        self.assertTrue(claimed_path.exists())
        self.assertEqual(list((self.queue / "rejected").glob("claimed-*.json")), [])
        self.assertIn("Duplicate submission ignored", self.submit("unwritable-fail").stdout)

    def test_transient_move_error_does_not_quarantine_valid_completed_claim(self):
        self.command("status")
        claimed_path = self.queue / "claimed" / "finished-ok.json"
        claimed_path.write_text(json.dumps({
            "id": "finished-ok",
            "_destination": "done",
            "result": {"status": "done", "reason": "success"},
        }))
        done_dir = self.queue / "done"
        done_dir.chmod(0o500)
        self.addCleanup(done_dir.chmod, 0o700)
        res = subprocess.run([SUPERVISOR, "once"], text=True, capture_output=True, env=self.env, timeout=15)
        self.assertNotEqual(res.returncode, 0)
        self.assertTrue(claimed_path.exists())
        self.assertEqual(list((self.queue / "rejected").glob("claimed-*.json")), [])
        self.assertEqual(list((self.queue / "failed").glob("*.json")), [])

        done_dir.chmod(0o700)
        self.command("once")
        self.assertFalse(claimed_path.exists())
        self.assertEqual(self.receipt("done", "finished-ok")["result"]["status"], "done")

    def test_quarantine_rolls_back_failed_receipt_if_rename_fails(self):
        self.command("status")
        claimed_path = self.queue / "claimed" / "rename-fail.json"
        claimed_path.write_text("{\nnot json\n")
        rejected_dir = self.queue / "rejected"
        rejected_dir.chmod(0o500)
        self.addCleanup(rejected_dir.chmod, 0o700)
        res = subprocess.run([SUPERVISOR, "once"], text=True, capture_output=True, env=self.env, timeout=15)
        self.assertNotEqual(res.returncode, 0)
        self.assertTrue(claimed_path.exists())
        self.assertEqual(list((self.queue / "failed").glob("*.json")), [])

        rejected_dir.chmod(0o700)
        self.command("once")
        self.assertFalse(claimed_path.exists())
        failed_files = list((self.queue / "failed").glob("*.json"))
        self.assertEqual(len(failed_files), 1)
        receipt = json.loads(failed_files[0].read_text())
        self.assertTrue(Path(receipt["result"]["quarantinedFile"]).exists())
