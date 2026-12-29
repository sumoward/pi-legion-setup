import json
from pathlib import Path
import shutil
import subprocess
import unittest

if __package__:
    from . import test_supervisor_herdr as herdr
else:
    import test_supervisor_herdr as herdr

REPO = Path(__file__).resolve().parents[1]
GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@localhost", "-c", "commit.gpgsign=false"]


class UpdateLegionTest(herdr.SupervisorHerdrTest):
    """wsl/update-legion.sh against a copy of this checkout, with systemd and Herdr stubbed."""

    def setUp(self):
        super().setUp()
        self.home = self.root / "home"
        self.remote = self.root / "remote"
        self.checkout = self.root / "checkout"
        for folder in ("supervisor", "wsl", "tests", "config"):
            shutil.copytree(REPO / folder, self.remote / folder, ignore=shutil.ignore_patterns("__pycache__"))
        (self.remote / "tests/test_tiny.py").write_text(
            "import unittest\n\n\nclass Tiny(unittest.TestCase):\n    def test_ok(self):\n        pass\n")
        subprocess.run([*GIT, "init", "-q", "-b", "main", self.remote], check=True)
        self.commit("first")
        subprocess.run([*GIT, "clone", "-q", "-o", "github", self.remote, self.checkout], check=True)
        (self.remote / "new.txt").write_text("new\n")
        self.commit("second")
        (self.home / "code").mkdir(parents=True)
        self.timer = self.root / "timer"
        self.timer.touch()
        bin_dir = self.root / "stub-bin"
        bin_dir.mkdir()
        stub = bin_dir / "systemctl"
        stub.write_text(f"""#!/usr/bin/env bash
case "$*" in
  "--user is-active --quiet pi-supervisor.timer") [[ -e '{self.timer}' ]] ;;
  "--user is-active"*) exit 3 ;;
  "--user stop pi-supervisor.timer") rm -f '{self.timer}' ;;
  "--user start pi-supervisor.timer") touch '{self.timer}' ;;
esac
""")
        stub.chmod(0o755)
        # Never reach the real Windows from a test: step 8 starts a scheduled task there.
        for name, body in (("powershell.exe", 'case "$*" in *-EncodedCommand*) exit "${POWERSHELL_EXIT:-0}" ;; esac'),
                           ("wslpath", 'echo "${@: -1}"')):
            (bin_dir / name).write_text(f"#!/usr/bin/env bash\n{body}\n")
            (bin_dir / name).chmod(0o755)
        self.env.update(HOME=str(self.home), PI_REPO=str(self.checkout), PI_UPDATE_TESTS="tests.test_tiny",
                        PATH=f"{bin_dir}:{self.env['PATH']}")

    def commit(self, message):
        subprocess.run([*GIT, "-C", self.remote, "add", "-A"], check=True)
        subprocess.run([*GIT, "-C", self.remote, "commit", "-qm", message], check=True)

    def update(self, *args):
        run = subprocess.run(["bash", REPO / "wsl/update-legion.sh", *args], env=self.env,
                             capture_output=True, text=True, timeout=120)
        return run.returncode, run.stdout + run.stderr

    def test_updates_installs_and_restarts_the_timer(self):
        code, output = self.update()
        self.assertEqual(code, 0, output)
        self.assertIn("both roles passed it", output)
        self.assertIn("FINISHED at", output)
        self.assertTrue((self.checkout / "new.txt").exists())
        for name in ("wsl/pi_git_guard.py", "wsl/pi_role_limits.mjs", "config/models.basalt.example.json"):
            self.assertTrue((self.home / ".local/share/pi-swarm" / name).exists(), name)
        self.assertTrue(self.timer.exists())

    def test_failed_rehearsal_is_not_reported_as_finished(self):
        self.env["POWERSHELL_EXIT"] = "1"
        code, output = self.update("--no-test")
        self.assertEqual(code, 1, output)
        self.assertIn("the Windows step FAILED", output)
        self.assertNotIn("FINISHED at", output)
        self.assertTrue(self.timer.exists())

    def test_failed_verdict_proves_the_gate(self):
        self.env["HERDR_TEST_ROLE_OUTPUTS"] = json.dumps({"tester": "Verdict: fail", "judge": "Verdict: fail"})
        code, output = self.update()
        self.assertEqual(code, 0, output)
        self.assertIn("it was not counted as success", output)

    def test_no_herdr_stops_with_the_timer_off_and_restores_a_pause(self):
        self.env["HERDR_TEST_MODE"] = "no-workspace"
        self.command("pause", "operator")
        code, output = self.update()
        self.assertEqual(code, 1, output)
        self.assertIn("proves nothing about the gate", output)
        self.assertFalse(self.timer.exists())
        self.assertEqual(json.loads((Path(self.env["PI_QUEUE_DIR"]) / "control.json").read_text())["mode"], "paused")

    def test_uncommitted_changes_stop_the_update(self):
        (self.checkout / "wsl/pi_ask.py").write_text("local work\n")
        code, output = self.update("--no-test")
        self.assertEqual(code, 1, output)
        self.assertIn("uncommitted changes", output)
        self.assertEqual((self.checkout / "wsl/pi_ask.py").read_text(), "local work\n")
        self.assertFalse((self.checkout / "new.txt").exists())


# Only the updater's own tests run here; the inherited ones run in their own file.
for name in dir(herdr.SupervisorHerdrTest):
    if name.startswith("test_"):
        setattr(UpdateLegionTest, name, None)


def load_tests(loader, _tests, _pattern):
    names = [name for name in vars(UpdateLegionTest) if name.startswith("test_") and getattr(UpdateLegionTest, name)]
    return unittest.TestSuite(UpdateLegionTest(name) for name in names)


if __name__ == "__main__":
    unittest.main()
