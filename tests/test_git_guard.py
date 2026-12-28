"""The host must not run git on metadata a sandboxed job could have written."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from wsl import pi_local
from wsl.pi_git_guard import check


class GitGuardTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.repo, self.tree = self.root / "repo", self.root / "tree"
        self.git("init", "-q", "-b", "main", self.repo)
        self.git("-C", self.repo, "-c", "user.name=T", "-c", "user.email=t@example.com",
                 "commit", "-qm", "seed", "--allow-empty")
        self.git("-C", self.repo, "worktree", "add", "-q", self.tree)

    @staticmethod
    def git(*args):
        subprocess.run(["git", *map(str, args)], check=True, capture_output=True)

    def refused(self, reason):
        with self.assertRaisesRegex(ValueError, reason):
            check(self.tree)

    def test_real_linked_worktree_is_trusted(self):
        (self.tree / "src").mkdir()
        self.assertEqual(check(self.tree), self.tree)

    def test_replaced_metadata_is_refused(self):
        pointer = self.tree / ".git"
        original = pointer.read_text()
        pointer.unlink()
        self.git("init", "-q", self.tree)
        self.refused("not the file git created")
        shutil.rmtree(pointer)
        pointer.symlink_to(self.repo / ".git")
        self.refused("not the file git created")
        pointer.unlink()
        inside = self.tree / "worktrees" / "x"
        inside.mkdir(parents=True)
        (inside / "gitdir").write_text(f"{pointer}\n")
        pointer.write_text(f"gitdir: {inside}\n")
        self.refused("inside the worktree")
        self.git("-C", self.repo, "worktree", "add", "-q", self.root / "other")
        pointer.write_text((self.root / "other/.git").read_text())
        self.refused("another worktree")
        pointer.write_text(original)
        self.assertEqual(check(self.tree), self.tree)

    def test_embedded_repository_is_refused(self):
        self.git("init", "-q", self.tree / "vendor/lib")
        self.refused("nested repository")

    @unittest.skipUnless(shutil.which("bwrap", path="/usr/bin") and shutil.which("node"), "needs bubblewrap and Node")
    def test_sandboxed_job_cannot_remove_or_replace_the_pointer(self):
        bridge = self.root / "bridge"
        bridge.mkdir()
        config = self.root / "models.json"
        config.write_text("{}")
        script = ("rm -rf .git; mv .git x; echo gitdir: /workspace/x > .git; git init .; "
                  "echo ok > written; exit 0")
        argv = pi_local.sandbox("/usr/bin/bwrap", self.root, os.path.realpath(shutil.which("node")), self.tree,
                                bridge, config, "basalt", False, verify=["/usr/bin/bash", "-c", script])
        result = subprocess.run(argv, capture_output=True, text=True, timeout=60)
        if "Operation not permitted" in result.stderr and not (self.tree / "written").exists():
            self.skipTest(f"no user namespaces here: {result.stderr.strip()[-200:]}")
        self.assertEqual((self.tree / "written").read_text(), "ok\n", result.stderr)
        self.assertEqual(check(self.tree), self.tree)


if __name__ == "__main__":
    unittest.main()
