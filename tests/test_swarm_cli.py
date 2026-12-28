import base64
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock

from scripts import swarm_cli


class SwarmCliTests(unittest.TestCase):
    def call(self, args, **kwargs):
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            rc = swarm_cli.main(args, **kwargs)
        return rc, out.getvalue(), err.getvalue()

    def test_discovery_is_scoped_and_does_not_execute_targets(self):
        run = Mock()
        rc, output, _ = self.call(["--json"], run=run)
        self.assertEqual(rc, 0)
        self.assertEqual(set(json.loads(output)["groups"]),
                         {"wall", "job", "herdr", "backend", "scheduler", "doctor", "providers", "hotkeys"})
        rc, output, _ = self.call(["wall", "--json"], run=run)
        self.assertEqual(rc, 0)
        self.assertEqual(set(json.loads(output)["groups"]), {"wall"})
        self.assertEqual(json.loads(output)["groups"]["wall"]["peek"]["target"], "wsl/pi-swarm.sh")
        run.assert_not_called()

    def test_check_validates_all_targets_without_executing_them(self):
        run = Mock()
        self.assertEqual(self.call(["--check"], run=run)[0], 0)
        with tempfile.TemporaryDirectory() as temp:
            rc, _, err = self.call(["wall", "status", "--check"], root=Path(temp), run=run)
        self.assertEqual(rc, 1)
        self.assertIn("wsl/pi-swarm.sh", err)
        run.assert_not_called()

    def test_exit_status_and_arguments_survive_windows_transport(self):
        args = ["wall", "send", "lead", 'text with "quotes"', ""]
        wire = base64.b64encode(json.dumps(args).encode()).decode()
        run = Mock(return_value=subprocess.CompletedProcess([], 37))
        self.assertEqual(self.call(["--windows-argv", wire], run=run)[0], 37)
        run.assert_called_once_with(["bash", str(swarm_cli.ROOT / "wsl/pi-swarm.sh"), *args[1:]])

    def test_doctor_group_discovery_and_explicit_json_diagnostics(self):
        run = Mock(return_value=subprocess.CompletedProcess([], 5))
        rc, out, _ = self.call(["doctor", "--json"], run=run)
        self.assertEqual(rc, 0)
        self.assertIn("run", json.loads(out)["groups"]["doctor"])
        run.assert_not_called()
        self.assertEqual(self.call(["doctor"], run=run)[0], 5)
        self.assertEqual(self.call(["doctor", "run", "--json"], run=run)[0], 5)
        self.assertEqual(run.call_args.args[0][-2:], [str(swarm_cli.ROOT / "scripts/swarm_doctor.py"), "--json"])

    def test_trail_command_routes_morning_sample_to_supervisor(self):
        run = Mock(return_value=subprocess.CompletedProcess([], 0))
        rc, out, _ = self.call(["job", "trail", "3"], run=run)
        self.assertEqual(rc, 0)
        run.assert_called_once_with(["bash", str(swarm_cli.ROOT / "supervisor/pi-supervisor.sh"),
                                     "morning", "3"])
        rc, _, _ = self.call(["job", "trail"], run=run)
        self.assertEqual(rc, 0)
        run.assert_called_with(["bash", str(swarm_cli.ROOT / "supervisor/pi-supervisor.sh"), "morning"])

    def test_empty_and_invalid_command_do_not_execute(self):
        run = Mock()
        self.assertIn("Usage:", self.call([], run=run)[1])
        self.assertEqual(self.call(["wall"], run=run)[0], 2)
        self.assertEqual(self.call(["wall", "nonexistent"], run=run)[0], 2)
        run.assert_not_called()
