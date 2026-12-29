"""Host-side Git for queue jobs: the sandbox sees Git history read-only, so the supervisor commits.

Only a job's own branch is ever written. Nothing here pushes or touches the base branch.
"""

from pathlib import PurePosixPath
import subprocess


class GitError(OSError):
    pass


def git(cwd, *args, ok=(0,)):
    # A job controls the file contents, so nothing it wrote may run here.
    argv = ["git", "--literal-pathspecs", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
            "-c", "commit.gpgSign=false", *args]
    try:
        child = subprocess.run(argv, cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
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
                   ok=(0, 1, 128)).returncode == 0 for commit in commits)


def merge_dependency(worktree, key, commit):
    try:
        git(worktree, "merge", "--no-edit", "-m", f"Bring in {key}", commit)
    except GitError:
        git(worktree, "merge", "--abort", ok=(0, 128))
        raise


def changed_files(worktree):
    data = git(worktree, "status", "--porcelain=v1", "-z", "--no-renames", "--untracked-files=all").stdout
    entries = [entry.decode(errors="surrogateescape") for entry in data.split(b"\0") if entry]
    # Running Python leaves bytecode behind; it is never the job's work.
    return [entry[3:] for entry in entries
            if not (entry.startswith("??") and "__pycache__" in PurePosixPath(entry[3:]).parts)]


def commit_files(worktree, files, message):
    """Commit the changed listed files and return the new commit ID."""
    git(worktree, "add", "-A", "--", *files)
    git(worktree, "commit", "--no-verify", "-m", message)
    return git(worktree, "rev-parse", "HEAD").stdout.decode().strip()
