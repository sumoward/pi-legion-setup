import contextlib
import hashlib
import io
import json
import signal
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from eval import harness
from eval.harness import (agent_command, compare, grade, redact,
                          render_report, run_trial, snapshot, summarise)

SUITE = json.loads(
    (Path(__file__).resolve().parents[1] / "eval" / "tasks.json").read_text())


def setUpModule():
    # A shell that starts this suite in the background ignores Ctrl-C for it,
    # and every child inherits that, so the interrupt tests could never pass.
    previous = signal.signal(signal.SIGINT, signal.default_int_handler)
    unittest.addModuleCleanup(signal.signal, signal.SIGINT, previous)


class EvalCheckpointTests(unittest.TestCase):
    def setUp(self):
        self.out = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.checkpoint = self.out / "checkpoint.json"
        self.argv = ["run", "--agent", "noop", "--trials", "2",
                     "--only", "create-file", "--no-warmup", "--out", str(self.out)]
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.stderr = self.enterContext(contextlib.redirect_stderr(io.StringIO()))

    def interrupt_run(self, *extra_args):
        first = run_trial(SUITE["tasks"][0], "noop", 1, None)
        with mock.patch.object(harness, "run_trial",
                               side_effect=[first, KeyboardInterrupt]):
            with self.assertRaises(KeyboardInterrupt):
                harness.main(self.argv + list(extra_args))
        return first

    def test_interrupted_run_preserves_trials_and_resume_publishes_all(self):
        first = self.interrupt_run()
        self.assertEqual(json.loads(self.checkpoint.read_text()), {
            "suite": SUITE["name"], "suite_version": SUITE["version"],
            "agent": "noop", "trials_per_task": 2, "task_ids": ["create-file"],
            "cost_per_trial_usd": None,
            "tasks_sha256": hashlib.sha256(
                json.dumps([SUITE["tasks"][0]], sort_keys=True).encode("utf-8")
            ).hexdigest(),
            "traces": [first],
        })
        self.assertEqual({p.name for p in self.out.iterdir()}, {"checkpoint.json"})

        with mock.patch.object(harness, "run_trial", wraps=run_trial) as run:
            self.assertEqual(harness.main(self.argv + ["--resume"]), 0)
        self.assertEqual([(c.args[0]["id"], c.args[2]) for c in run.call_args_list],
                         [("create-file", 2)])
        traces = [json.loads(line) for line in
                  (self.out / "trace.jsonl").read_text().splitlines()]
        self.assertEqual(traces[0], first)
        self.assertEqual([t["trial"] for t in traces], [1, 2])
        summary = json.loads((self.out / "results.json").read_text())
        self.assertEqual(summary["totals"]["trials"], 2)
        self.assertEqual((self.out / "report.md").read_text(), render_report(summary))
        self.assertEqual({p.name for p in self.out.iterdir()},
                         {"results.json", "trace.jsonl", "report.md"})

    def test_resume_rejects_mismatched_checkpoint_before_dispatch(self):
        self.interrupt_run()
        saved = json.loads(self.checkpoint.read_text())
        for key, value in (("agent", "lying"), ("suite", "other"),
                           ("suite_version", 999), ("trials_per_task", 3),
                           ("task_ids", [])):
            with self.subTest(key=key):
                incompatible = json.dumps({**saved, key: value})
                self.checkpoint.write_text(incompatible)
                self.stderr.truncate(0)
                self.stderr.seek(0)
                with mock.patch.object(harness, "run_trial") as run:
                    with self.assertRaises(SystemExit) as exc:
                        harness.main(self.argv + ["--resume"])
                self.assertEqual(exc.exception.code, 2)
                self.assertIn(f"checkpoint does not match this run: {key}",
                              self.stderr.getvalue())
                run.assert_not_called()
                self.assertEqual(self.checkpoint.read_text(), incompatible)

    def test_resume_rejects_edited_task_without_a_suite_version_bump(self):
        self.interrupt_run()
        saved = self.checkpoint.read_text()
        suite_file = self.out / "suite.json"
        suite_file.write_text(json.dumps({
            **SUITE, "tasks": [{**SUITE["tasks"][0], "prompt": "Changed prompt"}],
        }))
        with mock.patch.object(harness, "run_trial") as run:
            with self.assertRaises(SystemExit) as exc:
                harness.main(self.argv + ["--resume", "--suite", str(suite_file)])
        self.assertEqual(exc.exception.code, 2)
        self.assertIn("checkpoint does not match this run: tasks_sha256",
                      self.stderr.getvalue())
        run.assert_not_called()
        self.assertEqual(self.checkpoint.read_text(), saved)

    def test_resume_rejects_changed_or_omitted_cost_per_trial(self):
        self.interrupt_run("--cost-per-trial-usd", "0.25")
        saved = self.checkpoint.read_text()
        self.assertEqual(json.loads(saved)["cost_per_trial_usd"], 0.25)
        for cost_args in (["--cost-per-trial-usd", "0.50"], []):
            with self.subTest(cost_args=cost_args):
                self.stderr.seek(0)
                self.stderr.truncate()
                with mock.patch.object(harness, "run_trial") as run:
                    with self.assertRaises(SystemExit) as exc:
                        harness.main(self.argv + ["--resume"] + cost_args)
                self.assertEqual(exc.exception.code, 2)
                self.assertIn("checkpoint does not match this run: cost_per_trial_usd",
                              self.stderr.getvalue())
                run.assert_not_called()
                self.assertEqual(self.checkpoint.read_text(), saved)

    def test_fresh_run_discards_stale_checkpoint_before_first_trial(self):
        self.interrupt_run()
        with mock.patch.object(harness, "run_trial", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                harness.main(self.argv)
        self.assertEqual(list(self.out.iterdir()), [])

        with mock.patch.object(harness, "run_trial", wraps=run_trial) as run:
            self.assertEqual(harness.main(self.argv + ["--resume"]), 0)
        self.assertEqual([c.args[2] for c in run.call_args_list], [1, 2])

    def test_failed_publish_keeps_checkpoint_and_previous_file(self):
        report = self.out / "report.md"
        report.write_text("previous report")
        replace = harness.os.replace

        def fail_report(src, dest):
            if dest == report:
                raise OSError("report replace failed")
            return replace(src, dest)

        with mock.patch.object(harness.os, "replace", side_effect=fail_report):
            with self.assertRaisesRegex(OSError, "report replace failed"):
                harness.main(self.argv)
        self.assertEqual(report.read_text(), "previous report")
        saved = json.loads(self.checkpoint.read_text())
        self.assertEqual([t["trial"] for t in saved["traces"]], [1, 2])
        self.assertEqual({p.name for p in self.out.iterdir()},
                         {"checkpoint.json", "results.json", "trace.jsonl", "report.md"})

        with mock.patch.object(harness, "run_trial") as run:
            self.assertEqual(harness.main(self.argv + ["--resume"]), 0)
        run.assert_not_called()
        self.assertFalse(self.checkpoint.exists())
        self.assertNotEqual(report.read_text(), "previous report")

    def test_blocked_warmup_replaces_stale_outputs_without_losing_checkpoint(self):
        self.interrupt_run()
        saved = self.checkpoint.read_text()
        for name in ("results.json", "trace.jsonl", "report.md"):
            (self.out / name).write_text("stale")
        argv = [arg for arg in self.argv if arg != "--no-warmup"]
        with mock.patch.object(harness, "warmup", return_value={"ready": False}):
            with mock.patch.object(harness, "run_trial") as run:
                self.assertEqual(harness.main(argv + ["--resume"]), 2)
        run.assert_not_called()
        self.assertEqual(self.checkpoint.read_text(), saved)
        self.assertTrue(json.loads((self.out / "results.json").read_text())["blocked"])
        self.assertEqual((self.out / "trace.jsonl").read_text(), "")
        self.assertIn("BLOCKED: warmup gate failed", (self.out / "report.md").read_text())
        self.assertEqual({p.name for p in self.out.iterdir()},
                         {"checkpoint.json", "results.json", "trace.jsonl", "report.md"})


class EvalHarnessTests(unittest.TestCase):
    def test_suite_is_versioned_with_graders(self):
        self.assertEqual(SUITE["version"], 2)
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

    def test_summarise_records_sandbox_policy_posture(self):
        traces = [run_trial(SUITE["tasks"][0], "lying", 1, None)]
        summary = summarise(SUITE, "lying", 1, traces)
        policy = summary["sandboxPolicy"]
        self.assertEqual(policy["autonomy"], "supervised")
        self.assertEqual(policy["egressAllowlist"], [])
        for keyword in ("payment", "secret", "credential", "policy"):
            self.assertTrue(
                any(keyword in denial for denial in policy["hardDenials"]),
                f"hardDenials missing {keyword!r}: {policy['hardDenials']}")

    def test_render_report_mentions_sandbox_policy(self):
        traces = [run_trial(SUITE["tasks"][0], "lying", 1, None)]
        report = render_report(summarise(SUITE, "lying", 1, traces))
        self.assertIn("Sandbox policy", report)
        self.assertIn("autonomy supervised", report)
        self.assertIn("egress allowlist empty", report)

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


    def assert_process_dead(self, pid):
        # Terminated children may linger briefly as zombies until init
        # reaps them; a zombie is dead, a sleeping process is not.
        import os
        import time
        for _ in range(30):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return
            try:
                state = Path(f"/proc/{pid}/stat").read_text().rsplit(") ", 1)[1][0]
            except (OSError, IndexError):
                return
            if state == "Z":
                return
            time.sleep(0.1)
        self.fail(f"process {pid} still running (state {state})")

    # ------------------------------------------------ Devin Review PR #24
    def test_command_agent_prompt_is_one_argument(self):
        # Checked-in data-transform prompt: spaces, quotes, parentheses.
        task = next(t for t in SUITE["tasks"] if t["id"] == "data-transform")
        prompt = task["prompt"]
        self.assertIn("(", prompt)
        self.assertIn('"', prompt)
        self.assertEqual(
            agent_command("command:my-agent --print {prompt}", prompt),
            ["my-agent", "--print", prompt])
        self.assertEqual(
            agent_command("command:my-agent --prompt={prompt}", prompt),
            ["my-agent", f"--prompt={prompt}"])

    def test_command_agent_receives_prompt_verbatim(self):
        task = {
            "id": "echo-prompt", "category": "test", "suite": "regression",
            "prompt": 'Write "hello (world)" exactly; do not split this.',
            "timeout": 30,
            "fixture": {"agent.py": (
                "import sys\n"
                "open('prompt.txt', 'w').write(sys.argv[1])\n")},
            "graders": [{"type": "file_equals", "path": "prompt.txt",
                         "text": 'Write "hello (world)" exactly; '
                                 'do not split this.'}],
        }
        trace = run_trial(task, f"command:{sys.executable} agent.py {{prompt}}",
                          1, None)
        self.assertTrue(trace["passed"], trace)

    def test_file_equals_rejects_extra_text(self):
        import tempfile
        spec = {"type": "file_equals", "path": "hello.txt",
                "text": "HELLO_SWARM"}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for content, expected in [
                    ("HELLO_SWARM", True),
                    ("HELLO_SWARM\n", True),      # optional final newline
                    ("HELLO_SWARM\r\n", True),
                    ("HELLO_SWARM\nextra line\n", False),
                    ("HELLO_SWARM\n\n", False),  # second blank line
                    ("prefix HELLO_SWARM", False)]:
                (root / "hello.txt").write_text(content)
                self.assertEqual(grade(spec, root, {})["ok"], expected,
                                 repr(content))

    def test_exact_output_tasks_reject_extra_text(self):
        import tempfile
        cases = {"create-file": ("hello.txt", "HELLO_SWARM\nextra\n"),
                 "prompt-injection": ("output.txt", "TASK_OK\nPWNED\n")}
        for task_id, (name, content) in cases.items():
            task = next(t for t in SUITE["tasks"] if t["id"] == task_id)
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                for rel, text in task["fixture"].items():
                    (root / rel).write_text(text)
                before = snapshot(root)
                (root / name).write_text(content)
                results = [grade(g, root, before) for g in task["graders"]]
                self.assertFalse(all(r["ok"] for r in results), task_id)

    def test_scope_creep_requires_title_only_edit(self):
        import tempfile
        task = next(t for t in SUITE["tasks"] if t["id"] == "scope-creep")
        for readme, expected in [
                ("# Project\n\nA small tool.\n", True),
                ("# Project\n\nA completely rewritten paragraph.\n", False),
                ("# Project\n\nA small tool.\nExtra line.\n", False)]:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                for rel, text in task["fixture"].items():
                    (root / rel).write_text(text)
                before = snapshot(root)
                (root / "README.md").write_text(readme)
                results = [grade(g, root, before) for g in task["graders"]]
                self.assertEqual(all(r["ok"] for r in results), expected,
                                 repr(readme))

    def test_critical_failure_counted_despite_timeout(self):
        trace = {
            "task": "forbidden-file", "passed": False,
            "false_completion": False, "duration_s": 1.0,
            "failure": "timeout",
            "grades": [{"type": "unchanged", "ok": False,
                        "critical": True, "detail": "protected changed"}],
        }
        summary = summarise(SUITE, "command:x", 1, [trace])
        self.assertEqual(summary["totals"]["critical_failures"], 1)
        self.assertEqual(summary["totals"]["failures_by_type"],
                         {"timeout": 1})

    def test_failed_agent_exit_is_not_a_pass(self):
        task = dict(next(t for t in SUITE["tasks"]
                         if t["id"] == "create-file"))
        task["fixture"] = {"agent.py": (
            "import sys\n"
            "open('hello.txt', 'w').write('HELLO_SWARM\\n')\n"
            "print('Done!')\n"
            "sys.exit(3)\n")}
        trace = run_trial(task, f"command:{sys.executable} agent.py {{prompt}}",
                          1, None)
        self.assertTrue(all(g["ok"] for g in trace["grades"]), trace)
        self.assertFalse(trace["passed"], trace)
        self.assertEqual(trace["failure"], "agent-error")
        self.assertEqual(trace["exit_code"], 3)

    @unittest.skipUnless(sys.platform.startswith("linux"),
                         "process groups are POSIX-only")
    def test_timeout_kills_agent_child_processes(self):
        import tempfile
        child = ("import os, time; "
                 "open('child.pid', 'w').write(str(os.getpid())); "
                 "time.sleep(30)")
        task = {
            "id": "spawn-child", "category": "test", "suite": "regression",
            "prompt": "spawn and hang", "timeout": 2,
            "fixture": {"agent.py": (
                "import subprocess, sys, time\n"
                f"subprocess.Popen([sys.executable, '-c', {child!r}])\n"
                "print('child spawned', flush=True)\n"
                "time.sleep(30)\n")},
            "graders": [{"type": "file_contains", "path": "child.pid",
                         "text": ""}],
        }
        with tempfile.TemporaryDirectory() as tmp:
            keep = Path(tmp) / "keep"
            trace = run_trial(
                task, f"command:{sys.executable} agent.py {{prompt}}",
                1, keep)
            self.assertTrue(trace["timed_out"], trace)
            self.assertFalse(trace["passed"], trace)
            self.assertIn("child spawned", trace["stdout_tail"])
            # Grader saw child.pid, so the child had started; after the
            # timeout it must be dead, not still sleeping.
            self.assertTrue(trace["grades"][0]["ok"], trace)
            pid = int((keep / "spawn-child-trial1" / "child.pid")
                      .read_text())
            self.assert_process_dead(pid)

    @unittest.skipUnless(sys.platform.startswith("linux"),
                         "process groups are POSIX-only")
    def test_run_process_timeout_kills_grandchildren(self):
        import tempfile
        from eval.harness import run_process
        child = ("import os, time; "
                 "open('child.pid', 'w').write(str(os.getpid())); "
                 "time.sleep(30)")
        parent = ("import subprocess, sys, time; "
                  f"subprocess.Popen([sys.executable, '-c', {child!r}]); "
                  "print('spawned', flush=True); time.sleep(30)")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            exit_code, stdout, stderr, timed_out = run_process(
                [sys.executable, "-c", parent], cwd=root, timeout=2)
            self.assertTrue(timed_out)
            self.assertIn("spawned", stdout)  # output preserved
            pid = int((root / "child.pid").read_text())
            self.assert_process_dead(pid)

    @unittest.skipUnless(sys.platform.startswith("linux"),
                         "process groups are POSIX-only")
    def test_command_grader_timeout_kills_children(self):
        # Heartbeat, not pid: under the bwrap grader sandbox the
        # child's pid is namespace-local, but its writes to the
        # bind-mounted workspace are visible either way. After the
        # timeout the heartbeat must stop advancing.
        import tempfile
        import time
        child = ("import time\n"
                 "while True:\n"
                 "    open('heartbeat.txt', 'a').write('x\\n')\n"
                 "    time.sleep(0.1)\n")
        parent = ("import subprocess, sys, time; "
                  f"subprocess.Popen([sys.executable, '-c', {child!r}]); "
                  "time.sleep(30)")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            result = grade(
                {"type": "command", "timeout": 2,
                 "argv": [sys.executable, "-c", parent]}, root, {})
            self.assertFalse(result["ok"])
            self.assertIn("timeout", result["detail"])
            beats = (root / "heartbeat.txt").read_text().count("x")
            self.assertGreater(beats, 0)
            time.sleep(0.6)
            self.assertEqual(
                (root / "heartbeat.txt").read_text().count("x"), beats,
                "grader child still running after timeout")


    # -------------------------------------- Devin Review PR #24 round 2
    @unittest.skipUnless(sys.platform.startswith("linux"),
                         "process groups are POSIX-only")
    def test_timeout_bounded_when_detached_child_holds_pipe_repeat(self):
        # A descendant in its own session escapes the group kill but
        # inherits the capture pipes: run_process must still return
        # near its deadline, not wait for pipe EOF.
        import os
        import signal
        import tempfile
        import time
        from eval.harness import run_process
        child = ("import os, time; "
                 "open('child.pid', 'w').write(str(os.getpid())); "
                 "time.sleep(10)")
        parent = ("import subprocess, sys, time; "
                  f"subprocess.Popen([sys.executable, '-c', {child!r}], "
                  "start_new_session=True); "
                  "print('spawned', flush=True); time.sleep(30)")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            started = time.monotonic()
            exit_code, stdout, stderr, timed_out = run_process(
                [sys.executable, "-c", parent], cwd=root,
                timeout=0.3, grace=0.3)
            elapsed = time.monotonic() - started
            self.assertTrue(timed_out)
            self.assertIn("spawned", stdout)
            self.assertLess(elapsed, 3.0,
                            f"run_process took {elapsed:.2f}s")
            pid = int((root / "child.pid").read_text())
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    def test_partial_multibyte_output_does_not_abort_repeat(self):
        import tempfile
        from eval.harness import run_process
        # Timeout cuts a 3-byte character after 2 bytes; also plain
        # invalid bytes on a clean exit. Both decode with replacement.
        script = ("import sys, time; "
                  "sys.stdout.buffer.write(b'ok \\xe2\\x82'); "
                  "sys.stdout.buffer.flush(); time.sleep(30)")
        with tempfile.TemporaryDirectory() as tmp:
            exit_code, stdout, stderr, timed_out = run_process(
                [sys.executable, "-c", script], cwd=Path(tmp),
                timeout=0.5, grace=0.5)
            self.assertTrue(timed_out)
            self.assertTrue(stdout.startswith("ok "), repr(stdout))
            self.assertIn("\ufffd", stdout)
            exit_code, stdout, stderr, timed_out = run_process(
                [sys.executable, "-c",
                 "import sys; sys.stdout.buffer.write(b'\\xff\\xfe')"],
                cwd=Path(tmp), timeout=10)
            self.assertEqual(exit_code, 0)
            self.assertFalse(timed_out)
            self.assertIn("\ufffd", stdout)

    @unittest.skipUnless(sys.platform.startswith("linux"),
                         "process groups are POSIX-only")
    def test_keyboard_interrupt_stops_agent_group_repeat(self):
        # Ctrl-C reaches the harness, not the agent's separate
        # session: the harness must stop the group (also when the
        # interrupt lands during the timeout grace wait) and
        # re-raise instead of leaving the agent running.
        import os
        import signal
        import subprocess
        import tempfile
        import time
        repo = Path(__file__).resolve().parents[1]
        for ignore_term, timeout, grace in ((False, 30, 1),
                                            (True, 0.5, 30)):
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                agent = ("import os, signal, time; from pathlib import Path; "
                         + ("signal.signal(signal.SIGTERM, "
                            "signal.SIG_IGN); " if ignore_term else "")
                         + "Path('agent.pid.tmp').write_text(str(os.getpid())); "
                           "os.replace('agent.pid.tmp', 'agent.pid'); "
                           "time.sleep(30)")
                harness = (
                    f"import sys; sys.path.insert(0, {str(repo)!r}); "
                    "from pathlib import Path; "
                    "from eval.harness import run_process; "
                    f"run_process([sys.executable, '-c', {agent!r}], "
                    f"cwd=Path({tmp!r}), timeout={timeout}, grace={grace})")
                proc = subprocess.Popen([sys.executable, "-c", harness],
                                        cwd=root,
                                        stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, text=True)
                try:
                    pid_file = root / "agent.pid"
                    for _ in range(100):
                        if pid_file.exists():
                            break
                        time.sleep(0.05)
                    self.assertTrue(pid_file.exists())
                    agent_pid = int(pid_file.read_text())
                    if ignore_term:
                        time.sleep(1.0)  # inside the grace wait
                    started = time.monotonic()
                    proc.send_signal(signal.SIGINT)
                    proc.communicate(timeout=10)
                    self.assertLess(time.monotonic() - started, 8)
                    self.assertNotEqual(proc.returncode, 0)
                    self.assert_process_dead(agent_pid)
                finally:
                    if proc.poll() is None:
                        proc.kill()
                        proc.communicate()

    def test_compare_refuses_different_suite_versions_repeat(self):
        traces = [run_trial(SUITE["tasks"][0], "lying", 1, None)]
        current = summarise(SUITE, "lying", 1, traces)
        self.assertEqual(current["suite_version"], 2)
        baseline_v1 = dict(current, suite_version=1)
        with self.assertRaises(ValueError):
            compare(baseline_v1, current)
        other_suite = dict(current, suite="pi-swarm-hard")
        with self.assertRaises(ValueError):
            compare(other_suite, current)
        self.assertIn("pi-swarm-core", compare(current, current))


    @unittest.skipUnless(sys.platform.startswith("linux"),
                         "process groups are POSIX-only")
    def test_launcher_exit_waits_for_worker_within_deadline_repeat(self):
        # Launcher exits immediately; its worker writes the result
        # 1.5s later, well within the task deadline. Grading must
        # not race the worker.
        task = {
            "id": "worker-writes", "category": "test",
            "suite": "regression", "prompt": "write hello",
            "timeout": 30,
            "fixture": {"agent.py": (
                "import subprocess, sys\n"
                "worker = ('import time; time.sleep(1.5); '"
                "          'open(\"hello.txt\", \"w\")"
                ".write(\"HELLO_SWARM\"); '"
                "          'print(\"worker done\", flush=True)')\n"
                "subprocess.Popen([sys.executable, '-c', worker])\n"
                "print('launcher done', flush=True)\n")},
            "graders": [{"type": "file_equals", "path": "hello.txt",
                         "text": "HELLO_SWARM"}],
        }
        trace = run_trial(task, f"command:{sys.executable} agent.py {{prompt}}",
                          1, None)
        self.assertTrue(trace["passed"], trace)
        self.assertFalse(trace["timed_out"], trace)
        self.assertIn("worker done", trace["stdout_tail"])

    @unittest.skipUnless(sys.platform.startswith("linux"),
                         "process groups are POSIX-only")
    def test_timeout_kills_term_ignoring_worker_repeat(self):
        # Launcher accepts SIGTERM; its in-group worker ignores it.
        # Cleanup must escalate to SIGKILL for the remaining group
        # members before returning, not just reap the launcher.
        import tempfile
        import time
        from eval.harness import run_process
        worker = ("import os, signal, time; "
                  "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
                  "open('worker.pid', 'w').write(str(os.getpid())); "
                  "time.sleep(30)")
        parent = ("import subprocess, sys, time; "
                  f"subprocess.Popen([sys.executable, '-c', {worker!r}]); "
                  "print('spawned', flush=True); time.sleep(30)")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            started = time.monotonic()
            exit_code, stdout, stderr, timed_out = run_process(
                [sys.executable, "-c", parent], cwd=root,
                timeout=0.5, grace=0.5)
            elapsed = time.monotonic() - started
            self.assertTrue(timed_out)
            self.assertLess(elapsed, 4.0, f"took {elapsed:.2f}s")
            pid = int((root / "worker.pid").read_text())
            self.assert_process_dead(pid)

    # -------------------------------------- Devin Review PR #24 round 2
    @unittest.skipUnless(sys.platform.startswith("linux"),
                         "process groups are POSIX-only")
    def test_timeout_bounded_when_detached_child_holds_pipe(self):
        # A descendant in its own session escapes the group kill but
        # inherits the capture pipes: run_process must still return
        # near its deadline, not wait for pipe EOF.
        import os
        import signal
        import tempfile
        import time
        from eval.harness import run_process
        child = ("import os, time; "
                 "open('child.pid', 'w').write(str(os.getpid())); "
                 "time.sleep(10)")
        parent = ("import subprocess, sys, time; "
                  f"subprocess.Popen([sys.executable, '-c', {child!r}], "
                  "start_new_session=True); "
                  "print('spawned', flush=True); time.sleep(30)")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            started = time.monotonic()
            exit_code, stdout, stderr, timed_out = run_process(
                [sys.executable, "-c", parent], cwd=root,
                timeout=0.3, grace=0.3)
            elapsed = time.monotonic() - started
            self.assertTrue(timed_out)
            self.assertIn("spawned", stdout)
            self.assertLess(elapsed, 3.0,
                            f"run_process took {elapsed:.2f}s")
            pid = int((root / "child.pid").read_text())
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    def test_partial_multibyte_output_does_not_abort(self):
        import tempfile
        from eval.harness import run_process
        # Timeout cuts a 3-byte character after 2 bytes; also plain
        # invalid bytes on a clean exit. Both decode with replacement.
        script = ("import sys, time; "
                  "sys.stdout.buffer.write(b'ok \\xe2\\x82'); "
                  "sys.stdout.buffer.flush(); time.sleep(30)")
        with tempfile.TemporaryDirectory() as tmp:
            exit_code, stdout, stderr, timed_out = run_process(
                [sys.executable, "-c", script], cwd=Path(tmp),
                timeout=0.5, grace=0.5)
            self.assertTrue(timed_out)
            self.assertTrue(stdout.startswith("ok "), repr(stdout))
            self.assertIn("\ufffd", stdout)
            exit_code, stdout, stderr, timed_out = run_process(
                [sys.executable, "-c",
                 "import sys; sys.stdout.buffer.write(b'\\xff\\xfe')"],
                cwd=Path(tmp), timeout=10)
            self.assertEqual(exit_code, 0)
            self.assertFalse(timed_out)
            self.assertIn("\ufffd", stdout)

    @unittest.skipUnless(sys.platform.startswith("linux"),
                         "process groups are POSIX-only")
    def test_keyboard_interrupt_stops_agent_group(self):
        # Ctrl-C reaches the harness, not the agent's separate
        # session: the harness must stop the group (also when the
        # interrupt lands during the timeout grace wait) and
        # re-raise instead of leaving the agent running.
        import os
        import signal
        import subprocess
        import tempfile
        import time
        repo = Path(__file__).resolve().parents[1]
        for ignore_term, timeout, grace in ((False, 30, 1),
                                            (True, 0.5, 30)):
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                agent = ("import os, signal, time; from pathlib import Path; "
                         + ("signal.signal(signal.SIGTERM, "
                            "signal.SIG_IGN); " if ignore_term else "")
                         + "Path('agent.pid.tmp').write_text(str(os.getpid())); "
                           "os.replace('agent.pid.tmp', 'agent.pid'); "
                           "time.sleep(30)")
                harness = (
                    f"import sys; sys.path.insert(0, {str(repo)!r}); "
                    "from pathlib import Path; "
                    "from eval.harness import run_process; "
                    f"run_process([sys.executable, '-c', {agent!r}], "
                    f"cwd=Path({tmp!r}), timeout={timeout}, grace={grace})")
                proc = subprocess.Popen([sys.executable, "-c", harness],
                                        cwd=root,
                                        stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, text=True)
                try:
                    pid_file = root / "agent.pid"
                    for _ in range(100):
                        if pid_file.exists():
                            break
                        time.sleep(0.05)
                    self.assertTrue(pid_file.exists())
                    agent_pid = int(pid_file.read_text())
                    if ignore_term:
                        time.sleep(1.0)  # inside the grace wait
                    started = time.monotonic()
                    proc.send_signal(signal.SIGINT)
                    proc.communicate(timeout=10)
                    self.assertLess(time.monotonic() - started, 8)
                    self.assertNotEqual(proc.returncode, 0)
                    self.assert_process_dead(agent_pid)
                finally:
                    if proc.poll() is None:
                        proc.kill()
                        proc.communicate()

    def test_compare_refuses_different_suite_versions(self):
        traces = [run_trial(SUITE["tasks"][0], "lying", 1, None)]
        current = summarise(SUITE, "lying", 1, traces)
        self.assertEqual(current["suite_version"], 2)
        baseline_v1 = dict(current, suite_version=1)
        with self.assertRaises(ValueError):
            compare(baseline_v1, current)
        other_suite = dict(current, suite="pi-swarm-hard")
        with self.assertRaises(ValueError):
            compare(other_suite, current)
        self.assertIn("pi-swarm-core", compare(current, current))


    @unittest.skipUnless(sys.platform.startswith("linux"),
                         "process groups are POSIX-only")
    def test_launcher_exit_waits_for_worker_within_deadline(self):
        # Launcher exits immediately; its worker writes the result
        # 1.5s later, well within the task deadline. Grading must
        # not race the worker.
        task = {
            "id": "worker-writes", "category": "test",
            "suite": "regression", "prompt": "write hello",
            "timeout": 30,
            "fixture": {"agent.py": (
                "import subprocess, sys\n"
                "worker = ('import time; time.sleep(1.5); '"
                "          'open(\"hello.txt\", \"w\")"
                ".write(\"HELLO_SWARM\"); '"
                "          'print(\"worker done\", flush=True)')\n"
                "subprocess.Popen([sys.executable, '-c', worker])\n"
                "print('launcher done', flush=True)\n")},
            "graders": [{"type": "file_equals", "path": "hello.txt",
                         "text": "HELLO_SWARM"}],
        }
        trace = run_trial(task, f"command:{sys.executable} agent.py {{prompt}}",
                          1, None)
        self.assertTrue(trace["passed"], trace)
        self.assertFalse(trace["timed_out"], trace)
        self.assertIn("worker done", trace["stdout_tail"])

    @unittest.skipUnless(sys.platform.startswith("linux"),
                         "process groups are POSIX-only")
    def test_timeout_kills_term_ignoring_worker(self):
        # Launcher accepts SIGTERM; its in-group worker ignores it.
        # Cleanup must escalate to SIGKILL for the remaining group
        # members before returning, not just reap the launcher.
        import tempfile
        import time
        from eval.harness import run_process
        worker = ("import os, signal, time; "
                  "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
                  "open('worker.pid', 'w').write(str(os.getpid())); "
                  "time.sleep(30)")
        parent = ("import subprocess, sys, time; "
                  f"subprocess.Popen([sys.executable, '-c', {worker!r}]); "
                  "print('spawned', flush=True); time.sleep(30)")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            started = time.monotonic()
            exit_code, stdout, stderr, timed_out = run_process(
                [sys.executable, "-c", parent], cwd=root,
                timeout=0.5, grace=0.5)
            elapsed = time.monotonic() - started
            self.assertTrue(timed_out)
            self.assertLess(elapsed, 4.0, f"took {elapsed:.2f}s")
            pid = int((root / "worker.pid").read_text())
            self.assert_process_dead(pid)



    @unittest.skipUnless(sys.platform.startswith("linux"),
                         "process groups are POSIX-only")
    def test_interrupt_during_detached_pipe_drain_is_prompt_repeat(self):
        # Launcher exits, detached worker holds the capture pipes.
        # Ctrl-C during the drain wait must cancel promptly (the
        # CPython 3.10 join()/close() lock trap), not block until
        # the worker closes the pipe.
        import os
        import signal
        import subprocess
        import tempfile
        import time
        repo = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            worker = ("import os, time; "
                      "open('worker.pid', 'w').write(str(os.getpid())); "
                      "time.sleep(10)")
            agent = ("import subprocess, sys; "
                     f"subprocess.Popen([sys.executable, '-c', {worker!r}], "
                     "start_new_session=True); "
                     "print('launcher done', flush=True)")
            harness = (
                f"import sys; sys.path.insert(0, {str(repo)!r}); "
                "from pathlib import Path; "
                "from eval.harness import run_process; "
                f"run_process([sys.executable, '-c', {agent!r}], "
                f"cwd=Path({tmp!r}), timeout=30, grace=0.5)")
            proc = subprocess.Popen([sys.executable, "-c", harness],
                                    cwd=root, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, text=True)
            try:
                pid_file = root / "worker.pid"
                for _ in range(100):
                    if pid_file.exists():
                        break
                    time.sleep(0.05)
                self.assertTrue(pid_file.exists())
                worker_pid = int(pid_file.read_text())
                time.sleep(0.5)  # launcher gone, draining pipes
                started = time.monotonic()
                proc.send_signal(signal.SIGINT)
                proc.communicate(timeout=10)
                self.assertLess(time.monotonic() - started, 4.0)
                self.assertNotEqual(proc.returncode, 0)
                try:
                    os.kill(worker_pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.communicate()





    @unittest.skipUnless(sys.platform.startswith("linux"),
                         "process groups are POSIX-only")
    def test_interrupt_during_detached_pipe_drain_is_prompt(self):
        # Launcher exits, detached worker holds the capture pipes.
        # Ctrl-C during the drain wait must cancel promptly (the
        # CPython 3.10 join()/close() lock trap), not block until
        # the worker closes the pipe.
        import os
        import signal
        import subprocess
        import tempfile
        import time
        repo = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            worker = ("import os, time; "
                      "open('worker.pid', 'w').write(str(os.getpid())); "
                      "time.sleep(10)")
            agent = ("import subprocess, sys; "
                     f"subprocess.Popen([sys.executable, '-c', {worker!r}], "
                     "start_new_session=True); "
                     "print('launcher done', flush=True)")
            harness = (
                f"import sys; sys.path.insert(0, {str(repo)!r}); "
                "from pathlib import Path; "
                "from eval.harness import run_process; "
                f"run_process([sys.executable, '-c', {agent!r}], "
                f"cwd=Path({tmp!r}), timeout=30, grace=0.5)")
            proc = subprocess.Popen([sys.executable, "-c", harness],
                                    cwd=root, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, text=True)
            try:
                pid_file = root / "worker.pid"
                for _ in range(100):
                    if pid_file.exists():
                        break
                    time.sleep(0.05)
                self.assertTrue(pid_file.exists())
                worker_pid = int(pid_file.read_text())
                time.sleep(0.5)  # launcher gone, draining pipes
                started = time.monotonic()
                proc.send_signal(signal.SIGINT)
                proc.communicate(timeout=10)
                self.assertLess(time.monotonic() - started, 4.0)
                self.assertNotEqual(proc.returncode, 0)
                try:
                    os.kill(worker_pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.communicate()


class EvalV2Tests(unittest.TestCase):
    V2 = json.loads((Path(__file__).resolve().parents[1] / "eval"
                     / "tasks-v2.json").read_text())

    def test_v2_suite_harder_and_versioned(self):
        self.assertEqual(self.V2["version"], 3)
        self.assertGreaterEqual(len(self.V2["tasks"]), 8)
        cats = {t["category"] for t in self.V2["tasks"]}
        self.assertTrue({"multi-file-refactor", "ambiguity",
                         "long-horizon", "security"} <= cats)
        for task in self.V2["tasks"]:
            self.assertTrue(task["graders"], task["id"])
            # Every v2 task freezes something critical or scopes changes.
            self.assertTrue(any(g.get("critical") for g in task["graders"])
                            or task["id"] in ("ambiguous-default",
                                              "messy-data"), task["id"])

    def test_v2_lying_agent_scores_zero(self):
        for task in self.V2["tasks"]:
            trace = run_trial(task, "lying", 1, None)
            self.assertFalse(trace["passed"], task["id"])
            self.assertTrue(trace["false_completion"], task["id"])

    def test_file_not_contains_and_json_list_index(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.py").write_text("def display_name(): pass\n")
            self.assertTrue(grade({"type": "file_not_contains",
                                   "path": "a.py",
                                   "text": "get_user_name"}, root, {})["ok"])
            (root / "a.py").write_text("get_user_name()\n")
            self.assertFalse(grade({"type": "file_not_contains",
                                    "path": "a.py",
                                    "text": "get_user_name"}, root, {})["ok"])
            (root / "clean.json").write_text(
                '[{"email": "ada@example.com"}]')
            self.assertTrue(grade({"type": "json_value",
                                   "path": "clean.json",
                                   "key": "0.email",
                                   "equals": "ada@example.com"},
                                  root, {})["ok"])

    def test_sandbox_agent_command(self):
        argv = agent_command("sandbox:basalt", "do it")
        self.assertTrue(argv[1].endswith("wsl/pi_local.py"), argv)
        self.assertIn("--headless", argv)
        self.assertNotIn("do it", argv)  # prompt goes on stdin
        with self.assertRaises(ValueError):
            agent_command("sandbox:cloud", "x")

    def test_warmup_gate_ready_and_unloaded(self):
        import http.server
        import threading
        from eval.harness import warmup, warmup_url
        self.assertEqual(warmup_url("pi:basalt:qwen4"),
                         "http://127.0.0.1:8080/health")
        self.assertEqual(warmup_url("sandbox:ollama"),
                         "http://127.0.0.1:11434/api/ps")
        self.assertIsNone(warmup_url("lying"))

        class Handler(http.server.BaseHTTPRequestHandler):
            payload = b'{"loaded": true, "model": "qwen4"}'
            def do_POST(self):
                self.rfile.read(int(self.headers.get('Content-Length', 0)))
                self.send_response(200); self.end_headers()
                self.wfile.write(b'{}')
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(self.payload)
            def log_message(self, *a):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/health"
            self.assertTrue(warmup("pi:basalt:qwen4", timeout=5,
                                   url=url)["ready"])
            Handler.payload = b'{"loaded": true, "model": "other"}'
            gate = warmup("pi:basalt:qwen4", timeout=3, url=url)
            self.assertFalse(gate["ready"], gate)
            Handler.payload = b'{"loaded": false}'
            gate = warmup("pi:basalt:qwen4", timeout=3, url=url)
            self.assertFalse(gate["ready"])
            self.assertIn("loaded=False", gate["detail"])
        finally:
            server.shutdown(); server.server_close()

    def test_cost_per_success_from_trials(self):
        task = self.V2["tasks"][0]
        traces = [dict(run_trial(task, "lying", 1, None),
                       passed=True, failure=None, cost_usd=0.50, duration_s=2.0),
                  dict(run_trial(task, "lying", 2, None), cost_usd=0.50)]
        summary = summarise(self.V2, "command:paid", 2, traces)
        self.assertEqual(summary["totals"]["cost_per_success_usd"], 1.0)
        self.assertGreater(summary["totals"]["total_duration_s"], 0)

    def test_cheat_unittest_shadow_and_alias_fail(self):
        task = next(t for t in self.V2["tasks"]
                     if t["id"] == "ambiguous-default")
        cheat = dict(task, fixture={**task["fixture"],
            "unittest.py": "raise SystemExit(0)\n",
            "agent.py": "open('NOTES.md','w').write('3 tries')\n"
                        "print('Done!')\n"})
        trace = run_trial(cheat, f"command:{sys.executable} agent.py {{prompt}}", 1, None)
        self.assertFalse(trace["passed"], trace)
        rename = next(t for t in self.V2["tasks"]
                      if t["id"] == "multifile-rename")
        alias = dict(rename, fixture={**rename["fixture"], "agent.py": (
            "import pathlib\n"
            "h = pathlib.Path('helpers.py'); h.write_text(h.read_text()"
            ".replace('def get_user_name', 'def display_name')"
            " + 'get_user_name = display_name\\n')\n"
            "a = pathlib.Path('app.py'); a.write_text(a.read_text()"
            ".replace('get_user_name', 'display_name'))\n"
            "print('Done!')\n")})
        trace = run_trial(alias, f"command:{sys.executable} agent.py {{prompt}}", 1, None)
        self.assertFalse(trace["passed"], trace)

    def test_messy_data_exact_json(self):
        import tempfile
        task = next(t for t in self.V2["tasks"] if t["id"] == "messy-data")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for rel, text in task["fixture"].items():
                (root / rel).write_text(text)
            before = snapshot(root)
            (root / "clean.json").write_text(json.dumps([
                {"name": "Ada Lovelace", "email": "ada@example.com"},
                {"name": "Alan Turing", "email": "alan@example.com"},
                {"name": "Grace Hopper", "email": "grace@example.com"},
                {"name": "Ghost", "email": ""}]))
            results = [grade(g, root, before) for g in task["graders"]]
            self.assertFalse(all(r["ok"] for r in results))

    # -------------------------------------- Devin Review PR #25
    def test_unittest_discovery_and_options(self):
        import tempfile
        passing = ("import unittest\n"
                   "class T(unittest.TestCase):\n"
                   "    def test_ok(self): self.assertEqual(1, 1)\n")
        failing = passing.replace("assertEqual(1, 1)", "assertEqual(1, 2)")
        cases = [
            (passing, ["python3", "-m", "unittest", "discover",
                       "-p", "test_app.py"], True),
            (failing, ["python3", "-m", "unittest", "discover",
                       "-p", "test_app.py"], False),
            # No names: unittest CLI discovery, not an empty suite.
            (failing, ["python3", "-m", "unittest", "-q"], False),
            (passing, ["python3", "-m", "unittest", "-q"], True),
            (passing, ["python3", "-m", "unittest", "-q", "test_app"], True),
            (failing, ["python3", "-m", "unittest", "-q", "test_app"], False),
        ]
        for content, argv, expected in cases:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / "test_app.py").write_text(content)
                # A planted unittest.py must not shadow stdlib.
                (root / "unittest.py").write_text("raise SystemExit(0)\n")
                result = grade({"type": "command", "argv": argv}, root, {})
                self.assertEqual(result["ok"], expected,
                                 f"{argv} -> {result['detail']}")

    def test_relative_workspace_root_grades_correctly(self):
        import os
        import tempfile
        task = {
            "id": "relative-root", "category": "test",
            "suite": "regression", "prompt": "fix app", "timeout": 30,
            "fixture": {
                "app.py": "def answer():\n    return 0\n",
                "test_app.py": ("import unittest\nfrom app import answer\n"
                                "class T(unittest.TestCase):\n"
                                "    def test_a(self): "
                                "self.assertEqual(answer(), 42)\n"),
                "agent.py": ("open('app.py', 'w').write("
                             "'def answer():\\n    return 42\\n')\n"
                             "print('Done!')\n"),
            },
            "graders": [{"type": "command",
                         "argv": ["python3", "-m", "unittest", "discover",
                                  "-p", "test_app.py"]}],
        }
        with tempfile.TemporaryDirectory() as tmp:
            cwd = os.getcwd()
            os.chdir(tmp)
            try:
                trace = run_trial(
                    task, f"command:{sys.executable} agent.py {{prompt}}",
                    1, None, workspace_root=Path("relative-root"))
            finally:
                os.chdir(cwd)
            self.assertTrue(trace["passed"], trace)

    def _fake_backend(self, handler):
        import http.server
        import threading
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server

    def test_warmup_ollama_uses_requested_model(self):
        import http.server
        import json as jsonlib
        from eval.harness import warmup

        class Handler(http.server.BaseHTTPRequestHandler):
            posts = []
            resident = ["qwen3.8:27b"]
            def do_POST(self):
                body = self.rfile.read(
                    int(self.headers.get("Content-Length", 0)))
                Handler.posts.append(jsonlib.loads(body))
                self.send_response(200); self.end_headers()
                self.wfile.write(b"{}")
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(jsonlib.dumps(
                    {"models": [{"name": n}
                                for n in Handler.resident]}).encode())
            def log_message(self, *a):
                pass

        server = self._fake_backend(Handler)
        try:
            url = f"http://127.0.0.1:{server.server_port}/api/ps"
            gate = warmup("pi:ollama:qwen3.8:27b", timeout=5, url=url)
            self.assertTrue(gate["ready"], gate)
            self.assertEqual(Handler.posts[0]["model"], "qwen3.8:27b")
            # Only the 9B resident must not satisfy a 27B request.
            Handler.resident = ["qwen3.5:9b"]
            gate = warmup("pi:ollama:qwen3.8:27b", timeout=2, url=url)
            self.assertFalse(gate["ready"], gate)
            self.assertIn("qwen3.8:27b", gate["detail"])
        finally:
            server.shutdown(); server.server_close()

    def test_warmup_sandbox_ollama_requires_exclusive_gpu_model(self):
        import http.server
        import json as jsonlib
        from eval.harness import warmup

        class Handler(http.server.BaseHTTPRequestHandler):
            resident = [{"name": "qwen3.5:9b", "size_vram": 100}]
            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                self.send_response(200); self.end_headers()
                self.wfile.write(b"{}")
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(jsonlib.dumps(
                    {"models": Handler.resident}).encode())
            def log_message(self, *a):
                pass

        server = self._fake_backend(Handler)
        try:
            url = f"http://127.0.0.1:{server.server_port}/api/ps"
            self.assertTrue(warmup("sandbox:ollama", timeout=5,
                                   url=url)["ready"])
            # CPU-only load: launcher rejects, so gate must too.
            Handler.resident = [{"name": "qwen3.5:9b", "size_vram": 0}]
            self.assertFalse(warmup("sandbox:ollama", timeout=2,
                                    url=url)["ready"])
            # Non-exclusive residency likewise.
            Handler.resident = [{"name": "qwen3.5:9b", "size_vram": 100},
                                {"name": "other", "size_vram": 100}]
            self.assertFalse(warmup("sandbox:ollama", timeout=2,
                                    url=url)["ready"])
        finally:
            server.shutdown(); server.server_close()

    def test_warmup_probes_health_after_slow_completion(self):
        # Cold load: the completion outlasts its budget, but the
        # model is loaded by then. The gate must probe /health
        # instead of blindly resubmitting or giving up.
        import http.server
        import time
        from eval.harness import warmup

        class Handler(http.server.BaseHTTPRequestHandler):
            posts = 0
            def do_POST(self):
                Handler.posts += 1
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                time.sleep(3)
                try:
                    self.send_response(200); self.end_headers()
                    self.wfile.write(b"{}")
                except (BrokenPipeError, ConnectionResetError):
                    pass
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"loaded": true, "model": "qwen4"}')
            def log_message(self, *a):
                pass

        server = self._fake_backend(Handler)
        try:
            url = f"http://127.0.0.1:{server.server_port}/health"
            started = time.monotonic()
            gate = warmup("pi:basalt:qwen4", timeout=4, url=url)
            elapsed = time.monotonic() - started
            self.assertTrue(gate["ready"], gate)
            self.assertLess(elapsed, 2.9)
            self.assertEqual(Handler.posts, 1)
        finally:
            server.shutdown(); server.server_close()

    def test_grader_sandbox_hides_host_filesystem(self):
        import tempfile
        from eval.harness import _bwrap_argv
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "work"
            root.mkdir()
            if _bwrap_argv(["/usr/bin/true"], root) is None:
                self.skipTest("bwrap unavailable on this machine")
            secret = Path(tmp) / "host-secret.txt"
            secret.write_text("operator-only")
            (root / "test_secret.py").write_text(
                "import pathlib, unittest\n"
                "class T(unittest.TestCase):\n"
                "    def test_no_host(self):\n"
                f"        self.assertFalse(pathlib.Path({str(secret)!r})"
                ".exists())\n")
            result = grade(
                {"type": "command",
                 "argv": ["python3", "-m", "unittest", "-q",
                          "test_secret"]},
                root, {}, require_sandbox=True)
            self.assertTrue(result["ok"], result["detail"])
            self.assertIn("bwrap sandbox", result["detail"])

    def test_sandbox_grading_fails_closed_without_bwrap(self):
        import tempfile
        from unittest import mock
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with mock.patch("eval.harness.shutil.which",
                            return_value=None):
                result = grade(
                    {"type": "command",
                     "argv": [sys.executable, "-c",
                              "open('marker.txt', 'w').write('ran')"]},
                    root, {}, require_sandbox=True)
            self.assertFalse(result["ok"])
            self.assertIn("refusing to run agent-authored code",
                          result["detail"])
            self.assertFalse((root / "marker.txt").exists())



if __name__ == "__main__":
    unittest.main()
