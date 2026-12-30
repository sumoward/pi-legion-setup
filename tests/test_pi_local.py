import http.client
import importlib.util
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shutil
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
    def test_bounded_turns_fail_closed_until_trusted_guard_is_loaded(self):
        with tempfile.TemporaryDirectory() as directory:
            limits = Path(directory)
            unguarded = pi_local.RoleBudget("lead", limits)
            self.assertFalse(unguarded.permit_turn())
            self.assertEqual(unguarded.stopped(), "role guard did not load")
            (limits / "ready").touch()
            for role, (turns, tools, _) in pi_local.ROLE_LIMITS.items():
                with self.subTest(role=role):
                    budget = pi_local.RoleBudget(role, limits)
                    self.assertTrue(all(budget.permit_turn() for _ in range(turns)))
                    self.assertFalse(budget.permit_turn())
                    self.assertEqual(budget.stopped(), "turn ceiling")
                    argv = pi_local.sandbox("bwrap", "/pi", "/node", "/tree", "/bridge", "/config",
                                            "basalt", False, prompt="Bound", budget=budget)
                    self.assertIn("--no-extensions", argv)
                    self.assertEqual(argv[-2:], ["--extension", "/home/pi/role-limits.mjs"])
                    self.assertEqual(argv[argv.index("PI_MAX_ROLE_TOOLS") + 1], str(tools))

    def test_extension_stops_before_excess_tools_and_on_failure_or_no_progress(self):
        script = r"""
import assert from "node:assert/strict";
import fs from "node:fs";
import { syncBuiltinESMExports } from "node:module";
const markers = new Map();
fs.writeFileSync = (file, text) => markers.set(file, text);
syncBuiltinESMExports();
let message;
console.error = (text) => { message = text; };
const { default: roleLimits } = await import(process.argv[1]);
function fixture(maxTools) {
  process.env.PI_MAX_ROLE_TOOLS = String(maxTools);
  const hooks = new Map();
  markers.clear();
  roleLimits({ on: (name, callback) => hooks.set(name, callback) });
  assert.ok(markers.has("/limits/ready"));
  let aborted = 0;
  const ctx = { abort: () => aborted++ };
  return {
    call: (x) => hooks.get("tool_call")({ toolName: "read", input: { path: x } }, ctx),
    result: (isError) => hooks.get("tool_result")({ isError }, ctx),
    check(reason) {
      assert.equal(aborted, 1);
      assert.ok(markers.has("/limits/stopped"));
      assert.equal(message, "Role handoff: " + reason);
      assert.equal(this.call("new").block, true);
    },
  };
}
let f = fixture(2);
assert.equal(f.call("a"), undefined);
assert.equal(f.call("b"), undefined);
assert.equal(f.call("c").block, true);
f.check("tool ceiling");
f = fixture(10);
f.call("a");
f.call("a");
assert.equal(f.call("a").block, true);
f.check("no progress: repeated identical tool call");
f = fixture(10);
f.result(true);
f.result(false);
f.result(true);
assert.equal(markers.has("/limits/stopped"), false);
f.result(true);
f.check("repeated tool failure");
"""
        extension = Path(pi_local.__file__).with_name("pi_role_limits.mjs").resolve().as_uri()
        subprocess.run(["node", "--input-type=module", "-e", script, extension], check=True, timeout=10)

    def test_role_time_ceiling_stops_a_silent_runner(self):
        with tempfile.TemporaryDirectory() as directory:
            budget = pi_local.RoleBudget("lead", Path(directory))
            budget.seconds = 0.05
            cmd = [sys.executable, "-c", "import time; time.sleep(10)"]
            self.assertEqual(pi_local.run_headless(cmd, budget), pi_local.ROLE_STOPPED)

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

    def test_basalt_wakes_expected_model_and_waits_for_readiness(self):
        models = {"data": [{"id": "qwen4"}]}
        unloaded = {"loaded": False}
        with patch.object(pi_local, "profile_json", side_effect=[
            models, unloaded, unloaded, {"loaded": True}, models,
        ]) as probe, patch.object(pi_local.time, "sleep") as sleep, \
                patch.object(pi_local.http.client, "HTTPConnection") as connection:
            pi_local.verify_profile("basalt")
        connection.assert_called_once_with("127.0.0.1", 8080, timeout=60)
        client = connection.return_value
        client.request.assert_called_once()
        method, path, body, headers = client.request.call_args.args
        self.assertEqual((method, path), ("POST", "/v1/chat/completions"))
        self.assertEqual(json.loads(body), {"model": "qwen4", "max_tokens": 1,
                                           "messages": [{"role": "user", "content": "ping"}]})
        self.assertEqual(headers, {"Content-Type": "application/json"})
        client.getresponse.return_value.close.assert_called_once()
        client.close.assert_called_once()
        sleep.assert_called_once()
        self.assertEqual([call.args[1] for call in probe.call_args_list],
                         ["/v1/models", "/health", "/health", "/health", "/v1/models"])

    def test_basalt_still_unloaded_after_wake_is_unavailable(self):
        for error in (None, TimeoutError):
            with self.subTest(error=error), patch.object(pi_local, "profile_json", side_effect=[
                {"data": [{"id": "qwen4"}]}, {"loaded": False}, {"loaded": False},
            ]), patch.object(pi_local, "time") as clock, \
                    patch.object(pi_local.http.client, "HTTPConnection") as connection:
                clock.monotonic.side_effect = [0, 59.9, 59.9, 60]
                client = connection.return_value
                client.getresponse.side_effect = error
                client.getresponse.return_value.status = 503
                with self.assertRaisesRegex(ValueError, "^expected only resident basalt/qwen4$"):
                    pi_local.verify_profile("basalt")
                client.request.assert_called_once()
                client.close.assert_called_once()
                self.assertLessEqual(clock.sleep.call_args.args[0], 0.1 + 1e-9)

    def test_basalt_ready_after_wake_timeout_is_not_held(self):
        models = {"data": [{"id": "qwen4"}]}
        with patch.object(pi_local, "profile_json", side_effect=[
            models, {"loaded": False}, {"loaded": True}, models,
        ]) as probe, patch.object(pi_local, "time") as clock, \
                patch.object(pi_local, "wake_basalt", side_effect=TimeoutError) as wake:
            clock.monotonic.side_effect = [0, pi_local.BASALT_WAKE_TIMEOUT_SEC]
            pi_local.verify_profile("basalt")
            wake.assert_called_once_with(8080, "qwen4", timeout=pi_local.BASALT_WAKE_TIMEOUT_SEC)
            clock.sleep.assert_not_called()
        self.assertEqual([call.args[1] for call in probe.call_args_list],
                         ["/v1/models", "/health", "/health", "/v1/models"])

    def test_basalt_does_not_wake_wrong_or_missing_model(self):
        for rows in ([], [{"id": "wrong"}]):
            with self.subTest(rows=rows), patch.object(pi_local, "profile_json", side_effect=[
                {"data": rows}, {"loaded": False},
            ]), patch.object(pi_local.http.client, "HTTPConnection") as connection:
                with self.assertRaisesRegex(ValueError, "^expected only resident basalt/qwen4$"):
                    pi_local.verify_profile("basalt")
                connection.assert_not_called()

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
        self.assertIn("--unshare-user", args[:boundary])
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

    def test_user_socat_is_bound_over_usr_bin_socat(self):
        args = pi_local.sandbox("bwrap", "/trusted/pi", "/trusted/node", "/worktree",
                                "/only/bridge", "/new/models.json", "basalt", False,
                                socat="/home/sumow/bin/socat")
        idx = args.index("/home/sumow/bin/socat")
        self.assertEqual(args[idx - 1:idx + 2],
                         ["--ro-bind", "/home/sumow/bin/socat", "/usr/bin/socat"])
        self.assertLess(idx, args.index("--"))

    def test_workspace_mask_args_masks_denied_entries_only(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            self.assertEqual(pi_local.workspace_mask_args(workspace, "/private/empty-mask"), [])
            (workspace / ".ssh").mkdir()
            (workspace / ".env").write_text("TOKEN=real")
            (workspace / ".env.example").write_text("TOKEN=")
            (workspace / "server.pem").write_text("PRIVATE KEY")
            (workspace / "notes.txt").touch()
            self.assertEqual(pi_local.workspace_mask_args(workspace, "/private/empty-mask"),
                             ["--ro-bind", "/private/empty-mask", "/workspace/.env",
                              "--tmpfs", "/workspace/.ssh",
                              "--ro-bind", "/private/empty-mask", "/workspace/server.pem"])

    def test_workspace_mask_args_mask_nested_secrets_but_not_source_files(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            for name in ("app/config/.env", "app/deploy/server.key", "app/credentials.json",
                         "app/secret_scan.py", "app/credentials.ts", "app/.env.example",
                         "app/node_modules/pkg/test.pem", "app/.aws/config", ".venv/lib/cacert.pem"):
                path = workspace / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("fixture")
            (workspace / "app/link.pem").symlink_to("credentials.json")
            masks = pi_local.workspace_mask_args(workspace, "/mask")
            self.assertEqual({arg for arg in masks if arg.startswith("/workspace")},
                             {"/workspace/app/config/.env", "/workspace/app/deploy/server.key",
                              "/workspace/app/credentials.json", "/workspace/app/.aws"})
            self.assertEqual(masks[masks.index("/workspace/app/.aws") - 1], "--tmpfs")

    def test_job_cannot_replace_the_git_entry_the_host_trusts(self):
        with tempfile.TemporaryDirectory() as directory:
            tree = Path(directory)
            (tree / ".git").write_text("gitdir: /elsewhere\n")
            def build(**options):
                return pi_local.sandbox("bwrap", "/pi", "/node", tree, "/bridge", "/config", "basalt",
                                        False, **options)
            argv = build()
            at = argv.index("/workspace/.git")
            self.assertEqual(argv[at - 2:at + 1], ["--ro-bind", str(tree / ".git"), "/workspace/.git"])
            self.assertGreater(at, argv.index("/workspace"))
            self.assertNotIn("/workspace/.git", build(lead_strict=True))  # already read-only

    def test_workspace_mask_args_match_sandbox_policy_classifier(self):
        # Allowed env templates and lookalikes stay visible; every policy-
        # denied top-level name is masked, case-insensitively.
        allowed = [".env.dist", ".env.EXAMPLE", ".env.sample", ".env.template",
                   ".envrc", ".envfoo", "notes.txt", ".config"]
        denied_files = [".env", ".ENV", ".env.local", "server.pem", "SERVER.PEM",
                        "id_rsa", "id_ecdsa.pub", "credentials.json", "mysecret.txt",
                        ".netrc", "host.netrc", ".npmrc", ".pypirc", "auth.json",
                        "cookies.sqlite", "login data", "vault.kdbx", "cert.pfx",
                        "store.keystore", "api_token", "api_token.txt", "token.json",
                        ".git-credentials"]
        denied_dirs = [".ssh", ".aws", ".gnupg", ".azure", ".kube", ".docker",
                       "keyrings", ".password-store"]
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            for name in allowed + denied_files:
                (workspace / name).touch()
            for name in denied_dirs:
                (workspace / name).mkdir()
            masks = pi_local.workspace_mask_args(workspace, "/private/empty-mask")
            masked, index = set(), 0
            while index < len(masks):
                if masks[index] == "--tmpfs":
                    masked.add(masks[index + 1]); index += 2
                else:
                    self.assertEqual(masks[index:index + 2],
                                     ["--ro-bind", "/private/empty-mask"])
                    masked.add(masks[index + 2]); index += 3
            self.assertEqual(masked, {f"/workspace/{name}"
                                      for name in denied_files + denied_dirs})
            # Parity with the policy module itself, when it is in the tree.
            policy_path = pi_local.ROOT / "swarm-history" / "sandbox_policy.py"
            if policy_path.is_file():
                spec = importlib.util.spec_from_file_location("sandbox_policy", policy_path)
                policy = importlib.util.module_from_spec(spec)
                sys.modules[spec.name] = policy  # dataclasses look the module up
                try:
                    spec.loader.exec_module(policy)
                finally:
                    sys.modules.pop(spec.name, None)
                for name in allowed + denied_files + denied_dirs:
                    with self.subTest(name=name):
                        self.assertEqual(policy.is_denied_read(workspace / name)[0],
                                         f"/workspace/{name}" in masked)

    def test_workspace_mask_args_never_mount_through_symlinks(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace = root / "tree"
            workspace.mkdir()
            outside = root / "outside.env"
            outside.write_text("TOKEN=real")
            (workspace / ".env").symlink_to(outside)          # target unmounted: dangles, no mask
            (workspace / ".ssh").symlink_to(root)             # ditto for a directory link
            (workspace / ".env.local").symlink_to("missing")  # dangling everywhere: no mask
            (workspace / "config.txt").write_text("TOKEN=real")
            (workspace / "credentials").symlink_to("config.txt")  # mask validated destination
            (workspace / "realdir").mkdir()
            (workspace / ".docker").symlink_to("realdir")
            self.assertEqual(pi_local.workspace_mask_args(workspace, "/private/empty-mask"),
                             ["--tmpfs", "/workspace/realdir",
                              "--ro-bind", "/private/empty-mask", "/workspace/config.txt"])

    def test_workspace_mask_args_resolve_links_in_sandbox_layout(self):
        # A denied link storing the host worktree path dangles inside the
        # sandbox (worktree bound at /workspace, fresh /tmp), so its allowed
        # target must stay directly readable; only links that reach a
        # workspace path in the sandbox layout mask that destination.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)

            def tree(name):
                workspace = root / name
                (workspace / "build" / "docker").mkdir(parents=True)
                (workspace / "build" / "docker" / "Dockerfile").write_text("FROM scratch")
                (workspace / "config.txt").write_text("TOKEN=real")
                return workspace

            dangling = tree("tree")
            (dangling / ".docker").symlink_to(dangling / "build" / "docker")
            (dangling / "credentials").symlink_to(dangling / "config.txt")
            (dangling / ".kube").symlink_to("../tree/build/docker")
            (dangling / "sub").mkdir()
            (dangling / "sub" / "link").symlink_to(dangling / "config.txt")
            (dangling / ".env").symlink_to("sub/link")
            self.assertEqual(pi_local.workspace_mask_args(dangling, "/private/empty-mask"), [])

            reachable = tree("reachable")
            (reachable / ".docker").symlink_to("/workspace/build/docker")
            (reachable / ".kube").symlink_to("../workspace/build/docker")
            (reachable / "sub").mkdir()
            (reachable / "sub" / "link").symlink_to("/workspace/config.txt")
            (reachable / "credentials").symlink_to("sub/link")
            self.assertEqual(pi_local.workspace_mask_args(reachable, "/private/empty-mask"),
                             ["--tmpfs", "/workspace/build/docker",
                              "--ro-bind", "/private/empty-mask", "/workspace/config.txt"])

    def test_masked_files_read_empty_and_env_symlink_does_not_block_bwrap(self):
        bwrap = shutil.which("bwrap", path="/usr/bin")
        if not bwrap:
            self.skipTest("bwrap not installed")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace = root / "tree"
            workspace.mkdir()
            (workspace / ".env").write_text("TOKEN=real")
            (workspace / ".env.dist").write_text("TOKEN=template")
            outside = root / "outside.env"
            outside.write_text("TOKEN=real")
            (workspace / ".env.local").symlink_to(outside)
            (workspace / "config.txt").write_text("TOKEN=real")
            (workspace / "credentials").symlink_to("config.txt")
            (workspace / ".docker").mkdir()
            (workspace / ".docker" / "config.json").write_text("{}")
            (workspace / "build" / "docker").mkdir(parents=True)
            (workspace / "build" / "docker" / "Dockerfile").write_text("FROM scratch")
            # Absolute host path: dangles in the sandbox, target stays visible.
            (workspace / ".kube").symlink_to(workspace / "build" / "docker")
            mask_file = root / "empty-mask"
            mask_file.write_bytes(b"")
            masks = pi_local.workspace_mask_args(workspace, mask_file)
            script = (
                "import os\n"
                "assert open('/workspace/.env').read() == ''\n"
                "assert open('/workspace/.env.dist').read() == 'TOKEN=template'\n"
                "assert open('/workspace/config.txt').read() == ''\n"
                "assert os.listdir('/workspace/.docker') == []\n"
                "assert open('/workspace/build/docker/Dockerfile').read() == 'FROM scratch'\n"
                "try:\n"
                "    os.listdir('/workspace/.kube')\n"
                "except OSError:\n"
                "    pass\n"
                "else:\n"
                "    raise AssertionError('host-path link resolved in sandbox')\n"
                "try:\n"
                "    open('/workspace/.env.local').read()\n"
                "except OSError:\n"
                "    pass\n"
                "else:\n"
                "    raise AssertionError('outside env symlink readable')\n"
            )
            argv = [bwrap, "--unshare-user", "--clearenv", "--dev", "/dev",
                    "--ro-bind", "/usr", "/usr", "--symlink", "usr/bin", "/bin",
                    "--ro-bind-try", "/lib", "/lib", "--ro-bind-try", "/lib64", "/lib64",
                    "--tmpfs", "/tmp", "--bind", str(workspace), "/workspace", *masks,
                    "--chdir", "/workspace", "--", "/usr/bin/python3", "-c", script]
            probe = subprocess.run([*argv[:argv.index("--bind")], "--", "/usr/bin/true"],
                                   capture_output=True, text=True)
            if probe.returncode:
                self.skipTest(f"bwrap cannot run here: {probe.stderr.strip()}")
            result = subprocess.run(argv, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_sandbox_mask_args_sit_after_workspace_bind(self):
        masks = ["--ro-bind", "/private/empty-mask", "/workspace/.env", "--tmpfs", "/workspace/.ssh"]
        argv = pi_local.sandbox("bwrap", "/trusted/pi", "/trusted/node", "/worktree",
                                "/bridge", "/models.json", "basalt", False, mask_args=masks)
        bind = argv.index("/workspace")
        self.assertEqual(argv[bind - 2:bind], ["--bind", "/worktree"])
        self.assertEqual(argv[bind + 1:bind + 1 + len(masks)], masks)
        self.assertEqual(argv[bind + 1 + len(masks)], "--chdir")

    def test_empty_mask_args_leave_sandbox_argv_unchanged(self):
        argv = pi_local.sandbox("bwrap", "/trusted/pi", "/trusted/node", "/worktree",
                                "/bridge", "/models.json", "basalt", False)
        self.assertEqual(pi_local.sandbox("bwrap", "/trusted/pi", "/trusted/node", "/worktree",
                                          "/bridge", "/models.json", "basalt", False, mask_args=()),
                         argv)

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

    def test_upstream_429_refunds_turns_and_is_not_a_role_ceiling(self):
        payload = json.dumps({"model": "qwen4"}).encode()
        raw = (b"POST /v1/chat/completions HTTP/1.1\r\nHost: localhost\r\n" +
               f"Content-Length: {len(payload)}\r\n\r\n".encode() + payload)
        with tempfile.TemporaryDirectory() as directory:
            limits = Path(directory)
            (limits / "ready").touch()
            budget = pi_local.RoleBudget("lead", limits)
            budget.turn_limit = 1
            rate_limited = threading.Event()
            handler = pi_local.relay(8080, "qwen4", basalt=True, budget=budget, rate_limited=rate_limited)

            def post():
                client, server = socket.socketpair()
                with client, server:
                    client.sendall(raw)
                    client.shutdown(socket.SHUT_WR)
                    handler(server, None, None)
                    return client.recv(4096).splitlines()[0]

            unsuccessful = [sys.executable, "-c", "raise SystemExit(1)"]
            with patch.object(pi_local.http.client, "HTTPConnection") as connect:
                upstream = connect.return_value.getresponse.return_value
                upstream.status = 429
                upstream.getheader.return_value = "application/json"
                upstream.read1.return_value = b""
                for _ in range(3):
                    self.assertIn(b"429", post())
                    self.assertTrue(rate_limited.is_set())
                    self.assertEqual(budget.turns, 0)
                self.assertEqual(connect.call_count, 3)
                self.assertIsNone(budget.stopped())
                self.assertEqual(pi_local.run_headless(unsuccessful, budget, rate_limited),
                                 pi_local.BACKEND_OVERLOADED)

                upstream.status = 200
                self.assertIn(b"200", post())
                self.assertFalse(rate_limited.is_set())
                self.assertEqual(budget.turns, 1)
                self.assertEqual(pi_local.run_headless(unsuccessful, budget, rate_limited), 1)
                self.assertIn(b"403", post())   # out of turns: not throttling
                self.assertFalse(rate_limited.is_set())
                self.assertEqual(connect.call_count, 4)
                self.assertEqual(pi_local.run_headless(unsuccessful, budget, rate_limited), pi_local.TURN_BUDGET)

    def test_a_refused_turn_says_why_and_not_to_retry(self):
        payload = json.dumps({"model": "qwen4"}).encode()
        raw = (b"POST /v1/chat/completions HTTP/1.1\r\nHost: localhost\r\n" +
               f"Content-Length: {len(payload)}\r\n\r\n".encode() + payload)
        for guard, kind in ((True, "turn_budget_exhausted"), (False, "role_stopped")):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as directory:
                if guard:
                    (Path(directory) / "ready").touch()
                budget = pi_local.RoleBudget("lead", Path(directory))
                budget.turn_limit = 0
                client, server = socket.socketpair()
                with client, server:
                    client.sendall(raw)
                    client.shutdown(socket.SHUT_WR)
                    pi_local.relay(8080, "qwen4", budget=budget)(server, None, None)
                    head, _, body = client.recv(4096).partition(b"\r\n\r\n")
                self.assertIn(b" 403 ", head.splitlines()[0])
                self.assertEqual(json.loads(body)["error"]["type"], kind)
                rc = pi_local.run_headless([sys.executable, "-c", "pass"], budget)
                self.assertEqual(rc, pi_local.TURN_BUDGET if guard else pi_local.ROLE_STOPPED)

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
