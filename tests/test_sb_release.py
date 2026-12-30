"""Dependency release for switchboard jobs, run against the real queue supervisor."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class ReleaseTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.repo = self.tmp / "repo"
        for folder in ("switchboard", "supervisor", "wsl"):
            shutil.copytree(ROOT / folder, self.repo / folder)
        self.write_gates({})
        self.git("init", "-q", "-b", "switchboard")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.invalid")
        self.git("commit", "-q", "--allow-empty", "-m", "Start")

    def git(self, *args):
        subprocess.run(["git", "-C", str(self.repo), *args], check=True, capture_output=True)

    def write_gates(self, gates):
        (self.repo / "switchboard" / "gates.json").write_text(json.dumps(gates))

    def land(self, *keys):
        for key in keys:
            self.git("commit", "-q", "--allow-empty", "-m", f"Build\n\nSwitchboard-Job: {key}")

    def run_tool(self, *args):
        return subprocess.run([sys.executable, str(self.repo / "switchboard" / "release.py"), *args],
                              env=os.environ | {"PI_QUEUE_DIR": str(self.tmp / "queue")}, capture_output=True, text=True)

    def queued(self):
        return sorted(json.loads(path.read_text())["id"] for path in (self.tmp / "queue" / "queued").glob("*.json"))

    def test_job_file_is_valid(self):
        result = self.run_tool("--check")
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_closed_gate_releases_nothing(self):
        self.assertEqual(self.run_tool("--submit").returncode, 0)
        self.assertEqual(self.queued(), [])

    def test_only_jobs_with_landed_dependencies_are_queued(self):
        self.write_gates({"P1": "passed"})
        self.assertEqual(self.run_tool("--submit").returncode, 0)
        self.assertEqual(self.queued(), ["sb-01", "sb-02", "sb-03", "sb-04"])
        self.run_tool("--submit")
        self.assertEqual(self.queued(), ["sb-01", "sb-02", "sb-03", "sb-04"])
        self.land("SB-03")
        self.run_tool("--submit")
        self.assertEqual(self.queued(), ["sb-01", "sb-02", "sb-03", "sb-04", "sb-05", "sb-06"])

    def test_queue_done_does_not_release_the_next_job(self):
        self.write_gates({"P1": "passed"})
        self.run_tool("--submit", "--only", "SB-03")
        queue = self.tmp / "queue"
        (queue / "queued" / "sb-03.json").rename(queue / "done" / "sb-03.json")
        self.run_tool("--submit", "--only", "SB-05")
        self.assertEqual(self.queued(), [])

    def test_retry_is_limited_then_escalated(self):
        self.write_gates({"P1": "passed"})
        self.run_tool("--submit", "--only", "SB-01")
        queue = self.tmp / "queue"
        (queue / "queued" / "sb-01.json").rename(queue / "failed" / "sb-01.json")
        self.assertEqual(self.run_tool("--retry", "SB-01", "--note", "locked database").returncode, 0)
        self.assertEqual(self.queued(), ["sb-01-r2"])
        (queue / "queued" / "sb-01-r2.json").rename(queue / "failed" / "sb-01-r2.json")
        result = self.run_tool("--retry", "SB-01", "--note", "again")
        self.assertEqual(result.returncode, 1)
        self.assertIn("Give it to", result.stdout)

    def test_every_job_is_accepted_by_the_real_queue(self):
        data = json.loads((self.repo / "switchboard" / "jobs.json").read_text())
        self.write_gates(dict.fromkeys(data["phases"], "passed"))
        for job in data["jobs"]:
            self.assertEqual(self.run_tool("--submit").returncode, 0)
            self.assertIn(job["key"].lower(), self.queued())
            self.land(job["key"])
        self.assertEqual(len(self.queued()), len(data["jobs"]))


if __name__ == "__main__":
    unittest.main()
