#!/usr/bin/env python3
"""Release switchboard jobs to the Pi Swarm queue once the jobs they wait for have landed.

A job has landed when a commit reachable from the build branch carries the line
`Switchboard-Job: SB-01`. A queue "done" is not enough: the next job starts from the
branch, so it would not see work that nobody has committed.

    python3 switchboard/release.py                 # show every job and what it waits for
    python3 switchboard/release.py --submit        # queue every ready job
    python3 switchboard/release.py --submit --only SB-01
    python3 switchboard/release.py --retry SB-04 --note "what went wrong"
    python3 switchboard/release.py --check         # validate the job file
"""
import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from wsl.pi_plan_gate import plan_gate_errors  # noqa: E402

JOBS = Path(__file__).with_name("jobs.json")
QUEUE = Path(os.environ.get("PI_QUEUE_DIR", Path.home() / "pi-queue"))
SUPERVISOR = Path(os.environ.get("PI_SUPERVISOR", ROOT / "supervisor" / "pi_supervisor.py"))
STATES = ("queued", "claimed", "done", "needs_review", "failed", "held", "rejected", "cancelled")


def load():
    return json.loads(JOBS.read_text(encoding="utf-8"))


def check(data):
    """Return every problem in the job file; an empty list means it is usable."""
    errors, jobs = [], {}
    for job in data["jobs"]:
        if job["key"] in jobs:
            errors.append(f"{job['key']}: duplicate key")
        jobs[job["key"]] = job
    for key, job in jobs.items():
        errors += [f"{key}: {error}" for error in plan_gate_errors(job.get("plan"))]
        errors += [f"{key}: waits for unknown {dep}" for dep in job["dependsOn"] if dep not in jobs]
        if job["phase"] not in data["phases"]:
            errors.append(f"{key}: unknown phase")
        if not job.get("files") or not job.get("verifyArgv"):
            errors.append(f"{key}: needs files and verifyArgv")
    seen, stack = set(), set()

    def visit(key):
        if key in stack:
            errors.append(f"{key}: dependency loop")
        elif key in jobs and key not in seen:
            stack.add(key)
            for dep in jobs[key]["dependsOn"]:
                visit(dep)
            stack.discard(key)
            seen.add(key)

    for key in jobs:
        visit(key)
    return errors


def landed():
    log = subprocess.run(["git", "-C", str(ROOT), "log", "--format=%B"], check=True, capture_output=True, text=True).stdout
    return set(re.findall(r"^Switchboard-Job:\s*(SB-\d+)\s*$", log, re.MULTILINE))


def attempts(key):
    """Queue records for a job, newest attempt last: [(attempt, state)]."""
    found = []
    for state in STATES:
        for path in (QUEUE / state).glob("*.json"):
            try:
                name = json.loads(path.read_text(encoding="utf-8")).get("id", "")
            except (OSError, ValueError, AttributeError):
                continue
            match = re.fullmatch(re.escape(key.lower()) + r"(?:-r(\d+))?", str(name))
            if match:
                found.append((int(match[1] or 1), state))
    return sorted(found)


def opened(data):
    """Phases whose gate the operator has recorded in switchboard/gates.json."""
    try:
        gates = json.loads(JOBS.with_name("gates.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        gates = {}
    except ValueError as exc:
        sys.exit(f"switchboard/gates.json cannot be read: {exc}")
    if not isinstance(gates, dict):
        sys.exit("switchboard/gates.json must name each phase and its record")
    # A gate is open only by a written record, never by a bare true or "no".
    return {phase for phase in data["phases"]
            if isinstance(gates.get(phase), str)
            and gates[phase].strip().lower() not in ("", "closed", "no", "false", "0")}


def situation(job, done, gates):
    if job["key"] in done:
        return "landed"
    waiting = [dep for dep in job["dependsOn"] if dep not in done]
    if job["phase"] not in gates:
        return f"gate {job['phase']} closed"
    if waiting:
        return "waits for " + ", ".join(waiting)
    tries = attempts(job["key"])
    if tries:
        return f"{tries[-1][1]} (attempt {tries[-1][0]})"
    return "ready"


def payload(job, attempt=1, note=""):
    prompt = "\n".join([
        f"Switchboard job {job['key']}: {job['title']}.",
        "Read switchboard/CONTRACT.md first. It fixes the names, states and rules.",
        "Edit only: " + ", ".join(job["files"]) + ".",
        job["prompt"],
        "Keep it small: standard library, no new framework, no extra features.",
    ] + ([f"Earlier attempt failed: {note}"] if note else []))
    return {
        "id": job["key"].lower() + (f"-r{attempt}" if attempt > 1 else ""),
        "title": f"{job['key']} {job['title']}",
        "repo": str(ROOT),
        "localProfile": "basalt",
        "prompt": prompt,
        "plan": job["plan"],
        "acceptanceCriteria": job["plan"]["successCriteria"],
        "verifyArgv": job["verifyArgv"],
        "timeoutSec": job["timeoutSec"],
        "idempotent": False,
        "budgetCapUsd": 0,
    }


def submit(task):
    subprocess.run([sys.executable, str(SUPERVISOR), "submit"], input=json.dumps(task), text=True, check=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--submit", action="store_true")
    parser.add_argument("--only", metavar="SB-NN")
    parser.add_argument("--retry", metavar="SB-NN")
    parser.add_argument("--note", default="")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    data = load()
    errors = check(data)
    if errors or args.check:
        print("\n".join(errors) or f"{len(data['jobs'])} jobs, no problems")
        return 1 if errors else 0
    jobs = {job["key"]: job for job in data["jobs"]}
    for key in filter(None, (args.only, args.retry)):
        if key not in jobs:
            parser.error(f"unknown job {key}")
    done, gates = landed(), opened(data)
    if args.retry:
        job, tries = jobs[args.retry], attempts(args.retry)
        if situation(job, done, gates).split()[0] not in ("failed", "cancelled", "done"):
            print(f"{args.retry} cannot be retried: {situation(job, done, gates)}")
            return 1
        if tries[-1][0] >= data["maxAttempts"]:
            print(f"{args.retry} has had {tries[-1][0]} attempts. Give it to: {job['escalateTo']}")
            return 1
        if not args.note.strip():
            parser.error("--retry needs --note saying what went wrong")
        submit(payload(job, tries[-1][0] + 1, args.note.strip()))
        return 0
    for job in data["jobs"]:
        state = situation(job, done, gates)
        print(f"{job['key']}  {job['phase']}  {state:32}  {job['title']}")
        if args.submit and state == "ready" and args.only in (None, job["key"]):
            submit(payload(job))
    return 0


if __name__ == "__main__":
    sys.exit(main())
