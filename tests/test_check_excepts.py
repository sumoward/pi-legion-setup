"""Tests for scripts/check_excepts.py."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "check_excepts.py"


def run_script(script, repo, *args):
    return subprocess.run(
        [sys.executable, str(script), *args], cwd=repo,
        capture_output=True, text=True)


class CheckExceptsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name)
        (self.repo / "scripts").mkdir()
        subprocess.run(["git", "init", "-q"], cwd=self.repo, check=True)

    def commit(self):
        subprocess.run(["git", "add", "-A"], cwd=self.repo, check=True)
        subprocess.run(
            ["git", "-c", "user.name=T", "-c", "user.email=t@example.com",
             "commit", "-qm", "fixture"], cwd=self.repo, check=True)

    def write(self, rel, text):
        path = self.repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def check(self, *args):
        return run_script(SCRIPT, self.repo, *args)

    def baseline(self):
        with open(self.repo / "scripts" / "except_baseline.json") as fh:
            return json.load(fh)

    def test_new_blind_handler_in_tracked_fixture_fails(self):
        self.write("fixture.py",
                   "def f():\n"
                   "    try:\n"
                   "        pass\n"
                   "    except ValueError:\n"
                   "        pass\n")
        self.commit()
        self.assertEqual(self.check("--init").returncode, 0)
        self.write("fixture.py",
                   "def f():\n"
                   "    try:\n"
                   "        pass\n"
                   "    except ValueError:\n"
                   "        pass\n"
                   "    except Exception:\n"
                   "        pass\n")
        result = self.check()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("fixture.py", result.stdout)
        self.assertIn("fixture.py:6", result.stdout)

    def test_new_file_with_one_blind_handler_fails(self):
        self.write("fixture.py", "def f():\n    pass\n")
        self.commit()
        self.assertEqual(self.check("--init").returncode, 0)
        self.write("newfile.py",
                   "def g():\n"
                   "    try:\n"
                   "        pass\n"
                   "    except BaseException:\n"
                   "        pass\n")
        self.commit()
        result = self.check()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("newfile.py", result.stdout)
        self.assertIn("newfile.py:4", result.stdout)

    def test_count_falling_passes_and_update_lowers(self):
        self.write("fixture.py",
                   "def f():\n"
                   "    try:\n"
                   "        pass\n"
                   "    except Exception:\n"
                   "        pass\n")
        self.commit()
        self.assertEqual(self.check("--init").returncode, 0)
        self.assertEqual(self.baseline()["fixture.py"],
                         {"broad": 1, "silent": 1})
        self.write("fixture.py", "def f():\n    pass\n")
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("can be lowered", result.stdout)
        self.assertEqual(self.check("--update").returncode, 0)
        self.assertEqual(self.baseline()["fixture.py"],
                         {"broad": 0, "silent": 0})

    def test_update_refuses_to_raise_a_limit(self):
        self.write("fixture.py",
                   "def f():\n"
                   "    try:\n"
                   "        pass\n"
                   "    except Exception:\n"
                   "        pass\n")
        self.commit()
        self.assertEqual(self.check("--init").returncode, 0)
        before = (self.repo / "scripts" / "except_baseline.json").read_bytes()
        self.write("fixture.py",
                   "def f():\n"
                   "    try:\n"
                   "        pass\n"
                   "    except Exception:\n"
                   "        pass\n"
                   "    except BaseException:\n"
                   "        pass\n")
        result = self.check("--update")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        after = (self.repo / "scripts" / "except_baseline.json").read_bytes()
        self.assertEqual(before, after)

    def test_logged_broad_handler_turned_silent_fails(self):
        self.write("fixture.py",
                   "import logging\n"
                   "\n"
                   "\n"
                   "def f():\n"
                   "    try:\n"
                   "        pass\n"
                   "    except Exception as exc:\n"
                   "        logging.error('%s', exc)\n")
        self.commit()
        self.assertEqual(self.check("--init").returncode, 0)
        self.assertEqual(self.baseline()["fixture.py"],
                         {"broad": 1, "silent": 0})
        self.write("fixture.py",
                   "def f():\n"
                   "    try:\n"
                   "        pass\n"
                   "    except Exception:\n"
                   "        pass\n")
        result = self.check()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("fixture.py", result.stdout)
        self.assertIn("fixture.py:4", result.stdout)

    def test_init_creates_then_refuses(self):
        self.write("fixture.py", "def f():\n    pass\n")
        self.commit()
        baseline_path = self.repo / "scripts" / "except_baseline.json"
        self.assertFalse(baseline_path.exists())
        self.assertEqual(self.check("--init").returncode, 0)
        self.assertTrue(baseline_path.exists())
        before = baseline_path.read_bytes()
        result = self.check("--init")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(before, baseline_path.read_bytes())

    def test_a_file_that_cannot_be_parsed_fails(self):
        self.write("fixture.py", "x = 1\n")
        self.commit()
        self.assertEqual(self.check("--init").returncode, 0)
        before = self.baseline()
        self.write("fixture.py", "def broken(:\n")
        for args in ((), ("--update",)):
            result = self.check(*args)
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn("fixture.py", result.stderr)
        self.assertEqual(self.baseline(), before)

    def test_check_passes_on_this_repository(self):
        result = run_script(SCRIPT, ROOT)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("OK", result.stdout)


if __name__ == "__main__":
    unittest.main()
