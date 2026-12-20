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
    def test_missing_token_uses_proxy_validation(self):
        env = os.environ.copy()
        env.pop("WHISPER_AUTH_TOKEN", None)
        result = subprocess.run(["bash", ROOT / "config/services/run-all.sh"],
                                capture_output=True, text=True, env=env, timeout=5)
        self.assertEqual(result.returncode, 2)
        self.assertIn("WHISPER_AUTH_TOKEN env var must be set", result.stderr)
