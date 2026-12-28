"""Refuse host git in a worktree whose Git metadata a sandboxed job could have replaced.

Git runs programs named in repository config (core.fsmonitor, hooks, filters). A job
can write anywhere in its worktree, so the host must first prove that the worktree
still points at the metadata `git worktree add` created outside it.
"""

import os
from pathlib import Path
import sys


def check(tree):
    """Return the resolved worktree, or raise ValueError when its Git metadata is not trusted."""
    tree = Path(tree).resolve(strict=True)
    pointer = tree / ".git"
    if pointer.is_symlink() or not pointer.is_file():
        raise ValueError(f"untrusted worktree: {pointer} is not the file git created")
    marker, _, target = pointer.read_text(encoding="utf-8", errors="replace").rstrip("\r\n").partition(": ")
    admin = Path(target)
    if marker != "gitdir" or not admin.is_absolute() or admin.parent.name != "worktrees":
        raise ValueError(f"untrusted worktree: {pointer} does not name linked worktree metadata")
    if admin.resolve().is_relative_to(tree):
        raise ValueError(f"untrusted worktree: {pointer} points inside the worktree")
    try:
        # Written by git outside the sandbox: only the real metadata points back here.
        back = Path((admin / "gitdir").read_text(encoding="utf-8").rstrip("\r\n"))
    except OSError as exc:
        raise ValueError(f"untrusted worktree: no metadata at {admin}") from exc
    if back.parent.resolve() != tree or back.name != ".git":
        raise ValueError(f"untrusted worktree: metadata at {admin} belongs to another worktree")

    def unreadable(error):
        raise ValueError(f"untrusted worktree: cannot inspect {error.filename}") from error

    # An embedded repository becomes a submodule on `git add`, and git then reads its config.
    for directory, folders, files in os.walk(tree, onerror=unreadable):
        for name in (*folders, *files):
            if name.lower() == ".git" and Path(directory, name) != pointer:
                raise ValueError(f"untrusted worktree: nested repository at {Path(directory, name)}")
    return tree


if __name__ == "__main__":
    try:
        check(sys.argv[1])
    except (IndexError, OSError, ValueError) as error:
        sys.exit(f"[ERROR] {error}")
