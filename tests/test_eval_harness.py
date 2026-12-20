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
        self.assertEqual(SUITE["version"], 1)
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



class EvalV2Tests(unittest.TestCase):
    V2 = json.loads((Path(__file__).resolve().parents[1] / "eval"
                     / "tasks-v2.json").read_text())

    def test_v2_suite_harder_and_versioned(self):
        self.assertEqual(self.V2["version"], 2)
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
            payload = b'{"loaded": true}'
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


if __name__ == "__main__":
    unittest.main()
