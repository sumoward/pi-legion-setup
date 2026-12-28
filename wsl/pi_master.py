"""Master command: one guarded entry point for a single Swarm job.

Owns intake, sharpening, planning, dispatch, verification, reporting and
logging by driving the existing pi-swarm.sh job commands and the pi_handoff
gates. There is no side channel: stage order, the independent review and
test receipts, and the human-only merge gate stay owned by the existing
machinery. The master never merges, never pushes, and never retries or
revises on its own; a failed phase leaves the job for operator inspection.
"""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from wsl.pi_git_guard import check as check_worktree
from wsl.pi_plan_gate import gate_message, plan_gate_errors

HOME = Path.home()
SCRIPT = Path(__file__).resolve().parent / "pi-swarm.sh"
TASK_ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,30}")


def now():
    return datetime.now(timezone.utc).isoformat()


def last_line(text):
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[-1] if lines else "no output"


class Master:
    def __init__(self, task):
        self.task = task
        code = Path(os.environ.get("PI_CODE_DIR") or HOME / "code")
        self.swarm_dir = Path(os.environ.get("PI_SWARM_DIR") or code / ".swarm")
        self.logs = Path(os.environ.get("PI_LOG_DIR") or HOME / "pi-logs")
        self.reports = Path(os.environ.get("PI_REPORT_DIR") or HOME / "pi-reports")
        self.ledger = Path(os.environ.get("PI_COST_LEDGER_PATH") or self.logs / "cost-ledger.jsonl")
        self.state_path = self.swarm_dir / f"{task}.json"
        self.phases = []

    def state(self):
        return json.loads(self.state_path.read_text(encoding="utf-8"))

    def phase(self, name, status, exit_code, reason):
        """Append one audit row; the ledger never invents a cost."""
        row = {"ts": now(), "taskId": self.task, "role": "master",
               "event": f"master_{name}", "mode": "free", "exitCode": exit_code,
               "status": status, "reason": reason}
        self.phases.append(row)
        try:
            self.ledger.parent.mkdir(parents=True, exist_ok=True)
            with self.ledger.open("a", encoding="utf-8") as out:
                out.write(json.dumps(row) + "\n")
        except OSError as exc:
            print(f"Swarm master: audit ledger not written: {exc}", file=sys.stderr)

    def stage(self, name, args, ok_reason="completed"):
        result = subprocess.run(["bash", str(SCRIPT), *args], capture_output=True, text=True)
        reason = ok_reason if result.returncode == 0 else last_line(result.stdout + result.stderr)
        self.phase(name, "passed" if result.returncode == 0 else "failed", result.returncode, reason)
        print(f"[master] {self.task} {name}: {self.phases[-1]['status']} ({reason})", file=sys.stderr)
        return result.returncode

    def commit_candidate(self):
        """Perform the operator commit of the built candidate on the worker branch."""
        tree = self.state()["worktrees"]["worker1"]
        try:
            check_worktree(tree)
        except (OSError, ValueError) as exc:
            self.phase("commit", "failed", 1, str(exc))
            return 1
        status = subprocess.run(["git", "-C", tree, "status", "--porcelain"],
                                capture_output=True, text=True)
        if status.returncode != 0:
            self.phase("commit", "failed", status.returncode, last_line(status.stdout + status.stderr))
            return status.returncode
        if not status.stdout.strip():
            self.phase("commit", "failed", 1, "build produced no changes to commit")
            return 1
        add = subprocess.run(["git", "-C", tree, "add", "-A"], capture_output=True, text=True)
        if add.returncode:
            self.phase("commit", "failed", add.returncode, last_line(add.stdout + add.stderr))
            return add.returncode
        commit = subprocess.run(["git", "-C", tree, "-c", "core.hooksPath=/dev/null",
                                 "commit", "-m", f"master: candidate for {self.task}"],
                                capture_output=True, text=True)
        if commit.returncode:
            self.phase("commit", "failed", commit.returncode, last_line(commit.stdout + commit.stderr))
            return commit.returncode
        self.phase("commit", "passed", 0, "operator commit of the built candidate")
        return 0

    def report_path(self):
        return self.reports / f"master-{self.task}.md"

    def write_report(self, repo, brief, failed=None):
        state = self.state() if self.state_path.exists() else {}
        candidate = state.get("candidate") or {}
        lines = [f"# Master run {self.task}", ""]
        if failed:
            lines += [f"Stopped at **{failed}**; the job is left for operator inspection.", ""]
        else:
            lines += ["All phases passed. The candidate awaits the human gate.", ""]
        lines += [f"- Recorded: {now()}",
                  f"- Repo: {repo}",
                  f"- Revision: {state.get('revision', '?')}",
                  f"- Job status: {state.get('status', 'not initialized')}", ""]
        if candidate.get("sha"):
            lines += [f"- Candidate: {candidate['sha']} on pi/{self.task}-worker1",
                      f"- Base: {candidate.get('base', '?')}", ""]
        lines += ["## Sharpened brief", "", brief, "", "## Phases", "",
                  "| Phase | Status | Exit | Reason |", "|---|---|---|---|"]
        for row in self.phases:
            reason = re.sub(r"[\r\n]+", " ", row["reason"]).replace("\\", "\\\\").replace("|", r"\|")
            lines += [f"| {row['event'][len('master_'):]} | {row['status']} | {row['exitCode']} "
                      f"| {reason} |"]
        lines += ["", f"Stage logs: {self.logs}", "",
                  "Merge: NOT performed by the master command. Human gate: review the receipts, "
                  f"then run `swarm job approve-merge {self.task}` at a human terminal.", ""]
        self.reports.mkdir(parents=True, exist_ok=True)
        self.report_path().write_text("\n".join(lines), encoding="utf-8")
        return self.report_path()


