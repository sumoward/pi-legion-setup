import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import socket
from socketserver import ThreadingUnixStreamServer
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from wsl import pi_local


class FreeModeTest(unittest.TestCase):
    def test_profile_checks_exact_residency(self):
        for profile, payloads in {
            "basalt": [{"/v1/models": {"data": [{"id": "qwen4"}]}, "/health": {"loaded": True}},
                       {"/v1/models": {"data": [{"id": "wrong"}]}, "/health": {"loaded": True}}],
            "ollama": [{"/api/ps": {"models": [{"name": "qwen3.5:9b", "size_vram": 1}]}},
                       {"/api/ps": {"models": [{"name": "qwen3.5:9b", "size_vram": 0}]}}],
        }.items():
            for index, payload in enumerate(payloads):
                with patch.object(pi_local, "profile_json", side_effect=lambda _, path: payload[path]):
                    if index:
                        with self.assertRaisesRegex(ValueError, "expected only resident"):
                            pi_local.verify_profile(profile)
                    else:
                        pi_local.verify_profile(profile)

    def test_unavailable_profile_refuses_to_launch(self):
        with patch.object(sys, "argv", ["pi_local.py", "ollama", "--headless"]), \
                patch.object(pi_local, "local_dependencies"), \
                patch.object(pi_local, "verify_profile", side_effect=ConnectionRefusedError()), \
                patch.object(pi_local, "launch") as launch:
            self.assertEqual(pi_local.main(), pi_local.PROFILE_UNAVAILABLE)
            launch.assert_not_called()

    def test_headless_and_role_arguments_remain_inside_boundary(self):
        argv = pi_local.sandbox("bwrap", "/trusted/pi", "/trusted/node", "/worktree", "/bridge",
                               "/new/models.json", "ollama", False, system_prompt="/new/role.txt",
                               lead_strict=True, prompt="--provider cloud")
        boundary = argv.index("--")
        self.assertIn("--clearenv", argv[:boundary])
        role = argv.index("/new/role.txt")
        self.assertEqual(argv[role - 1:role + 2], ["--ro-bind", "/new/role.txt", "/home/pi/role.txt"])
        worktree = argv.index("/worktree")
        self.assertEqual(argv[worktree - 1], "--ro-bind")
        self.assertEqual(argv[argv.index("--tools") + 1], "read,bash,grep,find,ls")
        self.assertIn("--no-extensions", argv[boundary:])
        self.assertEqual(argv[-3:], ["json", "--print", "Task instructions:\n--provider cloud"])

    def test_only_selected_provider_and_model_are_written(self):
        for profile, (port, model) in pi_local.PROFILES.items():
            config = pi_local.select_model(profile)
            self.assertEqual(list(config["providers"]), [profile])
            provider = config["providers"][profile]
            self.assertEqual(provider["baseUrl"], f"http://127.0.0.1:{port}/v1")
            self.assertEqual([entry["id"] for entry in provider["models"]], [model])
            self.assertNotIn("MOONSHOT", json.dumps(config))

    def test_pi_only_appears_inside_fail_closed_sandbox(self):
        args = pi_local.sandbox("bwrap", "/trusted/pi", "/trusted/node", "/worktree",
                                "/only/bridge", "/new/models.json", "basalt", False)
        boundary = args.index("--")
        self.assertIn("--unshare-all", args[:boundary])
        self.assertIn("--disable-userns", args[:boundary])
        self.assertIn("--clearenv", args[:boundary])
        self.assertNotIn("/mnt/c", args[:boundary])
        self.assertNotIn("/init", args[:boundary])
        self.assertIn("errno.ENETUNREACH", args[boundary + 3])
        self.assertIn("set -eu", args[boundary + 3])
        self.assertIn("--no-extensions", args[boundary:])
        self.assertEqual(args[-2:], ["--models", "basalt/qwen4"])

    def test_sandbox_exposes_bin_shebangs_via_mounted_usr(self):
        args = pi_local.sandbox("bwrap", "/trusted/pi", "/trusted/node", "/worktree",
                                "/only/bridge", "/new/models.json", "basalt", False)
        symlink = args.index("--symlink")
        self.assertEqual(args[symlink + 1:symlink + 3], ["usr/bin", "/bin"])

    def test_linked_worktree_mounts_only_absolute_common_metadata_read_only(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory).resolve()
            main = home / "primary"
            worktree = home / "linked"

            def git(*args):
                subprocess.run(["git", *args], check=True, capture_output=True)

            git("init", str(main))
            git("-C", str(main), "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                "commit", "--allow-empty", "-m", "initial")
            git("-C", str(main), "worktree", "add", "--detach", str(worktree))

            with patch.object(pi_local.Path, "home", return_value=home):
                self.assertEqual(pi_local.linked_git_mount(main), [])
                mount = pi_local.linked_git_mount(worktree)
            common = str(main / ".git")
            self.assertEqual(mount, ["--ro-bind", common, common])
            args = pi_local.sandbox("bwrap", "/trusted/pi", "/trusted/node", worktree,
                                    "/only/bridge", "/new/models.json", "basalt", False, mount)
            self.assertLess(args.index(common), args.index("--"))

    def test_relay_denies_other_endpoints_models_and_redirects(self):
        requests = []

        class Backend(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                requests.append((self.path, body["model"], self.headers.get("Authorization")))
                if body.get("redirect"):
                    self.send_response(302)
                    self.send_header("Location", "https://example.invalid/")
                else:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                if not body.get("redirect"):
                    self.wfile.write(b"data: mock\n\n")

        def run(server):
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            self.addCleanup(server.server_close)
            self.addCleanup(thread.join)
            self.addCleanup(server.shutdown)

        backend = ThreadingHTTPServer(("127.0.0.1", 0), Backend)
        run(backend)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / "backend.sock"
        run(ThreadingUnixStreamServer(str(path), pi_local.relay(backend.server_port, "qwen4")))

        class SocketConnection(http.client.HTTPConnection):
            def connect(self):
                self.sock = socket.socket(socket.AF_UNIX)
                self.sock.settimeout(3)
                self.sock.connect(str(path))

        def post(endpoint, model, **fields):
            conn = SocketConnection("127.0.0.1")
            try:
                conn.request("POST", endpoint, json.dumps({"model": model, **fields}),
                             {"Authorization": "not-forwarded"})
                response = conn.getresponse()
                return response.status, response.read()
            finally:
                conn.close()

        endpoint = "/v1/chat/completions"
        self.assertEqual(post("/api/pull", "qwen4")[0], 404)
        self.assertEqual(post(endpoint, "cloud-model")[0], 400)
        self.assertEqual(requests, [])
        self.assertEqual(post(endpoint, "qwen4"), (200, b"data: mock\n\n"))
        self.assertEqual(post(endpoint, "qwen4", redirect=True)[0], 502)
        self.assertEqual(requests, [(endpoint, "qwen4", None)] * 2)

    def test_only_basalt_gets_relay_owned_affinity_stable_per_agent(self):
        payload = json.dumps({"model": "qwen4"}).encode()
        attack_headers = (
            b"X-Session-Affinity: forged\r\nX-Session-Conversations: 0\r\n"
            b"Authorization: not-forwarded\r\nX-Other: not-forwarded\r\n"
        )
        raw = (b"POST /v1/chat/completions HTTP/1.1\r\nHost: example.invalid\r\n" +
               f"Content-Length: {len(payload)}\r\n".encode() + attack_headers + b"\r\n" + payload)

        def post(handler, conn):
            client, server = socket.socketpair()
            with client, server:
                client.sendall(raw)
                client.shutdown(socket.SHUT_WR)
                conn.getresponse.side_effect = OSError
                handler(server, None, None)
            return conn.request.call_args.args[3]

        agent1 = pi_local.relay(8080, "qwen4", basalt=True)
        agent2 = pi_local.relay(8080, "qwen4", basalt=True)
        with patch.object(pi_local.http.client, "HTTPConnection") as connect:
            headers = post(agent1, connect.return_value)
            self.assertEqual(connect.call_args.args, ("127.0.0.1", 8080))
            self.assertEqual(post(agent1, connect.return_value), headers)
            self.assertNotEqual(post(agent2, connect.return_value)["X-Session-Affinity"],
                                headers["X-Session-Affinity"])
            self.assertRegex(headers["X-Session-Affinity"], r"^[0-9a-f]{32}$")
            self.assertEqual(headers["X-Session-Conversations"], "1")
            self.assertEqual(set(headers), {"Content-Type", "X-Session-Affinity", "X-Session-Conversations"})
            for port in (11434, 8081):
                self.assertEqual(post(pi_local.relay(port, "qwen4"), connect.return_value),
                                 {"Content-Type": "application/json"})

    def test_experimental_profile_refuses_before_platform_setup(self):
        for entry in ("wsl/pi_local.py", "scripts/backend_profile.py"):
            result = subprocess.run([sys.executable, pi_local.ROOT / entry, "strata"],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 2)
            self.assertIn("experimental Strata is disabled", result.stderr)
