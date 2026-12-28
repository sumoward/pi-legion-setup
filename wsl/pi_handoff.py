"""Structured local Swarm stages and the frozen-candidate merge gate."""

import argparse
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
import fcntl
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile


OWNERS = {"plan": "lead", "build": "worker1", "review": "worker2", "test": "shell"}
REVIEW_PASS = "REVIEW: PASS"
# The review gate: worker2 reviews the frozen candidate, then an independent
# judge (a separate lead-role invocation) interrogates that review adversarially.
JUDGE_ROLE = "lead"
VERDICT_PASS, VERDICT_FAIL = "ACCEPT", "REJECT"
# Review verdicts and dissent are appended here, next to the job state file.
BACKLOG = "improvement-backlog.jsonl"


class TaskState(str, Enum):
    """The only states a task can be in (docs/DOMAIN-MODEL.md)."""

    QUEUED = "queued"
    CLAIMED = "claimed"
    RUNNING = "running"
    WAITING_APPROVAL = "waiting-approval"
    DONE = "done"
    FAILED = "failed"

    __str__ = str.__str__

    @classmethod
    def of_job(cls, status):
        """Read a stored .swarm job status; unknown values raise ValueError."""
        states = {"planning": cls.CLAIMED, "running": cls.RUNNING, "blocked": cls.FAILED,
                  "done": cls.WAITING_APPROVAL, "merged": cls.DONE}
        if status not in states:
            raise ValueError(f"illegal job status: {status!r}")
        return states[status]


@dataclass(frozen=True, init=False)
class CheckedMerge:
    """A merge candidate with passing checks; constructing one is the check."""

    sha: str
    base: str
    branch: str

    def __init__(self, candidate, stages, revision):
        for stage in ("review", "test"):
            record = stages.get(stage, {})
            receipt = record.get("receipt", {})
            if (candidate.get("invalidatedAt") or
                    record.get("status") != "passed" or record.get("revision") != revision or
                    receipt.get("candidate") != candidate["sha"] or receipt.get("owner") != OWNERS[stage] or
                    receipt.get("exitCode") != 0 or receipt.get("invalidatedAt")):
                raise ValueError("separate passing review and test receipts are required")
        object.__setattr__(self, "sha", candidate["sha"])
        object.__setattr__(self, "base", candidate["base"])
        object.__setattr__(self, "branch", candidate["baseBranch"])


def now():
    return datetime.now(timezone.utc).isoformat()


def handoff(task, stage, revision, owner, summary):
    return dict(task=task, stage=stage, revision=revision, owner=owner,
                summary=summary[:280], acknowledgedAt=now(), status="running")


def complete(record, revision, owner, status, **result):
    if (record["revision"], record["owner"], record["status"]) != (revision, owner, "running"):
        raise ValueError("duplicate, wrong-owner or stale stage completion")
    record.update(status=status, completedAt=now(), **result)


def git(repo, *args):
    return subprocess.check_output(["git", "-C", repo, *args], text=True).strip()


def clean(repo):
    if git(repo, "status", "--porcelain"):
        raise ValueError("commit or clear worktree changes before proceeding")


def publish_merge(repo, checked, worker_branch, merged, message):
    if type(checked) is not CheckedMerge:
        raise TypeError("publish_merge requires a CheckedMerge")
    base, branch, sha = checked.base, checked.branch, checked.sha
    if (git(repo, "show", "-s", "--format=%P", merged) != f"{base} {sha}" or
            git(repo, "rev-parse", merged + "^{tree}") != git(repo, "rev-parse", sha + "^{tree}")):
        raise ValueError("merge does not match the reviewed base and candidate")
    cmd = ["git", "-C", repo, "update-ref", "-m", message, "--stdin"]
    with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as tx:
        def send(commands, *responses):
            tx.stdin.write(commands)
            tx.stdin.flush()
            for response in responses:
                if tx.stdout.readline().strip() != response:
                    tx.stdin.close()
                    raise subprocess.CalledProcessError(tx.wait(), cmd)

        try:
            send(f"start\nverify {worker_branch} {sha}\nupdate {branch} {merged} {base}\nprepare\n",
                 "start: ok", "prepare: ok")
            if git(repo, "symbolic-ref", "HEAD") != branch:
                raise ValueError("base checkout changed")
            clean(repo)
            # Ref locks stay held while read-tree checks and updates the index and checkout.
            git(repo, "read-tree", "-m", "-u", base, merged)
            try:
                send("commit\n", "commit: ok")
            except (OSError, subprocess.CalledProcessError):
                if git(repo, "rev-parse", "HEAD") == base:
                    git(repo, "read-tree", "-m", "-u", merged, base)
                raise
        finally:
            tx.stdin.close()


