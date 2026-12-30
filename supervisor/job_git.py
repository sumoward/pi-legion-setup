"""Host-side Git for queue jobs: the sandbox sees Git history read-only, so the supervisor commits.

Only a job's own branch is ever written. Nothing here pushes or touches the base branch.
"""

import os
from pathlib import Path, PurePosixPath
import subprocess


# Tool leftovers that are never a job's work.
CACHES = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".coverage", "node_modules"}


class GitError(OSError):
    pass


def git(cwd, *args, ok=(0,), timeout=60):
    # A job controls the file contents, so nothing it wrote may run here.
    argv = ["git", "--literal-pathspecs", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
            "-c", "commit.gpgSign=false", *args]
    try:
        child = subprocess.run(argv, cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise GitError(f"git {args[0]} timed out") from exc
    if child.returncode not in ok:
        text = (child.stderr or child.stdout).decode(errors="replace").strip()
        raise GitError(f"git {args[0]} failed: {text[-300:]}")
    return child


def validate_files(files):
    """Exact repository-relative file names; no directories, patterns or Git metadata."""
    if not isinstance(files, list) or not files:
        raise ValueError("files must be a nonempty array")
    for name in files:
        if (not isinstance(name, str) or not name or "\0" in name or name.startswith("/")
                or str(PurePosixPath(name)) != name or {"..", ".git"} & set(PurePosixPath(name).parts)):
            raise ValueError(f"files must be plain repository-relative paths: {name!r}")


def contains(repo, branch, commits):
    """True when the branch already includes every commit."""
    return all(git(repo, "merge-base", "--is-ancestor", commit, f"refs/heads/{branch}",
                   ok=(0, 1, 128), timeout=5).returncode == 0 for commit in commits)


def require_job_branch(worktree, branch):
    """Refuse any other branch, and submodules: Git would run commands from a nested repo's own config."""
    head = git(worktree, "symbolic-ref", "--quiet", "HEAD", ok=(0, 1)).stdout.decode().strip()
    if head != f"refs/heads/{branch}":
        raise GitError(f"worktree is on {head or 'no branch'}, not {branch}")
    if any(line.startswith(b"160000 ") for line in git(worktree, "ls-files", "-s", "-z").stdout.split(b"\0")):
        raise GitError("repositories with submodules are not supported")


def merge_dependency(worktree, branch, key, commit):
    require_job_branch(worktree, branch)
    try:
        git(worktree, "merge", "--no-edit", "-m", f"Bring in {key}", commit)
    except GitError:
        git(worktree, "merge", "--abort", ok=(0, 128))
        raise


def changes(worktree, files):
    """{file: True if it differs from what is staged} for all changes, ignored files included.

    Tool caches are left out unless the job lists them.
    """
    data = git(worktree, "status", "--porcelain=v1", "-z", "--no-renames", "--untracked-files=all",
               "--ignored=matching", "--ignore-submodules=dirty").stdout
    entries = [entry.decode(errors="surrogateescape") for entry in data.split(b"\0") if entry]
    return {entry[3:]: entry[1] != " " for entry in entries
            if entry[3:] in files or not (entry[:2] in {"??", "!!"} and CACHES & set(PurePosixPath(entry[3:]).parts))}


def stage(worktree, branch, files):
    """Stage files as they are now, so later changes to them show up."""
    require_job_branch(worktree, branch)
    for name in files:
        path = Path(worktree, name)
        if path.is_dir() and not path.is_symlink():
            raise GitError(f"{name!a} is a directory, not a file")
    git(worktree, "add", "-A", "--", *files)


def left_out(worktree, files):
    """Listed files that exist but Git does not hold, such as those in an ignored directory."""
    held = git(worktree, "ls-files", "-z", "--", *files).stdout.decode(errors="surrogateescape").split("\0")
    return sorted(name for name in files if os.path.lexists(Path(worktree, name)) and name not in held)


def commit_staged(worktree, branch, message):
    """Commit what was staged and return the new commit ID."""
    require_job_branch(worktree, branch)
    git(worktree, "commit", "--no-verify", "-m", message)
    return git(worktree, "rev-parse", "HEAD").stdout.decode().strip()
