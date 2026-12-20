from contextlib import redirect_stdout
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock

from scripts import swarm_doctor


class SwarmDoctorTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 20, 9, 8, 7, tzinfo=timezone.utc)
        self.outputs = {
            "ss": "",
            "powershell.exe": json.dumps({"listeners": [{"address": "127.0.0.1", "port": 8080}],
                                          "userProfile": "C:\\Users\\operator"}),
            "systemctl": "active\n",
            "nvidia-smi": "12227, 11000, 1227\n",
            "wslpath": "/mnt/c/Users/operator\n",
        }
        self.files = {
            Path("/proc/meminfo"): "MemTotal:       12345 kB\nSwapTotal:       2048 kB\n",
            Path("/mnt/c/Users/operator/.wslconfig"): "[wsl2]\nmemory=16GB\nprocessors=8\n",
            Path("switch.jsonl"): '{"event":"active","profile":"basalt"}\n',
        }
        self.calls = []

    def run_command(self, argv, **kwargs):
        self.calls.append((argv, kwargs))
        value = self.outputs[argv[0]]
        if isinstance(value, Exception):
            raise value
        if isinstance(value, tuple):
            return subprocess.CompletedProcess(argv, *value)
        return subprocess.CompletedProcess(argv, 0, value, "")

    def read(self, path):
        if path not in self.files:
            raise FileNotFoundError(path)
        return self.files[path]

    def doctor(self, *args):
        with tempfile.TemporaryDirectory() as temp, redirect_stdout(io.StringIO()) as out:
            code = swarm_doctor.main(["--json", "--log-dir", temp, *args], run=self.run_command,
                                     read=self.read, now=self.now)
            paths = list(Path(temp).iterdir())
            self.assertEqual([path.name for path in paths], ["swarm-doctor-20261220-090807.log"])
            log = paths[0].read_text(encoding="utf-8")
            self.assertEqual(out.getvalue(), log)
            return code, json.loads(log), log

    def test_success_reads_both_hosts_and_checks_user_timer(self):
        code, report, _ = self.doctor("--profile-evidence", "switch.jsonl")
        self.assertEqual(code, 0)
        checks = report["checks"]
        self.assertEqual(checks["active_profile"]["recorded_profile"], "basalt")
        self.assertEqual(checks["vram"]["gpus"][0]["total_mib"], 12227)
        self.assertEqual(checks["wsl_limits"]["effective_kib"]["MemTotal"], 12345)
        self.assertEqual(checks["wsl_limits"]["configured"]["memory"], "16GB")
        self.assertIn(["systemctl", "--user", "is-active", "pi-supervisor.timer"],
                      [argv for argv, _ in self.calls])
        path = next(kw["env"]["PATH"] for argv, kw in self.calls if argv[0] == "nvidia-smi")
        self.assertTrue(path.startswith(os.environ["PATH"]))
        self.assertIn("/usr/lib/wsl/lib", path.split(os.pathsep))

    def test_unsafe_bindings_and_tool_errors_are_redacted(self):
        token = "sk-" + "x" * 24
        private_key = "-----BEGIN " + "OPENSSH PRIVATE KEY-----\nsecret-block\n-----END OPENSSH PRIVATE KEY-----"
        cgnat = "100." + "64.1.2"
        self.outputs["ss"] = f"LISTEN 0 128 {cgnat}:8765 0.0.0.0:*\n"
        self.outputs["systemctl"] = (1, "", f"error {token}\n{private_key}")
        self.outputs["nvidia-smi"] = FileNotFoundError("nvidia-smi")
        code, report, text = self.doctor()
        self.assertEqual(code, 1)
        for value in (cgnat, token, "secret-block", "PRIVATE KEY-----"):
            self.assertNotIn(value, text)
        checks = report["checks"]
        self.assertFalse(checks["loopback_bindings"]["listeners"]["whisper"][0]["loopback"])
        self.assertIn("nvidia-smi not found", checks["vram"]["detail"])
        self.assertIsNone(checks["active_profile"]["profile"])

    def test_absent_listeners_and_missing_config_do_not_invent_a_profile(self):
        self.outputs["powershell.exe"] = json.dumps({"listeners": [], "userProfile": "C:\\Users\\operator"})
        self.files.pop(Path("/mnt/c/Users/operator/.wslconfig"))
        code, report, _ = self.doctor()
        self.assertEqual(code, 1)
        self.assertFalse(report["checks"]["active_profile"]["ok"])
        self.assertTrue(report["checks"]["loopback_bindings"]["ok"])
        self.assertEqual(report["checks"]["wsl_limits"]["configured"], {})

    def test_backend_health_performs_only_a_loopback_readiness_probe(self):
        request = Mock(return_value={"loaded": True})
        with redirect_stdout(io.StringIO()) as out:
            code = swarm_doctor.main(["--backend-health"], run=self.run_command, read=self.read,
                                     request=request)
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(out.getvalue())["health"]["ok"])
        request.assert_called_once_with("basalt", "/health")

    def test_backend_health_does_not_probe_when_a_binding_is_unsafe(self):
        request = Mock()
        self.outputs["ss"] = "LISTEN 0 128 *:8080 0.0.0.0:*\n"
        with redirect_stdout(io.StringIO()):
            code = swarm_doctor.main(["--backend-health"], run=self.run_command, read=self.read,
                                     request=request)
        self.assertEqual(code, 1)
        request.assert_not_called()