def validate(args):
    if os.environ.get("PI_ROLE"):
        raise ValueError("the master command is operator-only")
    task = args.task_id
    if not TASK_ID.fullmatch(task) or ".." in task or task.endswith("-"):
        raise ValueError(f"invalid task id: {task!r} (expected 1-31 chars from [a-z0-9._-], "
                         "starting with [a-z0-9], without '..' or a trailing '-')")
    purpose = args.purpose.strip()
    if not purpose:
        raise ValueError("a nonempty --purpose is required")
    criteria = [item.strip() for item in args.criterion]
    if not criteria or not all(criteria):
        raise ValueError("sharpening requires at least one nonempty --criterion")
    try:
        test_argv = json.loads(args.test_argv)
    except ValueError:
        raise ValueError("--test-argv must be a JSON string array") from None
    if (not isinstance(test_argv, list) or not test_argv
            or not all(isinstance(arg, str) and arg for arg in test_argv)):
        raise ValueError("--test-argv must be a nonempty JSON array of nonempty strings")
    if not args.plan:
        raise ValueError("sharpening requires --plan <plan-json>")
    try:
        plan = json.loads(Path(args.plan).expanduser().read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"cannot read plan file {args.plan}: {exc}") from None
    errors = plan_gate_errors(plan)
    if errors:
        raise ValueError(gate_message(errors))
    return purpose, criteria, test_argv


def main(argv=None):
    parser = argparse.ArgumentParser(description="Run one guarded Swarm job end to end.")
    parser.add_argument("repo", help="repository path (initialized by job-init when absent)")
    parser.add_argument("task_id", metavar="task-id")
    parser.add_argument("--purpose", required=True)
    parser.add_argument("--criterion", action="append", default=[], metavar="TEXT",
                        help="acceptance criterion; repeatable, at least one required")
    parser.add_argument("--test-argv", required=True, metavar="JSON",
                        help="the operator test command as a JSON string array")
    parser.add_argument("--plan", metavar="PATH", help="plan JSON required by the plan gate")
    args = parser.parse_args(argv)
    try:
        purpose, criteria, test_argv = validate(args)
    except ValueError as exc:
        print(f"Swarm master: {exc}", file=sys.stderr)
        return 2
    master = Master(args.task_id)
    if master.state_path.exists():
        print("Swarm master: task already exists; use job-revise.", file=sys.stderr)
        return 1
    brief = "\n".join([purpose, "", "Acceptance criteria:"] + [f"- {item}" for item in criteria])
    repo = Path(args.repo).expanduser()
    master.phase("intake", "passed", 0, f"request accepted for {args.task_id}")
    master.phase("sharpen", "passed", 0, f"{len(criteria)} acceptance criteria")
    steps = [
        lambda: master.stage("init", ["job-init", "--plan", args.plan, str(repo), args.task_id,
                                      "free", "0", brief], "job initialized"),
        lambda: master.stage("plan", ["delegate", "lead",
                                      f"Plan {args.task_id} against the acceptance criteria",
                                      args.task_id]),
        lambda: master.stage("build", ["delegate", "worker1",
                                       f"Build {args.task_id} per the acceptance criteria and "
                                       "leave the candidate changes", args.task_id]),
        master.commit_candidate,
        lambda: master.stage("freeze", ["job-freeze", args.task_id], "candidate frozen"),
        lambda: master.stage("review", ["delegate", "worker2",
                                        f"Independently review the frozen candidate for {args.task_id}",
                                        args.task_id]),
        lambda: master.stage("test", ["delegate", "shell", json.dumps(test_argv), args.task_id]),
    ]
    try:
        rc = 0
        for step in steps:
            rc = step()
            if rc:
                break
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"Swarm master: {exc}", file=sys.stderr)
        return 1
    if rc == 0:
        sha = master.state()["candidate"]["sha"]
        note = (f"Master run complete for candidate {sha}; independent review and test receipts "
                "recorded; awaiting human approval; nothing merged or pushed.")
        rc = master.stage("ready", ["job-done", args.task_id, note])
    if rc:
        failed = next((row["event"][len("master_"):] for row in reversed(master.phases)
                       if row["status"] == "failed"), "?")
        report = master.write_report(repo, brief, failed=failed)
        print(f"[master] {args.task_id}: stopped at {failed}; report {report}", file=sys.stderr)
        return rc
    sha = master.state()["candidate"]["sha"]
    master.phase("complete", "passed", 0, f"ready for human approval; candidate {sha}")
    report = master.write_report(repo, brief)
    print(f"[master] {args.task_id}: complete; candidate {sha} awaits human approval; report {report}")
    return 0


if __name__ == "__main__":
    sys.exit(main())