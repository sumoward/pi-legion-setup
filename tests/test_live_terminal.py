from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "swarm-history"))
import live
import server


class LiveJobSelectionTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node.js is required for browser script tests")
    def test_choose_job(self):
        cases = [
            ("initial selection prefers running", ["done", "running"], "", False, "b", False),
            ("both running", ["running", "running"], "a", False, "a", False),
            ("active selection need not be first", ["running", "running"], "b", False, "b", False),
            ("job finished and next started", ["done", "running"], "a", False, "b", False),
            ("no active job yet", ["done", "queued"], "a", False, "a", False),
            ("idle to running", ["done", "running"], "a", False, "b", False),
            ("pin finished job", ["done", "running"], "a", True, "a", True),
            ("unpin finished job", ["done", "running"], "a", False, "b", False),
            ("pin disappeared", ["done", "running"], "missing", True, "b", False),
            ("pin disappeared while idle", ["failed", "queued"], "missing", True, "a", False),
            ("empty queue clears pin", [], "a", True, "", False),
        ]
        script = live.PAGE.split("<script>", 1)[1].split("</script>", 1)[0]
        script = script[script.index("function chooseJob("):script.index("async function api(")]
        assertions = """
const assert = require('node:assert/strict');
for (const [label, states, selected, pinned, id, keepPin] of cases) {
  const jobs = states.map((state, index) => ({id: ['a', 'b'][index], state}));
  assert.deepEqual(chooseJob(jobs, selected, pinned), {id, pinned: keepPin}, label);
}
"""
        result = subprocess.run(
            ["node"], input=script + "const cases = " + json.dumps(cases) + ";\n" + assertions,
            text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_follow_controls_are_present(self):
        self.assertIn('<button id="follow-active" type="button">Following active</button>', live.PAGE)
        self.assertIn('id="live-badge" class="badge" hidden>LIVE', live.PAGE)
        self.assertIn('id="refresh-status" role="status"', live.PAGE)
        self.assertIn('<option value="tokenator" selected>Tokenator</option>', live.PAGE)
        self.assertIn(":root[data-theme=tokenator]", live.PAGE)


class LiveTerminalTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.queue = self.root / "queue"
        self.logs = self.root / "logs"
        self.logs.mkdir()
        for folder, _ in live.STATES:
            (self.queue / folder).mkdir(parents=True)

    def receipt(self, folder, key, **fields):
        path = self.queue / folder / f"{key}.json"
        path.write_text(json.dumps({"id": key, **fields}), encoding="utf-8")
        return path

    def log(self, key, text, lease="lease"):
        path = self.logs / f"sup-{key}-{lease}.log"
        path.write_text(text, encoding="utf-8")
        return path

    def test_queue_all_states_without_prompts_or_secrets(self):
        active = self.log("active", "working")
        self.receipt("claimed", "active", prompt="private task body", repo="/home/private/project",
                     _claim={"at": "2026-12-27T10:00:00-05:00", "lease": "private lease",
                             "evidence": {"executionMode": "herdr", "herdrPane": "w3:p6",
                                          "herdrAgent": "active-worker", "logFile": str(active)}})
        self.receipt("queued", "queued", id="Queued", title="password=hidden-title")
        self.receipt("failed", "old", result={"completedAt": "2026-12-01T00:00:00Z"})
        self.receipt("done", "done", result={"completedAt": "2026-12-02T00:00:00Z",
                                            "detail": "api_key=hidden-detail"})
        self.receipt("failed", "recent", result={"completedAt": "2026-12-03T00:00:00Z"})
        data = live.list_jobs(self.queue, self.logs, limit=2)
        self.assertEqual(data["counts"], {"running": 1, "queued": 1, "done": 1, "failed": 2, "needs review": 0})
        running, queued, recent, done = data["jobs"]
        self.assertEqual([j["id"] for j in data["jobs"]], ["active", "queued", "recent", "done"])
        self.assertEqual(running["herdr_pane"], "w3:p6")
        self.assertEqual(running["updated_at"], "2026-12-27T15:00:00+00:00")
        self.assertEqual(running["repo"], "project")
        self.assertTrue(running["has_log"])
        self.assertEqual(queued["title"], "password=[redacted]")
        self.assertEqual(done["detail"], "api_key=[redacted]")
        payload = json.dumps(data)
        for private in ("prompt", "private task body", "private lease", "/home/private",
                        str(active), "hidden-detail", "hidden-title"):
            self.assertNotIn(private, payload)

    def test_empty_and_invalid_receipts(self):
        folder = self.queue / "queued"
        valid = self.receipt("done", "real")
        (folder / "linked.json").symlink_to(valid)
        (folder / "broken.json").write_text("{")
        (folder / "list.json").write_text("[]")
        (folder / "large.json").write_bytes(b" " * (1024 * 1024 + 1))
        os.mkfifo(folder / "pipe.json")
        data = live.list_jobs(self.queue, self.logs)
        self.assertEqual(data["counts"], {"running": 0, "queued": 0, "done": 1, "failed": 0, "needs review": 0})
        valid.unlink()
        self.assertEqual(live.list_jobs(self.queue, self.logs)["jobs"], [])
        self.assertIsNone(live.read_job_output("missing", self.queue, self.logs))
        for key in ("", "..", "../real", r"..\real"):
            with self.assertRaises(ValueError):
                live.read_job_output(key, self.queue, self.logs)

    def test_output_finds_receipt_by_id_when_filename_differs(self):
        self.receipt("done", "unrelated-filename", id="finished")
        self.log("finished", "final output")
        self.assertEqual(live.list_jobs(self.queue, self.logs)["jobs"][0]["id"], "finished")
        snapshot = live.read_job_output("finished", self.queue, self.logs)
        self.assertEqual((snapshot["state"], snapshot["text"]), ("done", "final output"))

    def test_herdr_read_and_fallback(self):
        path = self.log("active", "saved output\n")
        binary = self.root / "herdr"
        binary.write_text(
            "#!/usr/bin/env python3\n"
            "import json, sys\n"
            "if sys.argv[1:] != ['pane', 'read', 'w3:p6', '--source', 'recent']:\n"
            "    sys.exit(1)\n"
            "print(json.dumps({'result': {'read': {'text': '<tag>working</tag>\\nsecret=hide-me\\n'}}}))\n")
        binary.chmod(0o755)
        self.receipt("claimed", "active", _claim={"evidence": {
            "herdrPane": "w3:p6", "logFile": str(path), "executionMode": "herdr"}})
        with patch.dict(os.environ, {"HERDR_BIN": str(binary), "PI_HERDR_ENABLED": "1"}):
            snapshot = live.read_job_output("active", self.queue, self.logs)
        self.assertEqual(snapshot["source"], "herdr")
        self.assertEqual(snapshot["text"], "<tag>working</tag>\nsecret=[redacted]\n")
        with patch.dict(os.environ, {"HERDR_BIN": str(self.root / "not-installed"), "PI_HERDR_ENABLED": "1"}):
            snapshot = live.read_job_output("active", self.queue, self.logs)
        self.assertEqual(snapshot["source"], "log")
        self.assertEqual(snapshot["text"], "saved output\n")
        self.assertIn("unavailable", snapshot["note"])

    def test_herdr_read_falls_back_when_slots_are_full(self):
        self.receipt("claimed", "active", _claim={"evidence": {"herdrPane": "w3:p6"}})
        self.log("active", "saved output")
        with live.HERDR_READ_SLOTS, live.HERDR_READ_SLOTS, patch.object(live, "HerdrClient") as client:
            snapshot = live.read_job_output("active", self.queue, self.logs)
        client.assert_not_called()
        self.assertEqual(snapshot["source"], "log")
        self.assertEqual(snapshot["text"], "saved output")

    def test_finished_log_tail_and_redaction(self):
        log = self.log(
            "finished", "start\n"
            '{"type":"agent_end","messages":[{"role":"user","content":"private prompt"}]}\n'
            "\x1b[31mline\x1b[0m\x00\ttext\n"
            "\x1b]0;hidden title\x07Bearer fixture-value\n"
            "https://user:fixture-password@example.com\n"
            "-----BEGIN PRIVATE KEY-----\nfixture material\n-----END PRIVATE KEY-----\n"
            "ghp_" + "a" * 24 + "\nlast\n")
        self.receipt("done", "finished", result={"logFile": str(log)})
        snapshot = live.read_job_output("finished", self.queue, self.logs)
        self.assertEqual(snapshot["source"], "log")
        self.assertIn("line\ttext\n", snapshot["text"])
        self.assertIn("https://[redacted]@example.com", snapshot["text"])
        self.assertIn("[redacted private key]", snapshot["text"])
        for private in ("fixture", "ghp_", "hidden title", "private prompt", "\x1b", "\x00"):
            self.assertNotIn(private, snapshot["text"])
        limited = live.read_job_output("finished", self.queue, self.logs, max_lines=2)
        self.assertTrue(limited["truncated"])
        self.assertEqual(limited["text"], "[redacted]\nlast\n")
        bounded = live.read_job_output("finished", self.queue, self.logs, max_bytes=5)
        self.assertTrue(bounded["truncated"])
        self.assertEqual(bounded["text"], "last\n")

    def test_finished_herdr_log_preserves_visible_json(self):
        visible = '{"type":"result","message":"visible in pane"}\n'
        path = self.log("finished", visible)
        self.receipt("done", "finished", result={"executionMode": "herdr", "logFile": str(path)})
        snapshot = live.read_job_output("finished", self.queue, self.logs)
        self.assertEqual((snapshot["source"], snapshot["text"]), ("log", visible))

    def test_untrusted_paths_rejected_and_newest_job_log_used(self):
        outside = self.root / "sup-bad-lease.log"
        outside.write_text("outside")
        link = self.logs / outside.name
        link.symlink_to(outside)
        for path in (outside, self.logs / ".." / outside.name, link):
            with self.subTest(path=path):
                self.receipt("failed", "bad", result={"logFile": str(path)})
                snapshot = live.read_job_output("bad", self.queue, self.logs)
                self.assertIsNone(snapshot["source"])
                self.assertEqual(snapshot["text"], "")
        first = self.log("bad", "old output", "first")
        latest = self.log("bad", "new output", "latest")
        os.utime(first, (1000, 1000))
        os.utime(latest, (2000, 2000))
        self.assertEqual(live.read_job_output("bad", self.queue, self.logs)["text"], "new output")
        self.receipt("failed", "bad", result={"logFile": str(first)})
        self.assertEqual(live.read_job_output("bad", self.queue, self.logs)["text"], "old output")
        self.receipt("queued", "pending")
        self.log("pending", "previous attempt")
        snapshot = live.read_job_output("pending", self.queue, self.logs)
        self.assertIsNone(snapshot["source"])
        self.assertEqual(snapshot["note"], "Waiting to run.")

    def serve(self, host="127.0.0.1"):
        httpd = ThreadingHTTPServer(("127.0.0.1", 0),
                                    server.make_handler(self.root, self.queue, self.logs, host=host))
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        return httpd.server_port

    def request(self, port, path, host="127.0.0.1", method="GET"):
        conn = HTTPConnection("127.0.0.1", port, timeout=3)
        try:
            conn.request(method, path, headers={"Host": host})
            response = conn.getresponse()
            return response.status, dict(response.getheaders()), response.read().decode()
        finally:
            conn.close()

    def test_running_job_shows_its_role_and_the_terminal_view(self):
        self.receipt("claimed", "building", _claim={"evidence": {"herdrAgent": "building-builder"}})
        facts = {"Model": "qwen4 ready"}
        self.assertEqual(live.list_jobs(self.queue, self.logs)["jobs"][0]["step"], "builder, step 2 of 4")
        with patch.object(live, "system", return_value=facts), \
                patch.object(live, "read_job_output", return_value={"text": "one\n\ntwo"}):
            frame = live.screen(self.queue, self.logs)
        self.assertRegex(frame, r"ACTIVE\n  running +started \d\d:\d\d, running \d+m \d\ds +building")
        for expected in ("qwen4 ready", "1 running", "builder, step 2 of 4", "one\ntwo"):
            self.assertIn(expected, frame)

    def test_system_reports_a_model_that_is_still_loading(self):
        class Health:
            def __enter__(self): return self
            def __exit__(self, *_): pass
            def read(self, *_): return b'{"model": "qwen4", "loaded": false}'
        with patch.object(live.urllib.request, "urlopen", return_value=Health()), \
                patch.object(live.voice, "whisper_status", return_value=[{"port": 8766, "ok": True}]), \
                patch.object(live, "_output", return_value=""):
            facts = live.system(self.queue)
        self.assertEqual((facts["Model"], facts["Dictation"], facts["Wall"]),
                         ("qwen4 loading", "CPU Whisper ready", "not running"))

    def test_http_routes_and_host_guard(self):
        self.receipt("done", "finished")
        self.log("finished", "final output")
        port = self.serve()
        for path in ("/live", "/live/"):
            status, headers, html = self.request(port, path, host="gaming-1.example-tailnet.ts.net")
            self.assertEqual(status, 200)
            self.assertEqual(headers["Content-Type"], "text/html; charset=utf-8")
            self.assertIn("Pi Swarm Live Terminal", html)
            self.assertIn("name=\"viewport\"", html)
        status, headers, body = self.request(port, "/live/api/jobs")
        self.assertEqual(status, 200)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(json.loads(body)["counts"]["done"], 1)
        status, _, body = self.request(port, "/live/api/output?id=finished")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["text"], "final output")
        for query in ("", "?id=", "?id=%2e%2e%2foutside", "?id=finished&id=another"):
            self.assertEqual(self.request(port, "/live/api/output" + query)[0], 400)
        self.assertEqual(self.request(port, "/live/api/output?id=missing")[0], 404)
        self.assertEqual(self.request(port, "/live/api/jobs", host="evil.example")[0], 403)
        self.assertEqual(self.request(port, "/live/api/jobs", method="POST")[0], 404)
        self.assertEqual(self.request(self.serve(host="0.0.0.0"), "/live/api/jobs")[0], 403)


if __name__ == "__main__":
    unittest.main()
