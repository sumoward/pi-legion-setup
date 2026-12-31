"""Every tracked guard in supervisor/guards.json runs in the normal Python test step.

This file is discovered by ``python3 -m unittest discover -s tests`` (the CI
test step), so each tracked guard argv runs on every test run. A guard must
never run the whole suite or this file; the tracked file itself is validated
here too.
"""

import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from supervisor import pi_supervisor

GUARDS_FILE = ROOT / "supervisor" / "guards.json"


class TrackedGuardsTest(unittest.TestCase):
    def test_guards_file_is_well_formed(self):
        guards = pi_supervisor.load_guards(GUARDS_FILE)
        self.assertTrue(guards, "at least one real guard must be tracked")
        for guard in guards:
            joined = " ".join(guard["argv"])
            self.assertNotIn("discover", joined, f"guard {guard['id']} must not run the whole suite")
            self.assertNotIn("test_guards", joined, f"guard {guard['id']} must not run this file")

    def test_every_tracked_guard_passes(self):
        for guard in pi_supervisor.load_guards(GUARDS_FILE):
            with self.subTest(guard=guard["id"]):
                result = subprocess.run(guard["argv"], cwd=ROOT, timeout=60)
                self.assertEqual(result.returncode, 0, f"guard {guard['id']} failed")


class GuardRunFailureTest(unittest.TestCase):
    """guards --run must exit non-zero and name a guard that fails."""

    def test_a_deliberately_failing_guard_is_reported_and_named(self):
        guards = [{"id": "boom", "description": "deliberately fails",
                   "argv": [sys.executable, "-c", "raise SystemExit(3)"]}]
        failures = pi_supervisor.run_guards(guards, ROOT)
        self.assertEqual([guard_id for guard_id, _ in failures], ["boom"])

    def test_every_tracked_guard_still_passes_through_run_guards(self):
        failures = pi_supervisor.run_guards(pi_supervisor.load_guards(GUARDS_FILE), ROOT)
        self.assertEqual(failures, [])


if __name__ == "__main__":
    unittest.main()