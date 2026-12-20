"""Verify launcher argument handling without starting a real Herdr or Whisper service."""
import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]


class HerdrLauncherTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = pathlib.Path(directory.name)
        self.launcher = self.path / "herdr-launch.sh"
        shutil.copy2(ROOT / "bin" / self.launcher.name, self.launcher)
        self.binary = self.path / "herdr"
        self.binary.write_text('#!/bin/bash\nprintf "%s\\n" "${HERDR_CONFIG_PATH:-}" "$@"\n')
        self.binary.chmod(0o755)
        self.env = os.environ.copy()
        self.env.pop("HERDR_CONFIG_PATH", None)

    def launch(self, *args):
        return subprocess.run([self.launcher, *args], capture_output=True, text=True,
                              env=self.env, timeout=5)

    def test_default_and_positional_session(self):
        for args, session in (([], "view-wall"), (["custom"], "custom")):
            result = self.launch(*args)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.splitlines(), ["", "--session", session])

    def test_named_session_and_config_override(self):
        config = self.path / "my config.toml"
        config.touch()
        result = self.launch("--session", "custom", "-c", str(config))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [str(config), "--session", "custom"])

    def test_missing_session_argument_is_rejected(self):
        result = self.launch("--session")
        self.assertEqual(result.returncode, 2)
        self.assertIn("needs a session name", result.stderr)

    def test_version_uses_installed_binary_and_fails_if_missing(self):
        result = self.launch("--version")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ["", "--version"])
        self.binary.unlink()
        self.assertEqual(self.launch("--version").returncode, 2)
        self.assertEqual(self.launch("--help").returncode, 0)


class WhisperLauncherTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = pathlib.Path(directory.name)
        python = path / "python3"
        python.write_text('#!/bin/bash\nprintf "%s\\n" "$@"\n')
        python.chmod(0o755)
        self.env = {"PATH": os.pathsep.join((str(path), os.defpath))}

    def launch(self, **variables):
        return subprocess.run(["bash", ROOT / "config/services/run-all.sh"],
                              capture_output=True, text=True,
                              env=self.env | variables, timeout=5)

    def test_missing_token_is_rejected(self):
        env = os.environ.copy()
        env.pop("WHISPER_AUTH_TOKEN", None)
        result = subprocess.run(["bash", ROOT / "config/services/run-all.sh"],
                                capture_output=True, text=True, env=env, timeout=5)
        self.assertEqual(result.returncode, 2)
        self.assertIn("WHISPER_AUTH_TOKEN env var must be set", result.stderr)

    def test_short_token_is_rejected_before_startup(self):
        result = self.launch(WHISPER_AUTH_TOKEN="x" * 31)
        self.assertEqual(result.returncode, 2)
        self.assertIn("WHISPER_AUTH_TOKEN env var must be set", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_disallowed_or_invalid_host_is_rejected_before_startup(self):
        outside_cgnat = [f"100.{second}.1.1" for second in (63, 128)]
        for host in ("0.0.0.0", "127.example.invalid", "127.0.0.256", *outside_cgnat):
            with self.subTest(host=host):
                result = self.launch(WHISPER_AUTH_TOKEN="x" * 32, WHISPER_PROXY_HOST=host)
                self.assertEqual(result.returncode, 2)
                self.assertIn("WHISPER_PROXY_HOST must be", result.stderr)
                self.assertEqual(result.stdout, "")

    def test_allowed_hosts_and_defaults_are_forwarded(self):
        cgnat_edges = [f"100.{second}.1.1" for second in (64, 127)]
        for host in ("", "localhost", "127.1.2.3", *cgnat_edges):
            with self.subTest(host=host):
                result = self.launch(WHISPER_AUTH_TOKEN="x" * 32, WHISPER_PROXY_HOST=host)
                self.assertEqual(result.returncode, 0, result.stderr)
                script, *args = result.stdout.splitlines()
                self.assertEqual(pathlib.Path(script).resolve(), ROOT / "scripts/whisper_proxy.py")
                self.assertEqual(args, ["--host", host or "127.0.0.1", "--port", "8766",
                                        "--upstream", "http://127.0.0.1:8765"])
