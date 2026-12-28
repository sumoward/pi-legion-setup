import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SCRIPT = Path(__file__).resolve().parents[1] / "wsl" / "pi_ask.py"

FAKE_HERDR = '''#!/usr/bin/env python3
import json, os, sys
import urllib.request
state = json.load(open(os.environ["FAKE_STATE"]))
args = sys.argv[1:]
with open(state["log"], "a") as log:
    log.write(json.dumps(["herdr", *args]) + "\\n")
def out(result): print(json.dumps({"result": result}))
if args[:2] == ["workspace", "list"]:
    out({"workspaces": [{"workspace_id": "w1", "label": "pi-swarm"}]})
elif args[:2] == ["pane", "list"]:
    out({"panes": [{"workspace_id": "w1", "pane_id": "w1:" + l, "label": l, "cwd": state["cwd"]}
                   for l in state["panes"]]})
elif args[:2] == ["agent", "get"]:
    out({"agent": {"agent": "pi", "agent_status": state["status"],
                   "agent_session": {"kind": "path", "value": state["session"]}}})
elif args[:2] == ["agent", "prompt"]:
    if state["accept"]:
        with open(state["session"], "a") as s:
            s.write(json.dumps({"type": "message", "message": {"role": "user",
                    "content": [{"type": "text", "text": args[3]}]}}) + "\\n")
            if state["tool_call"]:
                s.write(json.dumps({"type": "message", "message": {
                    "role": "assistant", "content": [{"type": "toolCall", "name": "bash"}]}}) + "\\n")
            if state["reply"]:
                s.write(json.dumps({"type": "message", "message": {
                    "role": "assistant", "provider": "basalt", "model": "qwen4", "stopReason": "stop",
                    "content": [{"type": "text", "text": state["reply"]}]}}) + "\\n")
    if state["basalt_dies"]:
        urllib.request.urlopen(state["basalt_dies"]).read()
    if state["prompt_error"]:
        sys.exit(state["prompt_error"])
    out({})
'''

FAKE_PI = '''#!/usr/bin/env python3
import json, os, sys
state = json.load(open(os.environ["FAKE_STATE"]))
with open(state["log"], "a") as log:
    log.write(json.dumps(["pi", *sys.argv[1:], sys.stdin.read()]) + "\\n")
with open(state["log"] + ".cwd", "w") as cwd:
    cwd.write(os.getcwd())
if state["ollama_fails"]:
    sys.exit("ollama down")
print("ollama answer")
'''


