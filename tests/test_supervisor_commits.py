"""Queue jobs with `files` are committed after they pass; `dependsOn` orders jobs and merges their work.

Real Git repositories and the real worktree helper; only Herdr and the model runner are fakes.
"""
import json
import subprocess
import sys
import unittest
from unittest import mock
from pathlib import Path

from supervisor import job_git
from supervisor.pi_supervisor import validate_links

if __package__:
    from .test_supervisor_herdr import HerdrFixture
else:
    from test_supervisor_herdr import HerdrFixture

ROOT = Path(__file__).resolve().parents[1]


class SupervisorCommitTest(HerdrFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        helper = self.root / "worktree"
        helper.write_bytes((ROOT / "wsl/pi-worktree.sh").read_bytes())
        config = self.root / "gitconfig"
        config.write_text("[user]\n\tname = Fixture\n\temail = fixture@example.invalid\n")
        self.env.update(GIT_CONFIG_GLOBAL=str(config), GIT_CONFIG_NOSYSTEM="1",
                        PI_WT_BASE=str(self.root / "worktrees"), PI_MAX_PARALLEL="1")
        (self.repo / ".git").rmdir()
        self.git("init", "-q", "-b", "main")
        (self.repo / "base.txt").write_text("base\n")
        self.git("add", "base.txt")
        self.git("commit", "-q", "-m", "Base")
        self.base = self.git("rev-parse", "main")

    def git(self, *args, cwd=None):
        return subprocess.run(["git", *args], cwd=cwd or self.repo, env=self.env, check=True,
                              text=True, capture_output=True).stdout.strip()

    def job(self, key, writes, *, files=None, then="", **kwargs):
        """Submit a job whose check writes its files, standing in for the builder."""
        code = "import pathlib,sys\n" + "".join(
            f"p=pathlib.Path({name!r}); p.parent.mkdir(parents=True,exist_ok=True); p.write_text({text!r})\n"
            for name, text in writes.items()) + then
        self.submit(key, files=files or list(writes), verifyArgv=[sys.executable, "-B", "-c", code], **kwargs)

    def shown(self, branch, name):
        return self.git("show", f"{branch}:{name}")

    def test_passed_job_is_committed_to_its_own_branch_only(self):
        hook = self.repo / ".git/hooks/pre-commit"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text(f"#!/bin/sh\ntouch {self.root / 'hook-ran'}\nexit 1\n")
        hook.chmod(0o755)
        self.job("one", {"src/a.py": "A = 1\n"}, title="Add A",
                 then="p=pathlib.Path('src/__pycache__'); p.mkdir(); (p/'a.pyc').write_text('x')\n")
        self.command("once")
        result, _ = self.result_and_log("done", "one")
        self.assertEqual(result["commit"], self.git("rev-parse", "pi/one"))
        self.assertEqual(self.git("diff", "--name-only", "main", "pi/one"), "src/a.py")
        self.assertEqual(self.git("log", "-1", "--format=%B", "pi/one"), "Add A\n\nSwarm-Job: one")
        self.assertEqual(self.git("rev-parse", "main"), self.base)
        self.assertFalse((self.root / "hook-ran").exists())
        prompt = next(c[3] for c in self.herdr_calls() if c[:2] == ["agent", "prompt"])
        self.assertIn("Change only these files: src/a.py.", prompt)
        self.assertIn("for the supervisor to commit once the checks pass", prompt)

    def test_failed_check_commits_nothing(self):
        self.job("bad", {"a.txt": "a\n"}, then="sys.exit(1)\n")
        self.command("once")
        result, _ = self.result_and_log("failed", "bad")
        self.assertEqual(result["reason"], "deterministic_test_failure")
        self.assertNotIn("commit", result)
        self.assertEqual(self.git("rev-parse", "pi/bad"), self.base)

    def test_unlisted_file_needs_review_and_commits_nothing(self):
        self.job("extra", {"a.txt": "a\n", "base.txt": "changed\n"}, files=["a.txt"])
        self.command("once")
        result, _ = self.result_and_log("needs_review", "extra")
        self.assertEqual((result["reason"], result["detail"]),
                         ("unexpected_files", "changed files the job does not list: base.txt"))
        self.assertEqual(self.git("rev-parse", "pi/extra"), self.base)

    def test_no_change_and_no_check_need_review(self):
        self.job("idle", {}, files=["a.txt"])
        self.submit("unchecked", files=["a.txt"])
        self.command("once")
        self.assertEqual(self.receipt("needs_review", "idle")["result"]["reason"], "no_changes")
        self.assertEqual(self.receipt("needs_review", "unchecked")["result"]["reason"], "not_committed")

    def test_dependent_jobs_wait_and_build_on_merged_work(self):
        # Alphabetical order would run the dependent job first.
        self.job("a-last", {"c.txt": "c\n"}, dependsOn=["b-left", "C Right"],
                 then="assert pathlib.Path('left.txt').read_text() == 'l\\n'\n"
                      "assert pathlib.Path('right.txt').read_text() == 'r\\n'\n")
        self.job("b-left", {"left.txt": "l\n"})
        self.job("c-right", {"right.txt": "r\n"})
        self.command("once")
        result, _ = self.result_and_log("done", "a-last")
        self.assertEqual(result["dependencies"], {key: self.receipt("done", key)["result"]["commit"]
                                                  for key in ("b-left", "c-right")})
        self.assertEqual([self.shown("pi/a-last", f"{name}.txt") for name in ("left", "right", "c")],
                         ["l", "r", "c"])
        self.assertEqual(self.git("rev-parse", "main"), self.base)
        prompts = [c[2] for c in self.herdr_calls() if c[:2] == ["agent", "prompt"]]
        self.assertEqual(prompts[-4:], [f"a-last-{role}" for role in ("lead", "builder", "tester", "judge")])

    def test_failed_or_missing_dependency_holds_without_running(self):
        self.job("bad", {"a.txt": "a\n"}, then="sys.exit(1)\n")
        self.job("child", {"b.txt": "b\n"}, dependsOn=["bad"])
        self.job("orphan", {"c.txt": "c\n"}, dependsOn=["never-sent"])
        self.command("once")
        self.command("once")
        for key, detail in (("child", "bad is failed"), ("orphan", "never-sent is not in the queue")):
            entry = self.receipt("queued", key)
            self.assertEqual((entry["result"]["status"], entry["result"]["reason"], entry["result"]["detail"]),
                             ("held", "dependency_blocked", detail))
            self.assertNotIn("attempts", entry)
        report = next((self.root / "reports").glob("*.md")).read_text()
        self.assertEqual(report.count("bad is failed"), 1)  # one note, not one per poll

    def test_merge_conflict_is_held_until_resolved_on_the_job_branch(self):
        self.job("left", {"same.txt": "left\n"})
        self.job("right", {"same.txt": "right\n"})
        self.job("z-both", {"z.txt": "z\n"}, dependsOn=["left", "right"])
        self.command("once")
        self.command("once")
        entry = self.receipt("queued", "z-both")
        self.assertEqual((entry["result"]["status"], entry["result"]["reason"]), ("held", "dependency_conflict"))
        self.assertEqual(len(entry["attempts"]), 1)  # not retried on every poll
        worktree = Path(self.git("worktree", "list", "--porcelain").split("z-both")[0].rsplit("worktree ", 1)[1]
                        + "z-both")
        self.assertEqual(self.git("status", "--porcelain", cwd=worktree), "")
        subprocess.run(["git", "merge", "-q", "pi/right"], cwd=worktree, env=self.env, capture_output=True)
        (worktree / "same.txt").write_text("both\n")
        self.git("commit", "-qam", "Resolve", cwd=worktree)
        self.command("once")
        self.result_and_log("done", "z-both")
        self.assertEqual(self.shown("pi/z-both", "same.txt"), "both")

    def test_bad_links_are_refused_at_submit_and_on_file_drop(self):
        for extra in ({"files": []}, {"files": ["../x"]}, {"files": ["/x"]}, {"files": [".git/config"]},
                      {"files": ["a/"]}, {"files": "a"}, {"dependsOn": "a"}, {"dependsOn": [3]},
                      {"dependsOn": ["SELF"]}):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                validate_links({"id": "self"} | extra)
        with self.assertRaises(subprocess.CalledProcessError):
            self.submit("refused", files=["../x"])
        self.submit("dropped")
        path = self.queue / "queued/dropped.json"
        path.write_text(json.dumps(json.loads(path.read_text()) | {"files": ["../x"]}))
        self.command("once")
        self.assertEqual(len(list((self.queue / "rejected").glob("*.json"))), 1)
        self.assertEqual(self.herdr_calls(), [])

    def test_listed_names_are_literal_not_patterns(self):
        (self.repo / "*.txt").write_text("star\n")
        (self.repo / "other.txt").write_text("other\n")
        with mock.patch.dict("os.environ", self.env):
            job_git.commit_files(self.repo, ["*.txt"], "Star")
        self.assertEqual(self.git("diff", "--name-only", "HEAD~1", "HEAD"), "*.txt")


if __name__ == "__main__":
    unittest.main()