class Job:
    def __init__(self, path):
        self.path = path
        self.repo = None

    @contextmanager
    def locked(self):
        with self.path.with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            state = json.loads(self.path.read_text())
            self.repo = state["repo"]
            yield state

    def save(self, state):
        TaskState.of_job(state["status"])
        state["updated_at"] = now()
        paths = [self.path]
        mirror = Path(self.repo) / ".swarm"
        if mirror.is_dir() and mirror.resolve() != self.path.parent.resolve():
            paths.append(mirror / self.path.name)
        for path in paths:
            with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as out:
                tmp = Path(out.name)
                try:
                    json.dump(state, out, indent=2)
                    out.write("\n")
                    out.close()
                    tmp.replace(path)
                finally:
                    tmp.unlink(missing_ok=True)

    def current(self, state):
        revision = state.get("revision")
        if not revision:
            raise ValueError("initialize with job-init or resume a v2 job with job-revise <task> migrate-legacy")
        return state["handoffs"][str(revision)]

    @contextmanager
    def stage_lock(self, stage):
        with self.path.with_suffix(f".{stage}.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield lock.fileno()

    def git_identity(self, state):
        wt = state["worktrees"]["worker1"]
        branch = "refs/heads/" + state["branches"]["worker1"]
        if git(wt, "symbolic-ref", "HEAD") != branch:
            raise ValueError("worker1 must use its assigned branch")
        return (git(self.repo, "symbolic-ref", "HEAD"), git(self.repo, "rev-parse", "HEAD"),
                git(wt, "rev-parse", "HEAD"))

    def freeze(self, state):
        stages = self.current(state)
        if stages.get("build", {}).get("status") != "passed" or state.get("candidate"):
            raise ValueError("freeze requires a completed build and no existing candidate")
        clean(state["worktrees"]["worker1"])
        base_branch, base, sha = self.git_identity(state)
        if sha == base or git(self.repo, "merge-base", base, sha) != base:
            raise ValueError("worker1 must commit a candidate based on the current base")
        state["candidate"] = dict(sha=sha, base=base, baseBranch=base_branch,
                                  revision=state["revision"])
        self.save(state)
        print(f"Frozen candidate: {sha}")

    def candidate(self, state):
        candidate = state.get("candidate")
        if not candidate or candidate.get("invalidatedAt"):
            raise ValueError("no valid frozen candidate; revise after drift")
        expected = candidate["baseBranch"], candidate["base"], candidate["sha"]
        try:
            same = self.git_identity(state) == expected
            clean(state["worktrees"]["worker1"])
        except (ValueError, subprocess.CalledProcessError):
            same = False
        if not same:
            self.invalidate(state)
            state.update(status="blocked", merge_recommendation="", merge_approved=False)
            self.save(state)
            raise ValueError("candidate or base drift: receipts invalidated; revise")
        return candidate

    def invalidate(self, state):
        candidate = state.get("candidate")
        if candidate and not candidate.get("invalidatedAt"):
            candidate["invalidatedAt"] = now()
            for stage in ("review", "test"):
                receipt = self.current(state).get(stage, {}).get("receipt")
                if receipt:
                    receipt["invalidatedAt"] = candidate["invalidatedAt"]

    def revise(self, state):
        stages = self.current(state)
        if state["status"] == "merged":
            raise ValueError("cannot revise after merge")
        if not stages:
            raise ValueError("revision has no handoffs")
        for stage, record in stages.items():
            if record["status"] == "running":
                try:
                    with self.stage_lock(stage):
                        complete(record, state["revision"], OWNERS[stage], "stopped",
                                 reason="stage interrupted; inspect worktree and log", exitCode=None)
                except BlockingIOError as exc:
                    raise ValueError(f"{stage} is still running") from exc
        self.invalidate(state)
        state["revision"] += 1
        state["handoffs"][str(state["revision"])] = {}
        state.update(candidate=None, status="planning", merge_recommendation="", merge_approved=False)
        for worker in state["workers"].values():
            worker.update(status="idle", updated_at=now())
        self.save(state)

    def migrate_legacy(self, state, profile):
        if state.get("version") != 2 or state.get("revision"):
            raise ValueError("migration requires a legacy v2 task")
        if state["status"] == "merged" or state.get("merge_approved"):
            raise ValueError("cannot migrate a merged or approved task")
        if not state["worktrees"].get("worker1") or not state["branches"].get("worker1"):
            raise ValueError("legacy worker1 worktree or branch is missing")
        self.git_identity(state)
        model = "local/" + profile
        for role in OWNERS.values():
            worker = state["workers"][role]
            worker.update(status="idle", updated_at=now())
            if role != "shell":
                worker["model"] = state["roles"][role] = model
        state.update(version=3, revision=1, handoffs={"1": {}}, candidate=None,
                     status="planning", mode="free", budget=0, model=model,
                     merge_recommendation="", merge_approved=False)
        self.save(state)
        print("Legacy job migrated; run planning, build, review and tests under the new revision.")

    def stage(self, stage, summary, runner, logs, test_argv, lease):
        if os.environ.get("PI_ROLE"):
            raise ValueError("stage dispatch is operator-only")
        owner = OWNERS[stage]
        with self.locked() as state:
            stages = self.current(state)
            if state["status"] in ("blocked", "done", "merged") or stage in stages:
                raise ValueError("blocked or duplicate stage; inspect the handoff and revise if needed")
            previous = {"build": "plan", "review": "build", "test": "build"}.get(stage)
            if previous and stages.get(previous, {}).get("status") != "passed":
                raise ValueError(f"{previous} must complete first")
            pinned = self.candidate(state) if stage in ("review", "test") else None
            revision = state["revision"]
            profile = state["roles"][owner if stage != "test" else "worker1"]
            if profile not in {"local/basalt", "local/ollama"}:
                raise ValueError(f"{owner} requires a verified local profile")
            if stage == "test" and not test_argv:
                raise ValueError("test requires a nonempty operator-specified argv")
            record = handoff(state["id"], stage, revision, owner, summary)
            log = logs / f"{state['id']}-{stage}-r{revision}.log"
            instructions = f"Task specification:\n{state['purpose']}\n\nStage assignment:\n{summary}"
            record["logFile"] = str(log)
            stages[stage] = record
            state["status"] = "running"
            state["workers"][owner].update(status="busy", updated_at=now())
            self.save(state)
        rc, reason, gate = 1, "stage error; inspect log", None
        try:
            with log.open("x") as out:
                if stage == "build":
                    tree = state["worktrees"]["worker1"]
                    prompt = ("Implement and test in /workspace only. Leave changes for the operator to commit. "
                              f"Never access secrets, push, merge or publish.\n{instructions}")
                    rc = self.run(runner, profile, stage, tree, out, prompt, lease=lease)
                    if rc == 0 and (git(tree, "rev-parse", "HEAD") == git(self.repo, "rev-parse", "HEAD")
                                    and not git(tree, "status", "--porcelain")):
                        rc, reason = 1, "no progress: build produced no candidate changes"
                else:
                    sha = pinned["sha"] if pinned else git(self.repo, "rev-parse", "HEAD")
                    with tempfile.TemporaryDirectory(dir=logs, prefix="snapshot-") as root:
                        tree = Path(root) / "tree"
                        git(self.repo, "worktree", "add", "--detach", str(tree), sha)
                        try:
                            prompt = f"Plan only. Give a concise implementation and test handoff.\n{instructions}"
                            if stage == "review":
                                prompt = (f"Independently review {pinned['base']}..{sha}. Cite findings and "
                                          f"evidence. End your final message with one EVIDENCE: line per cited "
                                          f"artifact or command, a BLAST-RADIUS: line, a ROLLBACK: line, then "
                                          f"{REVIEW_PASS} on its own line only if acceptable; otherwise end "
                                          f"with REVIEW: FAIL.\n{instructions}")
                            rc = self.run(runner, profile, stage, tree, out, prompt, test_argv, lease=lease)
                            if stage == "review" and rc == 0:
                                gate = review_gate(log)
                                if gate is None:
                                    rc, reason = 1, "independent review did not pass the review gate"
                                else:
                                    rc = self.run(runner, profile, stage, tree, out,
                                                  judge_prompt(instructions, sha, final_message(log)),
                                                  None, lease=lease, role=JUDGE_ROLE)
                                    verdict, dissent = judge_verdict(log)
                                    gate.update(verdict=verdict, dissent=dissent)
                                    if rc == 0 and verdict != VERDICT_PASS:
                                        rc = 1
                                        reason = (f"adversarial interrogation returned {verdict}"
                                                  if verdict else "adversarial interrogation returned no verdict")
                            if stage == "test" and (git(tree, "rev-parse", "HEAD") != sha or
                                                   git(tree, "status", "--porcelain", "-uno")):
                                rc, reason = 1, "test modified the candidate"
                        finally:
                            git(self.repo, "worktree", "remove", "--force", str(tree))
            if rc == 76:
                reason = "role limit or no progress; hand off to operator"
            elif stage == "test" and rc == 65:
                reason = "test command failed"
            elif rc == 0:
                reason = "completed"
        except BaseException:
            rc, reason = 1, "stage interrupted or failed before validation; inspect log"
            raise
        finally:
            with self.locked() as current:
                if current["revision"] != revision:
                    raise ValueError("stale stage completion")
                record = self.current(current)[stage]
                if pinned:
                    try:
                        if self.candidate(current) != pinned:
                            raise ValueError("candidate changed")
                    except ValueError as exc:
                        rc, reason = 1, str(exc)
                complete(record, revision, owner, "passed" if rc == 0 else "stopped",
                         reason=reason, exitCode=rc)
                if pinned and rc == 0:
                    record["receipt"] = dict(candidate=pinned["sha"], owner=owner,
                                             logFile=str(log), exitCode=0)
                    if stage == "review":
                        record["receipt"]["gate"] = gate
                    if stage == "test":
                        record["receipt"]["argv"] = test_argv
                if stage == "review":
                    self.backlog(current, record, pinned, gate, reason)
                if rc:
                    current["status"] = "blocked"
                current["workers"][owner].update(status=record["status"], updated_at=now())
                self.save(current)
        print(f"{stage}: {reason}; log: {log}")
        return rc

    def backlog(self, state, record, pinned, gate, reason):
        """Append the review verdict and any dissent to the improvement backlog."""
        gate = gate or {}
        entry = {"ts": now(), "task": state["id"], "revision": state["revision"],
                 "candidate": pinned["sha"] if pinned else None,
                 "review": record["status"], "verdict": gate.get("verdict"),
                 "dissent": gate.get("dissent", []), "evidence": gate.get("evidence", []),
                 "blastRadius": gate.get("blastRadius", ""), "rollback": gate.get("rollback", ""),
                 "reason": reason}
        with (self.path.parent / BACKLOG).open("a", encoding="utf-8") as out:
            out.write(json.dumps(entry) + "\n")

    @staticmethod
    def run(runner, profile, stage, tree, out, prompt, test_argv=None, *, lease, role=None):
        argv = [sys.executable, runner, profile.removeprefix("local/")]
        if stage == "test":
            argv += ["--test-only", json.dumps(test_argv)]
        else:
            argv += ["--headless", "--role-limit", role or OWNERS[stage]]
            if stage != "build":
                argv += ["--lead-strict"]
        with subprocess.Popen(argv, cwd=tree, stdin=subprocess.PIPE, stdout=out, stderr=out,
                              text=True, start_new_session=True, pass_fds=(lease,)) as child:
            try:
                child.communicate(prompt, timeout=1200)
            except (subprocess.TimeoutExpired, KeyboardInterrupt) as exc:
                try:
                    os.killpg(child.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                child.communicate()
                if isinstance(exc, KeyboardInterrupt):
                    raise
                return 76
            return child.returncode

    def gate(self, state, action, note):
        if state["status"] == "merged":
            raise ValueError("task has already merged")
        candidate = self.candidate(state)
        stages = self.current(state)
        checked = CheckedMerge(candidate, stages, state["revision"])
        sha, base = checked.sha, checked.base
        if action == "ready":
            if state["status"] != "running":
                raise ValueError("approval already requested or task is not ready")
            state.update(status="done", merge_recommendation=note)
            self.save(state)
            print(f"Ready for Brian to review and approve candidate {sha}.")
            return
        if state["status"] != "done" or os.environ.get("PI_ROLE"):
            raise ValueError("approval is human-only and requires job-done")
        clean(self.repo)
        print(f"Candidate: {sha}\nLead note: {state['merge_recommendation']}")
        print(git(self.repo, "diff", "--stat", base, sha))
        for stage in ("review", "test"):
            print(f"{stage}: {stages[stage]['receipt']['logFile']}")
        with open("/dev/tty", "r") as terminal, open("/dev/tty", "w") as output:
            output.write("Approve --no-ff merge of this exact candidate? [y/N]: ")
            output.flush()
            if terminal.readline().strip().lower() not in {"y", "yes"}:
                print("Merge cancelled by human.")
                return
        message = f"merge(pi-swarm): approve {state['id']}"
        with tempfile.TemporaryDirectory(prefix="swarm-merge-") as root:
            tree = Path(root) / "tree"
            git(self.repo, "worktree", "add", "--detach", str(tree), base)
            try:
                git(tree, "merge", "--no-ff", "-m", message, sha)
                merged = git(tree, "rev-parse", "HEAD")
            finally:
                git(self.repo, "worktree", "remove", "--force", str(tree))
        self.candidate(state)
        worker_branch = "refs/heads/" + state["branches"]["worker1"]
        try:
            publish_merge(self.repo, checked, worker_branch, merged, message)
        except subprocess.CalledProcessError:
            self.candidate(state)
            raise
        state.update(status="merged", merge_approved=True, merged_at=now())
        self.save(state)
        print(f"Merged approved candidate {sha} as {merged}.")


def final_message(log):
    """The last assistant message in a stage log, or "" if none passed."""
    last = ""
    for line in log.read_text(errors="replace").splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict) or event.get("type") != "message_end":
            continue
        message = event.get("message", {})
        if isinstance(message, dict) and message.get("role") == "assistant" and message.get("stopReason") == "stop":
            content = message.get("content")
            last = "\n".join(item["text"] for item in content if isinstance(item, dict)
                             and item.get("type") == "text" and isinstance(item.get("text"), str)).strip() \
                if isinstance(content, list) else ""
    return last


def review_gate(log):
    """Evidence, blast radius and rollback from the reviewer's final message, or None."""
    last = final_message(log)
    if not last or last.splitlines()[-1].strip() != REVIEW_PASS:
        return None
    evidence, blast, rollback = [], "", ""
    for line in last.splitlines():
        key, _, value = line.strip().partition(":")
        value = value.strip()
        if key.lower() == "evidence" and value:
            evidence.append(value)
        elif key.lower() in ("blast-radius", "blast radius") and value:
            blast = value
        elif key.lower() == "rollback" and value:
            rollback = value
    if not (evidence and blast and rollback):
        return None
    return {"evidence": evidence, "blastRadius": blast, "rollback": rollback}


def judge_prompt(instructions, sha, review):
    return (f"Adversarial review interrogation. Challenge the review; do not trust it. "
            f"List disagreements as lines starting with DISSENT:. End with VERDICT: {VERDICT_PASS} "
            f"on its own line only if the review is evidence-backed, otherwise end with "
            f"VERDICT: {VERDICT_FAIL}.\n{instructions}\nCandidate: {sha}\nReviewer findings:\n{review}\n")


def judge_verdict(log):
    """The interrogator's verdict and dissent lines from the stage log."""
    last = final_message(log)
    verdict, dissent = None, []
    for line in last.splitlines():
        line = line.strip()
        if line.lower().startswith("dissent:"):
            dissent.append(line.partition(":")[2].strip())
    if last:
        final = last.splitlines()[-1].strip()
        for value in (VERDICT_PASS, VERDICT_FAIL):
            if final == f"VERDICT: {value}":
                verdict = value
    return verdict, dissent


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("state", type=Path)
    parser.add_argument("action", choices=(*OWNERS, "freeze", "revise", "ready", "approve"))
    parser.add_argument("value", nargs="?", default="")
    parser.add_argument("--runner")
    parser.add_argument("--logs", type=Path)
    parser.add_argument("--legacy-profile", choices=("basalt", "ollama"))
    args = parser.parse_args()
    try:
        job = Job(args.state)
        if args.action in OWNERS:
            test_argv = json.loads(args.value) if args.action == "test" else None
            if args.action == "test" and (not isinstance(test_argv, list) or not test_argv or
                                          not all(isinstance(arg, str) and arg for arg in test_argv)):
                raise ValueError("test requires a nonempty JSON string array")
            try:
                with job.stage_lock(args.action) as lease:
                    return job.stage(args.action, "Run operator-specified tests" if test_argv else args.value,
                                     args.runner, args.logs, test_argv, lease)
            except BlockingIOError as exc:
                raise ValueError("this stage is already running") from exc
        if os.environ.get("PI_ROLE"):
            raise ValueError("gate commands are operator-only")
        with job.locked() as state:
            if args.action == "revise" and args.legacy_profile:
                job.migrate_legacy(state, args.legacy_profile)
                return 0
            job.current(state)
            if args.action in ("freeze", "revise"):
                getattr(job, args.action)(state)
            else:
                job.gate(state, args.action, args.value)
        return 0
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        print(f"Swarm handoff: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
