from io import BytesIO
import fcntl
import json
from pathlib import Path
import shlex
import sys
import time
import unittest
from unittest.mock import patch

from supervisor.herdr_runner import JOB_ROLES, HerdrClient, agent_label, parse_verdict
from supervisor.pi_supervisor import ROLE_STOPPED, VERDICT_FAILED, VERDICT_MISSING, Queue

if __package__:
    from .test_supervisor import SupervisorFixture
else:
    from test_supervisor import SupervisorFixture


class HerdrFixture(SupervisorFixture):
    def setUp(self):
        super().setUp()
        self.run_ledger = self.root / "run-ledger.jsonl"
        self.env["PI_RUN_LEDGER_PATH"] = str(self.run_ledger)
        binary = self.root / "herdr"
        self.calls = self.root / "herdr-calls"
        binary.write_text("""#!/usr/bin/env python3
import json, os, pathlib, subprocess, sys, time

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
    splits = [json.loads(line) for line in open(os.environ["HERDR_TEST_CALLS"])]
    count = sum(call[:2] == ["pane", "split"] for call in splits)
    if mode == "split-error" and count == 3:
        sys.exit(1)
    result = {"pane": {"pane_id": f"w3:p{9 + count}"}}
elif command == ["agent", "get"]:
    status = {"blocked": "blocked", "startup": "starting"}.get(mode, "idle")
    calls = [json.loads(line) for line in open(os.environ["HERDR_TEST_CALLS"])]
    prompts = [i for i, call in enumerate(calls) if call[:2] == ["agent", "prompt"]]
    if mode == "early-done" and prompts:
        # Reported done, then back to work for a while.
        status = "done" if len(calls) - prompts[-1] in (2, 6, 7, 8, 9, 10, 11, 12) else "working"
    result = {"agent": {"agent": "pi", "agent_status": status}}
elif command == ["agent", "prompt"]:
    build = pathlib.Path(os.environ.get("HERDR_TEST_BUILD", "/nonexistent"), args[2] + ".py")
    if build.exists():
        subprocess.run([sys.executable, "-B", str(build)], check=True)
    if mode == "judge-wait" and args[2].endswith("-judge"):
        time.sleep(30)
    if mode == "tester-error" and args[2].endswith("-tester"):
        sys.exit(1)
    if mode == "wait":
        time.sleep(30)
    if mode == "serial" and args[2] == "first-lead":
        while not pathlib.Path(os.environ["TEST_ALLOW"]).exists():
            time.sleep(0.02)
    if mode == "prompt-error":
        print("agent went away", file=sys.stderr)
        sys.exit(1)
elif command == ["agent", "read"]:
    while mode == "hold-read" and not pathlib.Path(os.environ["TEST_ALLOW"]).exists():
        time.sleep(0.02)
    if mode == "pane-output":
        sys.exit(1)
    custom = json.loads(os.environ.get("HERDR_TEST_ROLE_OUTPUTS", "{}"))
    role = args[2].rsplit("-", 1)[-1]
    if role in custom:
        text = custom[role]
    else:
        text = "visible agent transcript \x1b[31mfrom " + args[2]
        if role in {"tester", "judge"}:
            text += "\\nVerdict: pass"
    result = {"read": {"text": text}}
elif command == ["pane", "read"]:
    result = {"read": {"text": "visible pane transcript\\nVerdict: pass"}}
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
                        HERDR_TEST_CALLS=str(self.calls), HERDR_TEST_MODE="normal",
                        PI_HERDR_SETTLE_SEC="0.05")

    def herdr_calls(self):
        return [json.loads(line) for line in self.calls.read_text().splitlines()] if self.calls.exists() else []

    def result_and_log(self, state, key):
        result = self.receipt(state, key)["result"]
        return result, Path(result["logFile"]).read_text()


class SupervisorHerdrTest(HerdrFixture, unittest.TestCase):
    def test_interactive_sandboxed_job_and_verification(self):
        key = "visible"
        verify = [sys.executable, "-c", 'print("verification in worktree")']
        self.submit(key, prompt="Show queue visibility.", verifyArgv=verify)
        self.command("once")
        result, log = self.result_and_log("done", key)
        panes = {"lead": "w3:p9", "builder": "w3:p10", "tester": "w3:p11", "judge": "w3:p12"}
        self.assertEqual({k: result[k] for k in ("executionMode", "herdrWorkspace", "herdrTab", "herdrPane",
                                                "herdrAgent", "herdrPanes", "provider", "model",
                                                "roleVerdicts", "detail")},
                         {"executionMode": "herdr", "herdrWorkspace": "w3", "herdrTab": "w3:t7",
                          "herdrPane": "w3:p12", "herdrAgent": "visible-judge", "herdrPanes": panes,
                          "provider": "basalt", "model": "qwen4",
                          "roleVerdicts": {"tester": "pass", "judge": "pass"},
                          "detail": "tester and judge passed"})
        self.assertIn("visible agent transcript", log)
        self.assertIn("sandbox verification fixture\nverification in worktree", log)
        calls = self.herdr_calls()
        worktree = str(self.repo / key)

        def env(role):
            return ["--env", f"PI_TASK_ID={key}", "--env", "PI_LOCAL_PROFILE=basalt",
                    "--env", f"PI_ROLE={role}", "--no-focus"]

        self.assertEqual(calls[0], ["workspace", "list"])
        self.assertEqual([c for c in calls if c[:2] == ["tab", "create"]],
                         [["tab", "create", "--workspace", "w3", "--cwd", worktree, "--label", key, *env("lead")]])
        self.assertEqual([c for c in calls if c[:2] == ["pane", "split"]], [
            ["pane", "split", "--pane", panes[anchor], "--direction", direction, "--cwd", worktree, *env(role)]
            for role, anchor, direction in (("builder", "lead", "right"), ("tester", "lead", "down"),
                                            ("judge", "builder", "down"))])
        self.assertEqual([c[2:] for c in calls if c[:2] == ["pane", "rename"]],
                         [[pane, f"job-{role}"] for role, pane in panes.items()])
        runner = self.env["PI_LOCAL_RUNNER"]
        launches = {c[2]: shlex.split(c[3]) for c in calls if c[:2] == ["pane", "run"]}
        self.assertEqual({pane: argv[argv.index(runner) + 1:] for pane, argv in launches.items()},
                         {"w3:p9": ["basalt", "--lead-strict"], "w3:p10": ["basalt"],
                          "w3:p11": ["basalt"], "w3:p12": ["basalt", "--lead-strict"]})
        self.assertTrue(all(argv[:2] == ["/usr/bin/env", "HERDR_AGENT=pi"] for argv in launches.values()))
        prompts = [c for c in calls if c[:2] == ["agent", "prompt"]]
        self.assertEqual([c[2] for c in prompts], [f"visible-{role}" for role in panes])
        for call, role in zip(prompts, panes):
            self.assertTrue(call[3].startswith(f"You are the {role} "))
            self.assertIn("Instructions: Show queue visibility.", call[3])
            self.assertIn("never fail the work only because it is uncommitted", call[3])
            self.assertEqual(call[4:], ["--wait", "--until", "idle", "--until", "done"])
        self.assertNotIn("Terminal output from", prompts[0][3])
        for name in ("lead", "builder", "tester"):
            self.assertIn(f"Terminal output from the {name} ", prompts[3][3])
            self.assertIn(f"from visible-{name}", prompts[3][3])
        self.assertNotIn("\x1b", prompts[3][3])
        kinds = [c[:2] for c in calls]
        last_start = max(i for i, kind in enumerate(kinds) if kind == ["agent", "rename"])
        self.assertLess(last_start, kinds.index(["agent", "prompt"]))
        self.assertEqual(calls[-4:], [["pane", "close", pane] for pane in panes.values()])
        record = json.loads((self.root / "logs/work-trail.jsonl").read_text())
        self.assertEqual(record["verification"], "passed")
        self.assertEqual(record["decisions"][-1]["chose"], "visible Herdr panes")
        self.assertEqual([step["exit"] for step in record["commands"]], [0] * 7)
        for step, role in zip(record["commands"][2:6], panes):
            self.assertIn(f"herdr agent prompt visible-{role}", step["run"])
        self.assertIn("--test-only", record["commands"][6]["run"])
        self.assertIn("Herdr only reports", " ".join(record["uncertainty"]))
        self.assertNotIn("not independently reviewed", record["uncertainty"])
        self.assertEqual(record["evidence"]["roleVerdicts"], {"tester": "pass", "judge": "pass"})
        run_row = json.loads(self.run_ledger.read_text())
        self.assertEqual((run_row["status"], run_row["quality"], run_row["reason"]),
                         ("done", "passed", "success"))
        self.assertEqual(self.event_list(), [])

    def test_next_role_waits_for_an_agent_that_goes_back_to_work(self):
        self.env.update(HERDR_TEST_MODE="early-done", PI_HERDR_SETTLE_SEC="0.4")
        self.submit("early")
        self.command("once")
        self.result_and_log("done", "early")
        kinds = [c[:2] for c in self.herdr_calls()]
        first = kinds.index(["agent", "prompt"])
        read = kinds.index(["agent", "read"])
        # One "done", four "working", then a full quiet period before the pane is read.
        self.assertGreaterEqual(kinds[first:read].count(["agent", "get"]), 8)

    def test_partial_tab_falls_back_and_closes_created_panes(self):
        self.env["HERDR_TEST_MODE"] = "split-error"
        self.submit("partial")
        self.command("once")
        result, _ = self.result_and_log("needs_review", "partial")
        self.assertEqual(result["executionMode"], "headless")
        self.assertNotIn("herdrPanes", result)
        calls = self.herdr_calls()
        self.assertFalse(any(c[:2] == ["agent", "prompt"] for c in calls))
        self.assertEqual([c[2] for c in calls if c[:2] == ["pane", "close"]], ["w3:p9", "w3:p10", "w3:p11"])

    def test_failed_role_stops_the_job_and_closes_all_panes(self):
        self.env["HERDR_TEST_MODE"] = "tester-error"
        self.submit("stop")
        self.command("once")
        result, _ = self.result_and_log("failed", "stop")
        self.assertEqual((result["reason"], result["herdrAgent"]), ("ambiguous_side_effect", "stop-tester"))
        calls = self.herdr_calls()
        self.assertEqual([c[2] for c in calls if c[:2] == ["agent", "prompt"]],
                         ["stop-lead", "stop-builder", "stop-tester"])
        self.assertEqual(len([c for c in calls if c[:2] == ["pane", "close"]]), 4)
        self.assertEqual(self.event_list(), [])

    def test_job_deadline_is_shared_by_all_roles(self):
        self.env["HERDR_TEST_MODE"] = "judge-wait"
        self.submit("slow-judge", timeoutSec=8)
        started = time.monotonic()
        self.command("once")
        self.assertLess(time.monotonic() - started, 14)
        result, _ = self.result_and_log("failed", "slow-judge")
        self.assertEqual((result["reason"], result["exitCode"], result["herdrAgent"]),
                         ("role_stopped", 124, "slow-judge-judge"))

    def test_job_deadline_stops_pane_startup_without_fallback(self):
        self.env["HERDR_TEST_MODE"] = "startup"
        self.submit("slow-start", timeoutSec=2)
        started = time.monotonic()
        self.command("once")
        self.assertLess(time.monotonic() - started, 30)
        result, _ = self.result_and_log("failed", "slow-start")
        self.assertEqual((result["reason"], result["exitCode"], result["model"]), ("role_stopped", 124, ""))
        calls = self.herdr_calls()
        self.assertEqual(len([c for c in calls if c[:2] == ["pane", "run"]]), 1)
        self.assertFalse(any(c[:2] in (["pane", "split"], ["agent", "prompt"]) for c in calls))
        self.assertEqual(calls[-1], ["pane", "close", "w3:p9"])
        self.assertEqual((result["executionMode"], result["herdrPane"]), ("herdr", "w3:p9"))
        morning = self.command("morning").stdout
        self.assertIn("chose visible Herdr panes, not the headless runner: Herdr was available; "
                      "the job deadline passed during pane startup, before any prompt", morning)

    def test_long_task_ids_keep_distinct_valid_agent_labels(self):
        labels = [agent_label(key, role[0]) for key in ("a" * 40, "a" * 39 + "b", "1-numeric")
                  for role in JOB_ROLES]
        self.assertEqual(len(set(labels)), len(labels))
        for label in labels:
            self.assertRegex(label, r"^[a-z][a-z0-9_-]{0,31}$")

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
                result, log = self.result_and_log("needs_review", mode)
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
        self.submit("deadline", timeoutSec=4)
        self.command("once")
        result, _ = self.result_and_log("failed", "deadline")
        self.assertEqual((result["reason"], result["exitCode"]), ("role_stopped", 124))
        self.assertEqual(result["executionMode"], "herdr")
        self.assertEqual([c[2] for c in self.herdr_calls() if c[:2] == ["pane", "close"]],
                         ["w3:p9", "w3:p10", "w3:p11", "w3:p12"])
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
        self.assertEqual([c[2] for c in self.herdr_calls() if c[:2] == ["pane", "close"]],
                         ["w3:p9", "w3:p10", "w3:p11", "w3:p12"])
        record = json.loads((self.root / "logs/work-trail.jsonl").read_text())
        self.assertIn("herdr agent prompt", record["commands"][-1]["run"])
        self.assertIsNone(record["commands"][-1]["exit"])
        self.assertEqual(self.event_list(), [])

    def test_cancel_between_roles_still_attributes_the_model(self):
        self.env["HERDR_TEST_MODE"] = "hold-read"
        self.submit("cancel-between")
        child = self.poller()
        self.wait_for(lambda: any(call[:2] == ["agent", "read"] for call in self.herdr_calls()))
        self.command("cancel", "cancel-between", "fixture cancellation")
        self.allow_slow.touch()
        child.wait(timeout=5)
        row = json.loads(self.run_ledger.read_text())
        self.assertEqual((row["status"], row["provider"], row["model"]), ("cancelled", "basalt", "qwen4"))
        calls = self.herdr_calls()
        self.assertEqual([c[2] for c in calls if c[:2] == ["agent", "prompt"]], ["cancel-between-lead"])
        self.assertEqual(len([c for c in calls if c[:2] == ["pane", "close"]]), 4)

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
        record = json.loads((self.root / "logs/work-trail.jsonl").read_text())
        self.assertEqual(record["evidence"]["herdrPanes"], {"lead": "w3:p9"})
        self.assertIn("cancelled during pane startup", record["decisions"][-1]["why"])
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
        self.wait_for(lambda: any(call[:3] == ["agent", "prompt", "first-lead"] for call in self.herdr_calls()))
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
            self.assertEqual([c[2] for c in calls if c[:2] == ["agent", "prompt"]], ["first-lead"])
            self.assertTrue((self.queue / "queued" / "second.json").exists())
            self.assertEqual(self.receipt("claimed", "first")["_claim"]["lease"], claim["lease"])
            self.assertFalse(lease.exists())
        self.allow_slow.touch()
        self.assertEqual(refill.wait(timeout=5), 0, refill.stdout.read())
        lifecycle = [c[2].split("-")[0] if c[1] == "prompt" else "close" for c in self.herdr_calls()
                     if c[:2] in (["agent", "prompt"], ["pane", "close"])]
        self.assertEqual(lifecycle, (["first"] * 4 + ["close"] * 4)[:8] + ["second"] * 4 + ["close"] * 4)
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
        self.assertEqual((result["reason"], result["herdrPane"]), ("ambiguous_side_effect", "w3:p12"))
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

    def test_dead_job_releases_its_slot_when_herdr_never_answers(self):
        self.command("status")
        self.env.update(PI_MAX_PARALLEL="1", HERDR_BIN=str(self.root / "absent-herdr"))
        path = self.queue / "claimed" / "dead.json"
        claim = {"lease": "a" * 32, "at": "fixture", "evidence": {"herdrPane": "w3:p9"}}
        path.write_text(json.dumps({"id": "dead", "_claim": claim}))
        self.submit("waiting")
        refill = self.poller()
        self.wait_for(lambda: "herdrUnreachableSince" in path.read_text())
        time.sleep(0.5)
        self.assertTrue(path.exists())  # a short outage keeps the claim
        with (self.queue / ".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            task = json.loads(path.read_text())
            task["_claim"]["herdrUnreachableSince"] -= 60
            path.write_text(json.dumps(task))
        self.assertEqual(refill.wait(timeout=10), 0)
        result = self.receipt("failed", "dead")["result"]
        self.assertEqual((result["reason"], result["orphanPanes"]), ("ambiguous_side_effect", ["w3:p9"]))
        self.receipt("needs_review", "waiting")

    def test_reaping_a_stale_job_closes_every_role_pane(self):
        self.command("status")
        panes = {"lead": "w3:p9", "builder": "w3:p10", "tester": "w3:p11", "judge": "w3:p12"}
        path = self.queue / "claimed" / "stale-roles.json"
        path.write_text(json.dumps({"id": "stale-roles", "_claim": {
            "lease": "a" * 32, "at": "fixture", "evidence": {"herdrPane": "w3:p10", "herdrPanes": panes}}}))
        self.command("once")
        self.receipt("failed", "stale-roles")
        self.assertEqual(self.herdr_calls(), [["pane", "close", pane] for pane in panes.values()])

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

        for elapsed, expected in ((7, ("needs_review", "not_reviewed", 0)), (10, ("failed", "role_stopped", 124))):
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

    def test_verification_past_its_deadline_is_recorded_as_timed_out(self):
        with patch.dict("os.environ", self.env):
            queue = Queue()
        task = dict(repo=str(self.repo), localProfile="basalt", timeoutSec=10,
                    verifyArgv=[sys.executable, "-c", "pass"])

        # The supervisor deadline returns 124; the runner's own test ceiling returns ROLE_STOPPED.
        for code in (124, ROLE_STOPPED):
            def run_child(args, *rest, stdout=None, **kwargs):
                if stdout is not None:
                    stdout.write(f"{self.repo}\n".encode())
                return code if "--test-only" in args else 0

            evidence = {}
            with (
                self.subTest(code=code),
                patch.object(queue, "run_child", side_effect=run_child),
                patch.object(queue, "run_herdr", return_value=0),
                patch.object(queue, "save_evidence"),
            ):
                state, reason, _, rc = queue.execute(task, "visible", "token", 0, BytesIO(), evidence)
                self.assertEqual((state, reason, rc), ("failed", "role_stopped", code))
                self.assertEqual(evidence["verification"], "timed out")
                self.assertEqual(evidence["commands"][-1]["exit"], code)

    def test_split_role_pane_in_same_job_tab(self):
        with patch.dict("os.environ", self.env):
            client = HerdrClient()
            tab = client.create_job_tab(client.find_workspace(), "roles", str(self.repo), {})
            self.assertEqual(tab.add_role_pane(client, "tester", str(self.repo), {"PI_ROLE": "tester"}), "w3:p10")
        self.assertEqual(tab.panes, {"worker": "w3:p9", "tester": "w3:p10"})
        self.assertEqual(self.herdr_calls()[-2:],
                         [["pane", "split", "--pane", "w3:p9", "--direction", "down", "--cwd", str(self.repo),
                           "--env", "PI_ROLE=tester", "--no-focus"], ["pane", "rename", "w3:p10", "tester"]])

    def test_parse_verdict_handles_markdown_ansi_and_rejects_prompt_echo(self):
        cases = [
            ("### Verdict: fail. One acceptance criterion (the commit) is unmet.", "fail"),
            ("Verdict: pass", "pass"),
            ("Verdict: fail", "fail"),
            ("VERDICT: PASS", "pass"),
            ("Verdict: Passed", "pass"),
            ("Verdict: Failed", "fail"),
            ("**Verdict:** pass", "pass"),
            ("**Verdict: FAIL**", "fail"),
            ("- Verdict: fail (commit missing)", "fail"),
            ("\x1b[31mVerdict: fail\x1b[0m", "fail"),
            ("Verdict: fail. Tests did not pass.", "fail"),
            ("Verdict: pass\nWait, missing commit.\nVerdict: fail", "fail"),
            ("Verdict: pass\nVerdict: maybe", "unparseable"),
            ("Verdict: maybe", "unparseable"),
            ("Verdict: not pass", "unparseable"),
            ("Verdict:", "unparseable"),
            ("", "missing"),
            ("All tests ran and passed.", "missing"),
            ("end with a final line: Verdict: pass or Verdict: fail.", "missing"),
            ("Verdict: pass or fail", "missing"),
            ("Verdict: pass/fail", "missing"),
            ("Verdict: pass | fail", "missing"),
            ("| Verdict: pass", "missing"),
            ("**Verdict**: pass or **Verdict**: fail", "missing"),
            ("**Verdict:** pass / **Verdict:** fail", "missing"),
            ("Check 1 output:\nVerdict: pass\nThe second acceptance check failed.", "unparseable"),
            ("Verdict: pass\nThe commit is missing.", "unparseable"),
            ("Verdict: pass\nThe second check failed.\nVerdict: pass", "pass"),
            ("Verdict: pass (12 passed,\n0 failed)\n> \nbasalt/qwen4  14%", "pass"),
            ("Verdict: pass\n\n/workspace (pi/route-05-record-every-failure)\n", "pass"),
            ("Verdict: pass\nThe check failed.\n/workspace (pi/some-job)\n", "unparseable"),
            ("Verdict: fail\n/workspace (pi/some-job)\n", "fail"),
        ]
        for text, expected in cases:
            with self.subTest(text=text):
                self.assertEqual(parse_verdict(text), expected)

    def test_canary_tester_and_judge_fail_marks_job_failed(self):
        # Reproduces Legion job canary-20261228-142959: builder wrote file without committing,
        # tester and judge both ended with Verdict: fail.
        self.env["HERDR_TEST_ROLE_OUTPUTS"] = json.dumps({
            "lead": "Plan: write the file and commit it.",
            "builder": "Wrote the file.",
            "tester": "File exists, but no git commit was made.\nVerdict: fail",
            "judge": "Checked git status and git log.\n### Verdict: fail. One acceptance criterion (the commit) is unmet.",
        })
        key = "canary-20261228-142959"
        self.submit(key, prompt="Write file and commit.")
        self.command("once")
        self.assertFalse((self.queue / "done" / f"{key}.json").exists())
        result, log = self.result_and_log("failed", key)
        self.assertEqual((result["status"], result["reason"], result["exitCode"]),
                         ("failed", "role_verdict_failed", VERDICT_FAILED))
        self.assertEqual(result["roleVerdicts"], {"tester": "fail", "judge": "fail"})
        self.assertIn("tester=fail, judge=fail", result["detail"])
        self.assertNotIn("build handoff only", result["detail"])
        self.assertIn("=== tester ===", log)
        self.assertIn("=== judge ===", log)
        row = json.loads(self.run_ledger.read_text())
        self.assertEqual((row["status"], row["quality"], row["reason"]),
                         ("failed", "failed", "role_verdict_failed"))
        record = json.loads((self.root / "logs/work-trail.jsonl").read_text())
        self.assertEqual((record["outcome"]["status"], record["outcome"]["reason"]),
                         ("failed", "role_verdict_failed"))
        self.assertEqual(record["evidence"]["roleVerdicts"], {"tester": "fail", "judge": "fail"})
        self.assertNotIn("not independently reviewed", record["uncertainty"])
        morning = self.command("morning").stdout
        self.assertIn("verdicts: tester=fail, judge=fail", morning)

    def test_single_role_fail_fails_job(self):
        cases = [
            ("tester-fail", {"tester": "Verdict: fail", "judge": "Verdict: pass"},
             {"tester": "fail", "judge": "pass"}),
            ("judge-fail", {"tester": "Verdict: pass", "judge": "### Verdict: fail. Missing edge case."},
             {"tester": "pass", "judge": "fail"}),
        ]
        for key, outputs, expected_verdicts in cases:
            with self.subTest(key=key):
                with patch.dict(self.env, {"HERDR_TEST_ROLE_OUTPUTS": json.dumps(outputs)}):
                    self.submit(key)
                    self.command("once")
                result, _ = self.result_and_log("failed", key)
                self.assertEqual((result["reason"], result["exitCode"], result["roleVerdicts"]),
                                 ("role_verdict_failed", VERDICT_FAILED, expected_verdicts))
                rows = [json.loads(line) for line in self.run_ledger.read_text().splitlines()]
                self.assertEqual((rows[-1]["status"], rows[-1]["quality"]), ("failed", "failed"))

    def test_missing_or_unparseable_verdict_fails_job(self):
        cases = [
            ("tester-missing", {"tester": "Ran tests; Verdict: pass or fail", "judge": "Verdict: pass"},
             {"tester": "missing", "judge": "pass"}),
            ("judge-missing", {"tester": "Verdict: pass", "judge": "Echoed prompt:\n| Verdict: pass\nDone."},
             {"tester": "pass", "judge": "missing"}),
            ("judge-unparseable", {"tester": "Verdict: pass", "judge": "Verdict: maybe"},
             {"tester": "pass", "judge": "unparseable"}),
            ("tester-unparseable", {"tester": "Verdict: partial", "judge": "Verdict: pass"},
             {"tester": "unparseable", "judge": "pass"}),
        ]
        for key, outputs, expected_verdicts in cases:
            with self.subTest(key=key):
                with patch.dict(self.env, {"HERDR_TEST_ROLE_OUTPUTS": json.dumps(outputs)}):
                    self.submit(key)
                    self.command("once")
                result, _ = self.result_and_log("failed", key)
                self.assertEqual((result["reason"], result["exitCode"], result["roleVerdicts"]),
                                 ("role_verdict_missing", VERDICT_MISSING, expected_verdicts))
                rows = [json.loads(line) for line in self.run_ledger.read_text().splitlines()]
                self.assertEqual((rows[-1]["status"], rows[-1]["quality"], rows[-1]["reason"]),
                                 ("failed", "failed", "role_verdict_missing"))

    def test_earlier_pass_does_not_hide_a_later_failure(self):
        self.env["HERDR_TEST_ROLE_OUTPUTS"] = json.dumps({
            "tester": "Verdict: pass\nThe second acceptance check failed.",
            "judge": "Verdict: pass",
        })
        self.submit("late-failure")
        self.command("once")
        result, _ = self.result_and_log("failed", "late-failure")
        self.assertEqual(result["reason"], "role_verdict_missing")

    def test_verdict_failure_skips_post_herdr_verification(self):
        self.env["HERDR_TEST_ROLE_OUTPUTS"] = json.dumps({
            "tester": "Verdict: pass",
            "judge": "Verdict: fail",
        })
        self.submit("skip-verify", verifyArgv=[sys.executable, "-c", 'print("should not run")'])
        self.command("once")
        result, log = self.result_and_log("failed", "skip-verify")
        self.assertEqual(result["reason"], "role_verdict_failed")
        self.assertEqual(result["verification"], "not run")
        self.assertNotIn("should not run", log)