class Basalt(BaseHTTPRequestHandler):
    loaded = True
    wakes = False

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        if self.wakes:
            Basalt.loaded = True
        self.send_response(200 if self.wakes else 503)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == "/die":
            Basalt.loaded = False
        body = json.dumps({"loaded": self.loaded} if self.path == "/health"
                          else {"data": [{"id": "qwen4"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class PiAskTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        for name, source in (("herdr", FAKE_HERDR), ("pi", FAKE_PI)):
            (self.home / name).write_text(source)
            (self.home / name).chmod(0o755)
        Basalt.loaded = True
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Basalt)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def ask(self, request="do the thing", **changes):
        state = {"log": str(self.home / "log"), "session": str(self.home / "session.jsonl"),
                 "panes": ["lead", "worker1"], "status": "idle", "accept": True,
                 "reply": "swarm answer", "prompt_error": 0, "ollama_fails": False, "provider": "basalt",
                 "tool_call": False, "basalt_dies": False, "cwd": None, **changes}
        if state["basalt_dies"]:
            state["basalt_dies"] = f"{self.url}/die"
        if state["provider"]:
            (self.home / "session.jsonl.provider").write_text(state["provider"])
        (self.home / "state.json").write_text(json.dumps(state))
        env = {**os.environ, "HOME": str(self.home), "FAKE_STATE": str(self.home / "state.json"),
               "HERDR_BIN": str(self.home / "herdr"), "PI_BIN": str(self.home / "pi"),
               "PI_BASALT_WAKE_SEC": "1", "PI_BASALT_URL": self.url, "PI_REPO": str(self.home / "repo")}
        proc = subprocess.run([sys.executable, str(SCRIPT)], input=request, env=env,
                              capture_output=True, text=True, timeout=30)
        log = self.home / "log"
        self.calls = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
        return proc.returncode, proc.stdout

    def ran(self, *prefix):
        return [c for c in self.calls if c[:len(prefix)] == list(prefix)]

    def assert_fallback(self, result, reason):
        code, out = result
        self.assertEqual(code, 0, out)
        first, answer = out.strip().split("\n", 1)
        self.assertTrue(first.startswith("[handled by: FALLBACK Legion Ollama ollama/qwen3.5:9b"), first)
        self.assertIn(reason, first)
        self.assertEqual(answer, "ollama answer")
        self.assertEqual(self.ran("pi"), [["pi", "--print", "--no-session", "--tools", "read,grep,find,ls",
                                           "--provider", "ollama",
                                           "--model", "qwen3.5:9b", "do the thing"]])

    def assert_not_handled(self, result, reason):
        """Basalt is running, so nothing else may be loaded on the GPU."""
        code, out = result
        self.assertEqual(code, 1, out)
        self.assertTrue(out.startswith("[not handled: "), out)
        self.assertIn(reason, out)
        self.assertIn("Ollama was not loaded", out)
        self.assertEqual(self.ran("pi"), [])

    def test_idle_basalt_is_woken_instead_of_abandoned(self):
        Basalt.loaded, Basalt.wakes = False, True
        self.addCleanup(setattr, Basalt, "wakes", False)
        code, out = self.ask()
        self.assertEqual((code, out), (0, "[handled by: Pi Swarm lead in Herdr, basalt/qwen4]\nswarm answer\n"))

    def test_swarm_path_returns_lead_reply_with_label(self):
        code, out = self.ask()
        self.assertEqual((code, out), (0, "[handled by: Pi Swarm lead in Herdr, basalt/qwen4]\nswarm answer\n"))
        [prompt] = self.ran("herdr", "agent", "prompt")
        self.assertEqual(prompt[3], "w1:lead")
        self.assertIn("worker1", prompt[4])
        self.assertTrue(prompt[4].endswith("do the thing"))
        self.assertEqual(self.ran("pi"), [])

    def test_basalt_unreachable_falls_back_without_touching_the_swarm(self):
        self.url = "http://127.0.0.1:1"
        self.assert_fallback(self.ask(), "Basalt health check failed")
        self.assertEqual(self.ran("herdr", "agent", "prompt"), [])

    def test_basalt_that_will_not_load_is_not_handled(self):
        Basalt.loaded = False
        self.assert_not_handled(self.ask(), "qwen4 not loaded")

    def test_missing_lead_pane_is_not_handled(self):
        self.assert_not_handled(self.ask(panes=["shell"]), "no lead pane")

    def test_busy_lead_is_not_handled(self):
        self.assert_not_handled(self.ask(status="working"), "lead is working")
        self.assertEqual(self.ran("herdr", "agent", "prompt"), [])

    def test_rejected_prompt_is_not_handled(self):
        self.assert_not_handled(self.ask(accept=False, prompt_error=1), "did not start the request")

    def test_non_local_lead_model_is_never_prompted(self):
        self.assert_not_handled(self.ask(provider="moonshot"), "non-local provider moonshot")
        self.assertEqual(self.ran("herdr", "agent", "prompt"), [])

    def test_unverifiable_lead_model_is_never_prompted(self):
        self.assert_not_handled(self.ask(provider=None), "cannot verify the lead's model")
        self.assertEqual(self.ran("herdr", "agent", "prompt"), [])

    def test_accepted_request_is_not_rerun_when_lead_gives_no_answer(self):
        code, out = self.ask(reply="", prompt_error=1)
        self.assertEqual(code, 1)
        self.assertIn("NO ANSWER", out)
        self.assertEqual(self.ran("pi"), [])

    def test_basalt_dying_before_any_tool_call_is_not_handled(self):
        self.assert_not_handled(self.ask(reply="", basalt_dies=True), "qwen4 not loaded")

    def test_basalt_dying_after_a_tool_call_is_not_rerun(self):
        code, out = self.ask(reply="", tool_call=True, basalt_dies=True)
        self.assertEqual(code, 1)
        self.assertIn("NO ANSWER", out)
        self.assertEqual(self.ran("pi"), [])

    def test_fallback_works_in_the_lead_checkout(self):
        checkout = self.home.resolve() / "checkout"
        checkout.mkdir()
        self.url = "http://127.0.0.1:1"
        self.assert_fallback(self.ask(cwd=str(checkout)), "Basalt health check failed")
        self.assertEqual((self.home / "log.cwd").read_text(), str(checkout))

    def test_fallback_follows_the_resumed_session_directory(self):
        checkout = self.home.resolve() / "other-project"
        checkout.mkdir()
        (self.home / "session.jsonl").write_text(
            json.dumps({"type": "session", "cwd": str(checkout)}) + "\n")
        self.url = "http://127.0.0.1:1"
        self.assert_fallback(self.ask(cwd=str(self.home)), "Basalt health check failed")
        self.assertEqual((self.home / "log.cwd").read_text(), str(checkout))

    def test_fallback_without_herdr_works_in_the_repo(self):
        repo = self.home.resolve() / "repo"
        repo.mkdir()
        self.url = "http://127.0.0.1:1"
        self.assert_fallback(self.ask(panes=[]), "Basalt health check failed")
        self.assertEqual((self.home / "log.cwd").read_text(), str(repo))

    def test_both_paths_failing_is_reported(self):
        self.url = "http://127.0.0.1:1"
        code, out = self.ask(panes=[], ollama_fails=True)
        self.assertEqual(code, 1)
        self.assertIn("[not handled: Basalt health check failed", out)
        self.assertIn("ollama down", out)


if __name__ == "__main__":
    unittest.main()
