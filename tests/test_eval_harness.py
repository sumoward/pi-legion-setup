import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from eval.harness import (agent_command, compare, grade, redact, run_trial,
                          snapshot, summarise)

SUITE = json.loads(
    (Path(__file__).resolve().parents[1] / "eval" / "tasks.json").read_text())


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
        import tempfile
        child = ("import os, time; "
                 "open('child.pid', 'w').write(str(os.getpid())); "
                 "time.sleep(30)")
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
            pid = int((root / "child.pid").read_text())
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
                agent = ("import os, signal, time; "
                         + ("signal.signal(signal.SIGTERM, "
                            "signal.SIG_IGN); " if ignore_term else "")
                         + "open('agent.pid', 'w').write(str(os.getpid())); "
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



if __name__ == "__main__":
    unittest.main()
