"""Herdr swarm shape policy: default lead + 3 focused roles; scaling is gated.

Note: this file previously held bare pytest-style functions that `unittest
discover` (the CI runner) never collected; they are now real TestCase
methods so the assertions actually run.
"""
import importlib.util
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "pi_herdr_swarm", ROOT / "wsl" / "pi_herdr_swarm.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

FAKE_HERDR = """#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open(os.environ["HERDR_TEST_CALLS"], "a") as fh:
    fh.write(json.dumps(args) + "\\n")
if args[:2] == ["workspace", "list"]:
    print(json.dumps({"result": {"workspaces": [
        {"label": os.environ.get("PI_HERDR_WORKSPACE", "pi-swarm"), "workspace_id": "ws1"}]}}))
elif args[:2] == ["pane", "list"]:
    print(json.dumps({"result": {"panes": [
        {"label": "shell", "pane_id": "%1", "workspace_id": "ws1"}]}}))
elif args[:2] == ["pane", "split"]:
    print(json.dumps({"result": {"pane": {"pane_id": "%9"}}}))
else:
    print("{}")
"""


class HerdrSwarmRolesTest(unittest.TestCase):
    def test_default_layout_is_lead_plus_3_workers_plus_shell(self):
        self.assertEqual(mod.roles(3), ["lead", "worker1", "worker2", "worker3", "shell"])

    def test_worker_count_configurable(self):
        self.assertEqual(mod.roles(2), ["lead", "worker1", "worker2", "shell"])

    def test_worker_count_floor(self):
        with self.assertRaises(ValueError):
            mod.roles(0)

    def test_scaling_beyond_three_requires_justification(self):
        for missing in (None, "", "   "):
            with self.subTest(justification=missing):
                with self.assertRaises(ValueError) as ctx:
                    mod.roles(4, missing)
                self.assertIn("justification", str(ctx.exception))

    def test_scaling_beyond_three_allowed_with_justification(self):
        self.assertEqual(
            mod.roles(5, "Sharpened plan: two parallel builders need separate panes"),
            ["lead", "worker1", "worker2", "worker3", "worker4", "worker5", "shell"])

    def test_record_justification_appends_reason_to_log(self):
        with tempfile.TemporaryDirectory() as directory:
            log = pathlib.Path(directory) / "nested" / "scale-justifications.log"
            mod.record_justification(4, "two builders need separate panes", path=str(log))
            mod.record_justification(4, "second reason", path=str(log))
            lines = log.read_text().splitlines()
            self.assertEqual(len(lines), 2)
            self.assertIn("workers=4", lines[0])
            self.assertIn("two builders need separate panes", lines[0])
            self.assertIn("second reason", lines[1])


class HerdrSwarmCliTest(unittest.TestCase):
    """End-to-end CLI behaviour against a stubbed herdr binary."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = pathlib.Path(directory.name)
        self.calls = self.home / "herdr-calls"
        self.log = self.home / "scale-justifications.log"
        herdr = self.home / "herdr"
        herdr.write_text(FAKE_HERDR)
        herdr.chmod(0o755)
        self.env = {"PATH": os.environ["PATH"], "HOME": str(self.home),
                    "HERDR_BIN": str(herdr), "HERDR_TEST_CALLS": str(self.calls),
                    "PI_SCALE_LOG": str(self.log), "PI_HERDR_WORKSPACE": "pi-swarm"}

    def run_cli(self, *args):
        return subprocess.run([sys.executable, ROOT / "wsl" / "pi_herdr_swarm.py", *args],
                              capture_output=True, text=True, env=self.env, timeout=15)

    def test_cli_refuses_scaling_without_justification(self):
        result = self.run_cli("--workers", "4")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("justification", result.stderr)
        self.assertFalse(self.calls.exists(), "no herdr command may run for a refused shape")
        self.assertFalse(self.log.exists())

    def test_cli_records_justified_scaling(self):
        result = self.run_cli("--workers", "4", "--justify",
                              "Sharpened plan: two parallel builders need separate panes")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Sharpened plan: two parallel builders need separate panes",
                      self.log.read_text())
        calls = [json.loads(line) for line in self.calls.read_text().splitlines()]
        renamed = [call[-1] for call in calls if call[:2] == ["pane", "rename"]]
        self.assertIn("worker4", renamed)
        self.assertTrue(any(call[:2] == ["pane", "split"] for call in calls))


if __name__ == "__main__":
    unittest.main()