from io import BytesIO
import fcntl
import json
from pathlib import Path
import shlex
import sys
import time
import unittest
from unittest.mock import patch

from supervisor.herdr_runner import HerdrClient
from supervisor.pi_supervisor import Queue

if __package__:
    from .test_supervisor import SupervisorFixture
else:
    from test_supervisor import SupervisorFixture


class SupervisorHerdrTest(SupervisorFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.run_ledger = self.root / "run-ledger.jsonl"
        self.env["PI_RUN_LEDGER_PATH"] = str(self.run_ledger)
        binary = self.root / "herdr"
        self.calls = self.root / "herdr-calls"
        binary.write_text("""#!/usr/bin/env python3
import json, os, pathlib, sys, time

args = sys.argv[1:]
with open(os.environ["HERDR_TEST_CALLS"], "a") as calls:
    calls.write(json.dumps(args) + "\\n")
mode = os.environ["HERDR_TEST_MODE"]
command = args[:2]
result = {}
if command == ["workspace", "list"]:
    if mode == "offline":
        sys.exit(1)
    workspace = {"workspace_id": "w3", "label": "pi-swarm"}
    result = {"workspaces": [] if mode == "no-workspace" else [workspace]}
elif command == ["tab", "create"]:
    result = {"tab": {"tab_id": "w3:t7"}, "root_pane": {"pane_id": "w3:p9"}}
elif command == ["pane", "split"]:
    result = {"pane": {"pane_id": "w3:p10"}}
elif command == ["agent", "get"]:
    status = {"blocked": "blocked", "startup": "starting"}.get(mode, "idle")
    result = {"agent": {"agent": "pi", "agent_status": status}}
elif command == ["agent", "prompt"]:
    if mode == "wait":
        time.sleep(30)
    if mode == "serial" and args[2] == "first-worker":
        while not pathlib.Path(os.environ["TEST_ALLOW"]).exists():
            time.sleep(0.02)
    if mode == "prompt-error":
        print("agent went away", file=sys.stderr)
        sys.exit(1)
elif command == ["agent", "read"]:
    if mode == "pane-output":
        sys.exit(1)
    result = {"read": {"text": "visible agent transcript"}}
elif command == ["pane", "read"]:
    result = {"read": {"text": "visible pane transcript"}}
elif command == ["pane", "close"]:
    if mode in {"offline", "already-closed"}:
        sys.exit(1)
    if mode == "close-blocked" and not pathlib.Path(os.environ["TEST_ALLOW"]).exists():
        sys.exit(1)
elif command == ["pane", "list"]:
    if mode == "offline":
        sys.exit(1)
    result = {"panes": [{"pane_id": "w3:p9"}] if mode == "close-blocked" else []}
elif command not in [["pane", "run"], ["pane", "rename"], ["agent", "rename"]]:
    sys.exit(2)
print(json.dumps({"result": result}))
""")
        binary.chmod(0o755)
        runner = Path(self.env["PI_LOCAL_RUNNER"])
        original = runner.read_text()
        runner.write_text(original.replace("if mode == \"--check\":", """if mode == "--test-only":
    import subprocess
    print("sandbox verification fixture", flush=True)
    sys.exit(subprocess.run(json.loads(sys.argv[3])).returncode)
if mode == "--check":"""))
        self.env.update(HERDR_BIN=str(binary), PI_HERDR_ENABLED="1", PI_HERDR_WORKSPACE="pi-swarm",
                        HERDR_TEST_CALLS=str(self.calls), HERDR_TEST_MODE="normal")

    def herdr_calls(self):
        return [json.loads(line) for line in self.calls.read_text().splitlines()] if self.calls.exists() else []

    def result_and_log(self, state, key):
        result = self.receipt(state, key)["result"]
        return result, Path(result["logFile"]).read_text()

    def test_interactive_sandboxed_job_and_verification(self):
        key = "visible"
        verify = [sys.executable, "-c", 'print("verification in worktree")']
        self.submit(key, prompt="Show queue visibility.", verifyArgv=verify)
        self.command("once")
        result, log = self.result_and_log("done", key)
        self.assertEqual({k: result[k] for k in ("executionMode", "herdrWorkspace", "herdrTab", "herdrPane",
                                                "herdrAgent", "provider", "model")},
                         {"executionMode": "herdr", "herdrWorkspace": "w3", "herdrTab": "w3:t7",
                          "herdrPane": "w3:p9", "herdrAgent": "visible-worker", "provider": "basalt",
                          "model": "qwen4"})
        self.assertIn("visible agent transcript", log)
        self.assertIn("sandbox verification fixture\nverification in worktree", log)
        calls = self.herdr_calls()
        self.assertEqual(calls[0], ["workspace", "list"])
        self.assertEqual(calls[1], ["tab", "create", "--workspace", "w3", "--cwd", str(self.repo / key),
                                    "--label", key, "--env", f"PI_TASK_ID={key}", "--env",
                                    "PI_LOCAL_PROFILE=basalt", "--env", "PI_ROLE=worker", "--no-focus"])
        self.assertIn(["pane", "rename", "w3:p9", "worker"], calls)
        launch = next(call for call in calls if call[:2] == ["pane", "run"])
        self.assertEqual(launch[2], "w3:p9")
        self.assertEqual(shlex.split(launch[3])[0:2], ["/usr/bin/env", "HERDR_AGENT=pi"])
        self.assertEqual(shlex.split(launch[3])[-2:], [self.env["PI_LOCAL_RUNNER"], "basalt"])
        self.assertIn(["agent", "rename", "w3:p9", "visible-worker"], calls)
        prompt = next(call for call in calls if call[:2] == ["agent", "prompt"])
        self.assertEqual(prompt[2], "visible-worker")
        self.assertIn("Instructions: Show queue visibility.", prompt[3])
        self.assertEqual(prompt[4:], ["--wait", "--until", "idle", "--until", "done"])
        self.assertEqual(calls[-2:], [["agent", "read", "visible-worker", "--source", "recent"],
                                     ["pane", "close", "w3:p9"]])
        self.assertEqual(self.event_list(), [])

    def test_unavailable_herdr_falls_back_without_prompting(self):
        for mode, reason in {
            "missing-binary": f"Herdr executable not found: {self.root / 'absent-herdr'}",
            "offline": "workspace list exited 1",
            "no-workspace": "workspace 'pi-swarm' not found",
            "blocked": "sandboxed Pi did not become ready",
        }.items():
            with self.subTest(mode=mode):
                with patch.dict(self.env, {"HERDR_TEST_MODE": mode}):
                    if mode == "missing-binary":
                        self.env["HERDR_BIN"] = str(self.root / "absent-herdr")
                    self.submit(mode)
                    stderr = self.command("once").stderr
                result, log = self.result_and_log("done", mode)
                self.assertEqual(result["executionMode"], "headless")
                self.assertNotIn("herdrPane", result)
                self.assertIn("falling back to headless runner", log)
                self.assertEqual(result["herdrFallbackReason"], reason)
                message = f"Herdr unavailable ({reason}); falling back to headless runner"
                self.assertIn(message, log)
                self.assertIn(f"[pi_supervisor] {mode}: {message}", stderr)
                self.assertIn([mode, "start", "basalt"], self.event_list())
        calls = self.herdr_calls()
        self.assertFalse(any(call[:2] == ["agent", "prompt"] for call in calls))
        self.assertEqual(calls[-1], ["pane", "close", "w3:p9"])

    def test_wait_timeout_fails_and_closes_only_job_pane(self):
        self.env["HERDR_TEST_MODE"] = "wait"
        self.submit("deadline", timeoutSec=1)
        self.command("once")
        result, _ = self.result_and_log("failed", "deadline")
        self.assertEqual((result["reason"], result["exitCode"]), ("role_stopped", 124))
        self.assertEqual(result["executionMode"], "herdr")
        self.assertEqual(self.herdr_calls()[-1], ["pane", "close", "w3:p9"])
        self.assertEqual(self.event_list(), [])

    def test_cancel_during_prompt_wait_preserves_claim_evidence(self):
        self.env["HERDR_TEST_MODE"] = "wait"
        self.submit("cancel-visible")
        child = self.poller()
        self.wait_for(lambda: any(call[:2] == ["agent", "prompt"] for call in self.herdr_calls()))
        claim = self.receipt("claimed", "cancel-visible")["_claim"]
        self.assertEqual(claim["evidence"]["herdrPane"], "w3:p9")
        self.command("cancel", "cancel-visible", "fixture cancellation")
        child.wait(timeout=5)
        result, _ = self.result_and_log("cancelled", "cancel-visible")
        self.assertEqual((result["reason"], result["detail"]), ("cancelled", "fixture cancellation"))
        row = json.loads(self.run_ledger.read_text())
        self.assertEqual((row["provider"], row["model"], row["costUsd"]),
                         ("basalt", "qwen4", 0.0))
        self.assertEqual(self.herdr_calls()[-1], ["pane", "close", "w3:p9"])
        self.assertEqual(self.event_list(), [])

    def test_cancel_during_startup_records_no_model_or_cost(self):
        self.env["HERDR_TEST_MODE"] = "startup"
        self.submit("cancel-startup")
        child = self.poller()
        self.wait_for(lambda: any(call[:2] == ["agent", "get"] for call in self.herdr_calls()))
        self.command("cancel", "cancel-startup", "fixture cancellation")
        child.wait(timeout=5)
        row = json.loads(self.run_ledger.read_text())
        self.assertEqual((row["status"], row["provider"], row["model"], row["costUsd"]),
                         ("cancelled", "", "", None))
        self.assertFalse(any(call[:2] == ["agent", "prompt"] for call in self.herdr_calls()))

    def test_prompt_failure_never_replays_headless(self):
        self.env["HERDR_TEST_MODE"] = "prompt-error"
        self.submit("prompt-error")
        self.command("once")
        result, log = self.result_and_log("failed", "prompt-error")
        self.assertEqual(result["reason"], "ambiguous_side_effect")
        self.assertEqual(result["executionMode"], "herdr")
        self.assertIn("agent went away", log)
        self.assertEqual(self.event_list(), [])

    def test_live_herdr_worker_with_unlinked_lease_keeps_pane_and_only_slot(self):
        self.env.update(PI_MAX_PARALLEL="1", HERDR_TEST_MODE="serial")
        self.submit("first")
        self.submit("second")
        original = self.poller()
        self.wait_for(lambda: any(call[:3] == ["agent", "prompt", "first-worker"] for call in self.herdr_calls()))
        claim = self.receipt("claimed", "first")["_claim"]
        self.assertEqual(claim["evidence"]["herdrPane"], "w3:p9")
        lease = self.queue / "claimed" / f"{claim['lease']}.lease"
        with lease.open("r+") as old_inode:
            lease.unlink()
            with self.assertRaises(BlockingIOError):
                fcntl.flock(old_inode, fcntl.LOCK_EX | fcntl.LOCK_NB)
            original.kill()
            original.wait(timeout=5)
            refill = self.poller()
            self.assertIn("Active jobs : 1 / 1", self.command("status").stdout)
            time.sleep(0.45)
            calls = self.herdr_calls()
            self.assertNotIn(["pane", "close", "w3:p9"], calls)
            self.assertEqual([c[2] for c in calls if c[:2] == ["agent", "prompt"]], ["first-worker"])
            self.assertTrue((self.queue / "queued" / "second.json").exists())
            self.assertEqual(self.receipt("claimed", "first")["_claim"]["lease"], claim["lease"])
            self.assertFalse(lease.exists())
        self.allow_slow.touch()
        self.assertEqual(refill.wait(timeout=5), 0, refill.stdout.read())
        lifecycle = [c[:3] for c in self.herdr_calls()
                     if c[:2] in (["agent", "prompt"], ["pane", "close"])]
        self.assertEqual(lifecycle, [
            ["agent", "prompt", "first-worker"], ["pane", "close", "w3:p9"],
            ["agent", "prompt", "second-worker"], ["pane", "close", "w3:p9"],
        ])
        for key in ("first", "second"):
            self.assertEqual(self.receipt("done", key)["result"]["executionMode"], "herdr")
        self.assertEqual(self.event_list(), [])

    def test_failed_pane_close_keeps_slot_until_cleanup(self):
        self.env.update(PI_MAX_PARALLEL="1", HERDR_TEST_MODE="close-blocked")
        self.submit("first")
        self.submit("second")
        refill = self.poller()
        self.wait_for(lambda: ["pane", "list"] in self.herdr_calls())
        self.assertTrue((self.queue / "claimed" / "first.json").exists())
        self.assertTrue((self.queue / "queued" / "second.json").exists())
        self.assertEqual(self.event_list(), [])
        self.allow_slow.touch()
        self.assertEqual(refill.wait(timeout=5), 0, refill.stdout.read())
        result = self.receipt("failed", "first")["result"]
        self.assertEqual((result["reason"], result["herdrPane"]), ("ambiguous_side_effect", "w3:p9"))
        self.assertEqual(self.receipt("done", "second")["result"]["executionMode"], "herdr")

    def test_status_does_not_close_stale_pane_and_reap_requires_confirmed_cleanup(self):
        self.command("status")
        for mode in ("normal", "already-closed"):
            with self.subTest(mode=mode):
                key = f"stale-{mode}"
                pane = "w3:p9" if mode == "normal" else "w3:p10"
                path = self.queue / "claimed" / f"{key}.json"
                path.write_text(json.dumps({"id": key, "_claim": {
                    "lease": "a" * 32, "at": "fixture", "evidence": {"herdrPane": pane}}}))
                self.env["HERDR_TEST_MODE"] = mode
                before = self.herdr_calls()
                self.command("status")
                self.assertEqual(self.herdr_calls(), before)
                self.assertTrue(path.exists())
                self.command("once")
                result = self.receipt("failed", key)["result"]
                self.assertEqual((result["reason"], result["herdrPane"]), ("ambiguous_side_effect", pane))
        self.assertEqual(self.herdr_calls(), [["pane", "close", "w3:p9"], ["pane", "close", "w3:p10"],
                                            ["pane", "list"]])
        self.assertEqual(self.event_list(), [])

    def test_verify_failure_and_pane_transcript_fallback(self):
        self.env["HERDR_TEST_MODE"] = "pane-output"
        self.submit("verify-failed", verifyArgv=[sys.executable, "-c", "raise SystemExit(1)"])
        self.command("once")
        result, log = self.result_and_log("failed", "verify-failed")
        self.assertEqual((result["reason"], result["exitCode"]), ("deterministic_test_failure", 65))
        self.assertIn("visible pane transcript", log)
        self.assertEqual(self.event_list(), [])

    def test_verification_uses_only_remaining_build_deadline(self):
        with patch.dict("os.environ", self.env):
            queue = Queue()
        verify = [sys.executable, "-c", "pass"]
        task = dict(repo=str(self.repo), localProfile="basalt", timeoutSec=10, verifyArgv=verify)

        def run_child(*args, stdout=None, **kwargs):
            if stdout is not None:
                stdout.write(f"{self.repo}\n".encode())
            return 0

        for elapsed, expected in ((7, ("done", "success", 0)), (10, ("failed", "role_stopped", 124))):
            with (
                self.subTest(elapsed=elapsed),
                patch.object(queue, "run_child", side_effect=run_child) as child,
                patch.object(queue, "run_herdr", return_value=0),
                patch.object(queue, "save_evidence"),
                patch("supervisor.pi_supervisor.time.monotonic", side_effect=[100, 100 + elapsed]),
            ):
                state, reason, _, rc = queue.execute(task, "visible", "token", 0, BytesIO(), {})
                self.assertEqual((state, reason, rc), expected)
                if elapsed == 10:
                    self.assertEqual(child.call_count, 2)
                else:
                    self.assertEqual(child.call_count, 3)
                    self.assertEqual(child.call_args.args[0][-2:], ["--test-only", json.dumps(verify)])
                    self.assertEqual(child.call_args.kwargs["timeout"], 3)

    def test_split_role_pane_in_same_job_tab(self):
        with patch.dict("os.environ", self.env):
            client = HerdrClient()
            tab = client.create_job_tab(client.find_workspace(), "roles", str(self.repo), {})
            self.assertEqual(tab.add_role_pane(client, "tester", str(self.repo), {"PI_ROLE": "tester"}), "w3:p10")
        self.assertEqual(tab.panes, {"worker": "w3:p9", "tester": "w3:p10"})
        self.assertEqual(self.herdr_calls()[-2:],
                         [["pane", "split", "--pane", "w3:p9", "--direction", "down", "--cwd", str(self.repo),
                           "--env", "PI_ROLE=tester", "--no-focus"], ["pane", "rename", "w3:p10", "tester"]])
