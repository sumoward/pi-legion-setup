"""WSL local queue with on-disk claims and exclusive worker leases."""

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import json
import math
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from supervisor import job_git, work_trail
from supervisor.herdr_runner import (JOB_ROLES, VERDICT_ROLES, HerdrClient, HerdrUnavailableError,
                                     HerdrUnreachableError, agent_label, parse_verdict, role_prompt)
from wsl.pi_handoff import TaskState, complete, handoff
from wsl.pi_local import BACKEND_OVERLOADED, ROLE_LIMITS, TURN_BUDGET, target as local_target
from wsl.pi_plan_gate import format_plan, gate_message, plan_gate_errors


HOME = Path.home()
PROFILES = {"basalt", "ollama"}
LEGACY = {"basalt/qwen4": "basalt", "ollama/qwen3.5:9b": "ollama"}
HELD, VERIFY_FAILED, VERDICT_FAILED, VERDICT_MISSING, TRANSIENT, ROLE_STOPPED = 69, 65, 66, 67, 75, 76
HERDR_PROMPT_CANCELLED = object()
MAX_ATTEMPTS = 3
# How long a dead job may hold its slot while Herdr does not answer at all.
HERDR_GRACE_SEC = 20
RETRYABLE_REASONS = {"transient_transport", "backend_overloaded"}
GUARD_KINDS = {"test", "check", "prompt", "routing"}
ENFORCED_KINDS = {"test", "check"}  # these kinds must name a tracked guard
GUARDS_FILE = Path(__file__).resolve().parents[1] / "supervisor" / "guards.json"
FAILOVER_CONFIG = Path(__file__).resolve().parents[1] / "config" / "cli-proxy.json"
NEEDS_REVIEW = "needs_review"  # built, but no tester or judge has passed it
STATES = (TaskState.QUEUED.value, TaskState.CLAIMED.value, TaskState.DONE.value, TaskState.FAILED.value,
          NEEDS_REVIEW, "cancelled", "duplicates", "rejected")
# Outcome quality per terminal dispatch state; held/retry dispatches
# built nothing, so they are "not-run", never a passed/failed quality.
RUN_QUALITY = {"done": "passed", NEEDS_REVIEW: "unreviewed", "failed": "failed", "cancelled": "cancelled",
               "held": "not-run", "retry": "retry"}


def run_record(key, token, evidence, state, reason, latency_sec):
    """One run-ledger row for a finished dispatch.

    Every run defaults to a free local model and tool: a run whose
    evidence is an established local provider+model is recorded with
    mode "free" and an explicit $0 cost. A run that never started
    carries no provider/model and no invented cost. Anything else that
    ran is a paid or remote escalation and must carry a written reason;
    without one the row is flagged ``escalationMissingReason`` rather
    than silently relabelled free.
    """
    provider = str(evidence.get("provider") or "")
    model = str(evidence.get("model") or "")
    local_default = provider.lower() in PROFILES and bool(model)
    escalated = bool(provider or model) and not local_default
    row = {
        "ts": now(),
        "taskId": key,
        "role": "supervisor",
        "event": "run_complete",
        "lease": token,
        "mode": "escalated" if escalated else "free",
        "profile": evidence.get("profile", "unavailable"),
        "provider": provider,
        "model": model,
        "tool": str(evidence.get("executionMode") or ""),
        "latencySec": latency_sec,
        "costUsd": 0.0 if local_default else None,
        # Why $0 is claimed: the sandbox can only reach one loopback model.
        "costBasis": evidence.get("costBasis") if local_default else None,
        "quality": RUN_QUALITY.get(str(state), "unknown"),
        "status": str(state),
        "reason": str(reason),
    }
    if escalated:
        written = str(evidence.get("escalationReason") or "").strip()
        if written:
            row["escalationReason"] = written[:300]
        else:
            row["escalationMissingReason"] = True
    return row


def unfinished_note(task):
    """Tell the next attempt about work left by one that ran out of turns."""
    if any(row.get("reason") == "turn_budget_exhausted" for row in task.get("attempts", [])):
        return ("An earlier attempt ran out of turns. Its unfinished changes are in /workspace: look at them "
                "first, finish only what is missing, and do not explore.\n")
    return ""


def turn_budget_note():
    """What a headless builder is told about its turns; Herdr panes have no limit."""
    turns = ROLE_LIMITS["worker1"][0]
    return (f"You have {turns} turns. Read in batches, start coding by turn {turns // 4}, test by turn "
            f"{turns // 2}, and by turn {turns - 2} stop and write what is done and what is left.\n")


class HerdrCleanupError(RuntimeError):
    pass


def _failover_settings():
    """Loaded failover settings; raises when they cannot be read, so the
    single advice handler below can report it."""
    from supervisor import failover  # lazily: installed copies may not carry it
    return failover.load_settings(FAILOVER_CONFIG)


# Named errors only: anything else is a bug and must stay visible.
_FAILOVER_ERRORS = (ImportError, OSError, ValueError, TypeError, KeyError,
                    AttributeError, RuntimeError)


def _failover_advice(task, reason):
    """Advice dict {lane, reason, ready} for a failed job in mode advise/on,
    or None; never raises, because advice must never change the job's own
    result. Mode off (or unreadable settings) records nothing; a crash
    prints one line to stderr and returns None."""
    try:
        from supervisor import failover
        settings = _failover_settings()
        if not settings:
            return None
        mode = (settings.get("failover") or {}).get("mode", "off")
        if mode not in ("advise", "on"):
            return None
        lane, why, ready = failover.suggest_lane(
            task, reason, task.get("attempts") or [], settings,
            lane_state=failover.read_lane_state(),
            now=datetime.now(timezone.utc))
        return {"lane": lane, "reason": why, "ready": ready}
    except _FAILOVER_ERRORS as exc:
        print(f"Supervisor: failover advice skipped: {exc}", file=sys.stderr)
        return None


def now():
    return datetime.now(timezone.utc).isoformat()


def load_guards(path=GUARDS_FILE):
    """Tracked guards: a nonempty JSON list of {id, description, argv}, each complete and unique."""
    try:
        guards = json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as exc:
        raise ValueError(f"guards file {path} is unreadable: {exc}") from exc
    except ValueError as exc:
        raise ValueError(f"guards file {path} is not valid JSON: {exc}") from exc
    if not isinstance(guards, list) or not guards:
        raise ValueError("the guards file must be a nonempty list")
    seen = set()
    for guard in guards:
        if (not isinstance(guard, dict)
                or not isinstance(guard.get("id"), str) or not guard["id"].strip()
                or not isinstance(guard.get("description"), str) or not guard["description"].strip()
                or not isinstance(guard.get("argv"), list) or not guard["argv"]
                or not all(isinstance(arg, str) and arg for arg in guard["argv"])):
            raise ValueError("each guard needs a nonempty id, description and nonempty argv")
        if guard["id"] in seen:
            raise ValueError(f"duplicate guard id: {guard['id']}")
        seen.add(guard["id"])
    return guards


def run_guards(guards, cwd, timeout=60):
    """Run each tracked argv without a shell from cwd; returns [(id, why)] for failures."""
    failures = []
    for guard in guards:
        try:
            rc = subprocess.run(guard["argv"], cwd=cwd, timeout=timeout).returncode
            why = None if rc == 0 else f"exit {rc}"
        except subprocess.TimeoutExpired:
            why = f"timed out after {timeout}s"
        except OSError as exc:
            why = str(exc)
        print(f"Guard {guard['id']}: {why or 'passed'}", flush=True)
        if why:
            failures.append((guard["id"], why))
    return failures


def version():
    """The commit this copy runs from, so installs can be compared."""
    root = Path(__file__).resolve().parents[1]
    try:
        child = subprocess.run(["git", "-C", root, "describe", "--always", "--dirty", "--exclude=*"],
                               capture_output=True, text=True, timeout=10)
        commit = child.stdout.strip() if child.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired):
        commit = ""
    return f"{commit or 'unknown commit (not a checkout)'} at {root}"


def start_service():
    """Run the queue now if its timer is on, instead of waiting for the next tick."""
    if "PI_QUEUE_DIR" in os.environ:
        return
    try:
        timer = subprocess.run(["systemctl", "--user", "is-active", "--quiet", "pi-supervisor.timer"],
                               capture_output=True, timeout=10)
        if timer.returncode == 0:
            subprocess.run(["systemctl", "--user", "start", "--no-block", "pi-supervisor.service"],
                           capture_output=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        pass  # the timer remains the backup


def task_id(value):
    if not isinstance(value, str):
        return ""
    value = re.sub(r"[^a-z0-9._-]+", "-", value.lower()).strip("-")[:40].rstrip("-")
    return value if value not in {".", ".."} else ""


def submission_payload(task):
    return {k: v for k, v in task.items() if not k.startswith("_") and k not in {"result", "attempts", "cancel"}}


def depends_on(task):
    depends = task.get("dependsOn")
    return [key for key in map(task_id, depends) if key] if isinstance(depends, list) else []


def validate_links(task):
    if "files" in task:
        job_git.validate_files(task["files"])
    depends = task.get("dependsOn", [])
    if not isinstance(depends, list) or not all(task_id(key) for key in depends):
        raise ValueError("dependsOn must be an array of task IDs")
    if task_id(task.get("id")) in map(task_id, depends):
        raise ValueError("a job cannot depend on itself")


def validate_pending_metadata(task):
    validate_links(task)
    attempts = task.get("attempts", [])
    if not isinstance(attempts, list) or any(
            not isinstance(row, dict) or not isinstance(row.get("reason"), str) for row in attempts):
        raise ValueError("invalid attempts")
    if not isinstance(task.get("result", {}), dict):
        raise ValueError("invalid result")
    due = task.get("_notBefore", 0)
    if type(due) not in {int, float} or (type(due) is float and not math.isfinite(due)):
        raise ValueError("invalid retry deadline")
    if "_claim" in task:
        claim = task["_claim"]
        if not isinstance(claim, dict) or not all(isinstance(claim.get(k), str) for k in ("lease", "at")):
            raise ValueError("invalid claim")


def read(path):
    if path.is_symlink():
        raise ValueError("queue entries must not be symlinks")
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, value):
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}")
    try:
        with tmp.open("x", encoding="utf-8") as out:
            json.dump(value, out, indent=2)
            out.write("\n")
            out.flush()
            os.fsync(out.fileno())
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def open_lock(path, *, create=True):
    fd = os.open(path, (os.O_CREAT if create else 0) | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    return os.fdopen(fd, "r+")


def process_start_time(pid):
    try:
        stat = Path(f"/proc/{pid}/stat").read_bytes()
        return int(stat.rsplit(b")", 1)[1].split()[19])
    except (OSError, IndexError, ValueError):
        return None


def process_alive(pid, probe, expected_start=None):
    if type(pid) is not int or not 0 < pid <= 2**31 - 1:
        return False
    try:
        probe(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    actual = process_start_time(pid) if expected_start is not None else None
    return actual is None or actual == expected_start


def stop_child(child):
    try:
        os.killpg(child.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    child.communicate()


class Queue:
    def __init__(self):
        self.root = Path(os.environ.get("PI_QUEUE_DIR", HOME / "pi-queue"))
        self.logs = Path(os.environ.get("PI_LOG_DIR", HOME / "pi-logs"))
        self.reports = Path(os.environ.get("PI_REPORT_DIR", HOME / "pi-reports"))
        self.ledger = Path(os.environ.get("PI_COST_LEDGER_PATH", self.logs / "cost-ledger.jsonl"))
        self.run_ledger = Path(os.environ.get("PI_RUN_LEDGER_PATH", self.logs / "run-ledger.jsonl"))
        self.corrections = Path(os.environ.get("PI_CORRECTIONS_PATH", self.logs / "corrections.jsonl"))
        self.trail = Path(os.environ.get("PI_WORK_TRAIL_PATH", self.logs / "work-trail.jsonl"))
        runner = Path(__file__).resolve().parents[1] / "wsl/pi_local.py"
        self.runner = Path(os.environ.get("PI_LOCAL_RUNNER", runner))
        self.helper = os.environ.get("PI_WORKTREE_HELPER", str(HOME / "pi-worktree.sh"))
        self.capacity = max(1, int(os.environ.get("PI_MAX_PARALLEL", "1")))
        for path in (self.root, *(self.root / state for state in STATES)):
            path.mkdir(parents=True, exist_ok=True)
            stat = path.stat()
            if path.is_symlink() or stat.st_uid != os.getuid() or stat.st_mode & 0o022:
                raise ValueError(f"queue directory must be writable only by its WSL operator: {path}")

    def path(self, state, key):
        return self.root / state / (key + ".json")

    @contextmanager
    def locked(self):
        with open_lock(self.root / ".lock") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    def control(self):
        path = self.root / "control.json"
        return read(path) if path.exists() else {"mode": "running"}

    def report(self, key, event, reason):
        self.reports.mkdir(parents=True, exist_ok=True)
        path = self.reports / (datetime.now().date().isoformat() + ".md")
        new = not path.exists()
        with path.open("a", encoding="utf-8") as out:
            if new:
                out.write("| Time | Task ID | Event | Details |\n|---|---|---|---|\n")
            details = " ".join(reason.replace("|", " ").splitlines())
            out.write(f"| {now()} | {key} | {event} | {details} |\n")

    def set_mode(self, mode, reason):
        with self.locked():
            write(self.root / "control.json", {"mode": mode, "reason": reason, "at": now(),
                                              "operatorUid": os.getuid()})
            self.report("-", mode, reason)

    def matching_paths(self, state, key):
        for path in sorted((self.root / state).glob("*.json")):
            try:
                task = read(path)
            except (OSError, ValueError):
                continue
            if isinstance(task, dict) and task_id(task.get("id")) == key:
                yield path

    def correction_entries(self):
        """Read the corrections ledger; any incomplete record raises ValueError."""
        if not self.corrections.exists():
            return []
        entries = []
        for number, line in enumerate(self.corrections.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
            except ValueError as exc:
                raise ValueError(f"corrections ledger line {number}: malformed JSON ({exc})") from exc
            guard = entry.get("guard") if isinstance(entry, dict) else None
            complete = (isinstance(entry, dict) and isinstance(entry.get("taskId"), str) and entry["taskId"]
                        and isinstance(guard, dict) and guard.get("kind") in GUARD_KINDS
                        and isinstance(guard.get("description"), str) and guard["description"].strip()
                        and all(isinstance(entry.get(field), str) and entry[field].strip()
                                for field in ("rootCause", "fix")))
            if not complete:
                raise ValueError(f"corrections ledger line {number}: not a complete guard record")
            entries.append(entry)
        return entries

    def failed_failures(self):
        """Map each failed task ID to (file name, failure reason); list unreadable files."""
        failures, broken = {}, []
        for path in sorted((self.root / "failed").glob("*.json")):
            try:
                task = read(path)
                key = task_id(task.get("id")) if isinstance(task, dict) else ""
                if not key:
                    raise ValueError("missing task ID")
                result = task.get("result", {})
                reason = result.get("reason") if isinstance(result, dict) else None
            except (OSError, ValueError, AttributeError):
                broken.append(path.name)
                continue
            failures.setdefault(key, (path.name, reason))
        return failures, broken

    def correct(self, key, root_cause, fix, guard_kind, guard, guard_id=None):
        """Record a failure correction: failure snapshot, root cause, fix and a permanent guard."""
        key = task_id(key)
        if not key:
            raise ValueError("correct requires a valid task ID")
        for name, value in (("root cause", root_cause), ("fix", fix),
                            ("guard description", guard)):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"correct requires a nonempty {name}")
        if guard_kind not in GUARD_KINDS:
            raise ValueError(f"guard kind must be one of: {', '.join(sorted(GUARD_KINDS))}")
        guard_record = {"kind": guard_kind, "description": guard.strip()}
        if guard_kind in ENFORCED_KINDS:
            # Refuse before the lock, so nothing is recorded for an unknown guard.
            if not isinstance(guard_id, str) or not guard_id.strip():
                raise ValueError(f"correct requires --guard-id naming a tracked guard for kind {guard_kind}")
            guard_id = guard_id.strip()
            if guard_id not in {tracked["id"] for tracked in load_guards()}:
                raise ValueError(f"unknown guard id: {guard_id} (tracked ids live in supervisor/guards.json)")
            guard_record["id"] = guard_id
        with self.locked():
            failure = None
            path = next(self.matching_paths("failed", key), None)
            if path is not None:
                try:
                    result = read(path).get("result", {})
                    failure = {"reason": result.get("reason"), "detail": result.get("detail"),
                               "file": str(path.relative_to(self.root))}
                except (OSError, ValueError, AttributeError):
                    failure = None
            entry = {"taskId": key, "recordedAt": now(), "failure": failure,
                     "rootCause": root_cause.strip(), "fix": fix.strip(), "guard": guard_record}
            self.corrections.parent.mkdir(parents=True, exist_ok=True)
            with self.corrections.open("a+b") as ledger:
                prefix = b""
                if ledger.tell():
                    ledger.seek(-1, os.SEEK_END)
                    if ledger.read(1) != b"\n":
                        prefix = b"\n"
                ledger.write(prefix + json.dumps(entry).encode("utf-8") + b"\n")
                ledger.flush()
                os.fsync(ledger.fileno())
            self.report(key, "corrected", f"{guard_kind} guard{': ' + guard_record['id'] if 'id' in guard_record else ''}: "
                                          f"{guard.strip()}")
        print(f"Recorded correction for {key}: permanent {guard_kind} guard registered.")

    def guards(self):
        """List permanent guards; fail when a recorded failure has no guard."""
        with self.locked():
            entries = self.correction_entries()
            failures, broken = self.failed_failures()
        guarded = {entry["taskId"] for entry in entries}
        unguarded = sorted(key for key in failures if key not in guarded)
        print(f"Guards: {len(entries)} recorded")
        for entry in entries:
            guard = entry["guard"]
            note = (f" (guard {guard['id']})" if guard.get("id") and guard["kind"] in ENFORCED_KINDS
                    else " (not enforced)")
            print(f"- {entry['taskId']} [{guard['kind']}]{note}: {guard['description']}")
        if unguarded or broken:
            sys.stdout.flush()
            print(f"{len(unguarded) + len(broken)} recorded failure(s) have no guard:", file=sys.stderr)
            for key in unguarded:
                name, reason = failures[key]
                print(f"- {key}: {reason} ({name})", file=sys.stderr)
            for name in broken:
                print(f"- unreadable failed entry ({name}): repair or remove it", file=sys.stderr)
            print("Record one with: pi-supervisor.sh correct <task-id> --root-cause <cause> "
                  "--fix <fix> --guard-kind <kind> --guard <description>", file=sys.stderr)
            return 1
        print(f"Failed entries: {len(failures)}; all guarded." if failures
              else "No guards needed: no failed entries.")
        return 0

    def unused_path(self, state, key):
        path = self.path(state, key)
        while path.exists() or path.is_symlink():
            path = self.path(state, f"{key}-{uuid.uuid4().hex}")
        return path

    def submit(self, task):
        key = task_id(task.get("id")) if isinstance(task, dict) else ""
        if not key:
            raise ValueError("submission requires a valid id")
        errors = plan_gate_errors(task.get("plan"))
        if errors:
            raise ValueError(gate_message(errors))
        validate_links(task)
        task = submission_payload(task)
        with self.locked():
            if any(next(self.matching_paths(state, key), None) for state in STATES[:6]):
                print(f"Duplicate submission ignored: {key}")
                return
            write(self.unused_path("queued", key), task)
        print(f"Queued: {key}")

    def cancel(self, key, reason):
        key = task_id(key)
        if not key:
            raise ValueError("cancel requires a valid task ID")
        with self.locked():
            claimed = next(self.matching_paths("claimed", key), None)
            pending = list(self.matching_paths("queued", key))
            cancelled = next(self.matching_paths("cancelled", key), None)
            if not (claimed or pending or cancelled):
                raise ValueError(f"no pending or active task: {key}")
            if claimed:
                task = read(claimed)
                if "_destination" not in task and "cancel" not in task:
                    task["cancel"] = {"reason": reason, "at": now(), "operatorUid": os.getuid()}
                    write(claimed, task)
                    self.report(key, "cancel-requested", reason)
            for path in pending:
                if claimed or cancelled:
                    self.archive_duplicate(path)
                    continue
                task = read(path)
                task["cancel"] = {"reason": reason, "at": now(), "operatorUid": os.getuid()}
                self.finish(path, task, "cancelled", "cancelled", reason)
                cancelled = True

    def finish(self, path, task, state, reason, detail, exit_code=None, **evidence):
        key = task_id(task.get("id")) or path.stem
        result = dict(status=state, reason=reason, detail=detail, exitCode=exit_code,
                      completedAt=now(), **evidence)
        task["result"] = result
        attempt = None
        if "_claim" in task:
            claim = task.pop("_claim")
            attempt = {"lease": claim["lease"], "startedAt": claim["at"], **result}
            if "handoff" in claim:
                record = claim["handoff"]
                complete(record, claim["lease"], "worker1", "passed" if state in {"done", NEEDS_REVIEW} else "stopped",
                         reason=reason, exitCode=exit_code)
                attempt["handoff"] = record
            task.setdefault("attempts", []).append(attempt)
            if state == "failed":
                # Advice only: recorded with the attempt (and so in the work
                # trail); nothing is ever dispatched elsewhere.
                advice = _failover_advice(task, reason)
                if advice:
                    attempt["failover"] = advice
        task["_destination"] = "queued" if state in {"held", "retry"} else state
        write(path, task)
        self.move_result(path, task)
        self.report(key, state, f"{reason}: {detail}")
        if attempt:
            try:
                work_trail.append(self.trail, key, task, attempt)
            except Exception as exc:  # the audit trail must never strand a queue entry
                print(f"Supervisor: work trail not written: {exc}", file=sys.stderr)

    def move_result(self, path, task):
        state = task["_destination"]
        if state not in STATES:
            raise ValueError("invalid completion state")
        if (self.root / state) == path.parent:
            return
        key = task_id(task.get("id")) or path.stem
        duplicates = list(self.matching_paths(state, key))
        if duplicates and state != "queued":
            self.archive_duplicate(path)
            return
        for duplicate in duplicates:
            self.archive_duplicate(duplicate)
        path.replace(self.unused_path(state, key))

    def archive_duplicate(self, path):
        path.rename(self.path("duplicates", f"{path.stem}-{uuid.uuid4().hex}"))
        self.report(path.stem, "duplicate", "duplicate submission retained without dispatch")

    def lease_file(self, token):
        return self.root / "claimed" / (token + ".lease")

    def quarantine_claim(self, path, error, task=None):
        quarantined = self.path("rejected", f"claimed-{uuid.uuid4().hex}")
        key = (task_id(task.get("id")) if isinstance(task, dict) else "") or task_id(path.stem) or "malformed-claim"
        detail = (f"malformed claimed entry preserved as {quarantined.name} ({type(error).__name__}); "
                  "inspect preserved claim, worktree and logs before any resubmission")
        receipt = {
            "id": key,
            "result": {
                "status": "failed",
                "reason": "malformed_claim",
                "detail": detail,
                "exitCode": None,
                "completedAt": now(),
                "originalFile": path.name,
                "quarantinedFile": str(quarantined),
                "error": f"{type(error).__name__}: {error}",
            },
        }
        failed_path = self.unused_path("failed", key)
        write(failed_path, receipt)
        try:
            path.rename(quarantined)
        except OSError:
            failed_path.unlink(missing_ok=True)
            raise
        self.report(key, "failed", f"malformed_claim: {detail}")

    def _validate_claimed(self, task):
        claim = task.get("_claim")
        if "_claim" in task:
            if not isinstance(claim, dict) or not all(isinstance(claim.get(k), str) for k in ("lease", "at")):
                raise ValueError("invalid claim metadata")
            if "handoff" in claim:
                record = claim["handoff"]
                if (not isinstance(record, dict) or
                        (record.get("revision"), record.get("owner"), record.get("status")) !=
                        (claim["lease"], "worker1", "running")):
                    raise ValueError("invalid claim handoff")
        if "attempts" in task and not isinstance(task["attempts"], list):
            raise ValueError("invalid attempts")
        cancel = task.get("cancel")
        if (cancel or isinstance(cancel, dict)) and (not isinstance(cancel, dict) or not isinstance(cancel.get("reason"), str)):
            raise ValueError("invalid cancel metadata")
        evidence = claim.get("evidence", {}) if claim else {}
        reserved = {"path", "task", "state", "reason", "detail", "exit_code", "status", "exitCode", "completedAt"}
        if not isinstance(evidence, dict) or any(not isinstance(k, str) or k in reserved for k in evidence):
            raise ValueError("invalid claim evidence")
        return claim, cancel if cancel else None, evidence

    def active(self, *, reap=True):
        count = 0
        for path in sorted((self.root / "claimed").glob("*.json")):
            task = None
            try:
                task = read(path)
                if not isinstance(task, dict):
                    raise ValueError("claimed entry must be a JSON object")
                if "_destination" in task:
                    dest = task["_destination"]
                    if not isinstance(dest, str) or dest not in STATES:
                        raise ValueError("invalid completion state")
            except (OSError, ValueError, TypeError) as error:
                if reap and (path.exists() or path.is_symlink()):
                    self.quarantine_claim(path, error, task)
                continue
            if "_destination" in task:
                if reap:
                    self.move_result(path, task)
                continue
            raw_claim = task.get("_claim")
            token = raw_claim.get("lease", "") if isinstance(raw_claim, dict) else ""
            if isinstance(raw_claim, dict):
                pid, pgid = raw_claim.get("pid"), raw_claim.get("pgid")
                pid_start = raw_claim.get("pidStart")
                if (process_alive(pid, os.kill, pid_start)
                        or process_alive(pgid, os.killpg, pid_start if pid == pgid else None)
                        or process_alive(raw_claim.get("childPgid"), os.killpg, raw_claim.get("childPgidStart"))):
                    count += 1
                    continue
            stale_lease = None
            if isinstance(token, str) and re.fullmatch(r"[a-f0-9]{32}", token):
                lease_path = self.lease_file(token)
                if lease_path.is_symlink() or lease_path.is_dir():
                    if reap:
                        self.quarantine_claim(path, ValueError("invalid lease file"), task)
                    continue
                try:
                    with open_lock(lease_path, create=False) as lock:
                        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except FileNotFoundError:
                    pass
                except BlockingIOError:
                    count += 1
                    continue
                else:
                    stale_lease = lease_path
            if not reap:
                continue
            try:
                _, cancel, evidence = self._validate_claimed(task)
            except (ValueError, TypeError, KeyError, AttributeError) as error:
                if path.exists() or path.is_symlink():
                    self.quarantine_claim(path, error, task)
                continue
            recorded = evidence.get("herdrPanes")
            panes = recorded.values() if isinstance(recorded, dict) else [evidence.get("herdrPane")]
            panes = [pane for pane in panes if isinstance(pane, str) and pane]
            if panes:
                try:
                    HerdrClient().close_panes(panes)
                except HerdrUnavailableError as exc:
                    since = raw_claim.get("herdrUnreachableSince")
                    unreachable = isinstance(exc, HerdrUnreachableError)
                    if unreachable and type(since) in (int, float) and not 0 <= time.time() - since < HERDR_GRACE_SEC:
                        evidence = {**evidence, "orphanPanes": panes}
                        print(f"Herdr unreachable ({exc}); releasing the dead job's slot", file=sys.stderr)
                    else:
                        if unreachable != (since is not None):
                            if unreachable:
                                raw_claim["herdrUnreachableSince"] = time.time()
                            else:
                                raw_claim.pop("herdrUnreachableSince")
                            write(path, task)
                            print(f"Could not close orphaned Herdr pane {exc}; keeping claim", file=sys.stderr)
                        count += 1
                        continue
            self.finish(path, task, "cancelled" if cancel else "failed",
                        "cancelled" if cancel else "ambiguous_side_effect",
                        cancel["reason"] if cancel else
                        "stale lease; inspect preserved worktree and logs before any resubmission",
                        **evidence)
            if stale_lease is not None:
                stale_lease.unlink(missing_ok=True)
        return count

    def waits_for_itself(self, task):
        waiting = {}
        for path in (self.root / "queued").glob("*.json"):
            try:
                queued = read(path)
            except (OSError, ValueError):
                continue
            if isinstance(queued, dict):
                waiting.setdefault(task_id(queued.get("id")), []).extend(depends_on(queued))
        start, seen, todo = task_id(task.get("id")), set(), depends_on(task)
        while todo:
            key = todo.pop()
            if key == start:
                return True
            if key not in seen:
                seen.add(key)
                todo += waiting.get(key, [])
        return False

    def dependency_commits(self, task):
        """({job: commit}, None) when all are done, else (None, why it must be held or None to wait)."""
        commits = {}
        waiting = False
        if self.waits_for_itself(task):
            return None, "its dependencies form a loop"
        for key in depends_on(task):
            state, path = next(((state, path) for state in STATES[:6]
                                for path in self.matching_paths(state, key)), (None, None))
            result = read(path).get("result") if path else None
            result = result if isinstance(result, dict) else {}
            if state == "queued" and str(result.get("reason")).startswith("dependency_"):
                return None, f"{key} is held"
            if state in {"queued", "claimed"}:
                waiting = True
                continue
            commit = result.get("commit") if state == "done" else None
            if not isinstance(commit, str) or not commit:
                return None, f"{key} is {state or 'not in the queue'}" + (" without a commit" if state == "done" else "")
            commits[key] = commit
        return (None, None) if waiting else (commits, None)

    def dependencies_ready(self, path, task, key):
        if not task.get("dependsOn"):
            return True
        commits, blocked = self.dependency_commits(task)
        previous = task.get("result", {})
        if blocked and previous.get("detail") != blocked:
            self.finish(path, task, "held", "dependency_blocked", blocked)
        if commits is None:
            return False
        if previous.get("reason") != "dependency_conflict":
            return True
        # Stay held until someone has resolved the merge on the job's own branch.
        try:
            return job_git.contains(Path(task["repo"]).expanduser(), f"pi/{key}", commits.values())
        except (OSError, KeyError, TypeError):
            return False

    def claim(self, seen):
        earliest = None
        pending = {}
        for path in sorted((self.root / "queued").glob("*.json")):
            try:
                task = read(path)
                key = task_id(task.get("id")) if isinstance(task, dict) else ""
                if not key:
                    raise ValueError("missing task ID")
                validate_pending_metadata(task)
            except (OSError, ValueError) as error:
                rejected = self.path("rejected", f"invalid-{uuid.uuid4().hex}")
                path.rename(rejected)
                self.report(path.stem, "rejected",
                            f"invalid_payload: malformed pending entry preserved as {rejected.name} ({type(error).__name__})")
                continue
            pending.setdefault(key, []).append((path, task))
        for key, entries in pending.items():
            if any(next(self.matching_paths(state, key), None) for state in STATES[1:6]):
                for path, _ in entries:
                    self.archive_duplicate(path)
                continue
            claim_path = self.path("claimed", key)
            if key in seen or claim_path.exists() or claim_path.is_symlink():
                continue
            # Planless copies leave before comparison so they cannot hold a corrected one.
            gated = []
            for path, task in entries:
                errors = plan_gate_errors(task.get("plan"))
                if not errors or task.get("cancel"):
                    gated.append((path, task))
                    continue
                rejected = self.path("rejected", f"invalid-{uuid.uuid4().hex}")
                path.rename(rejected)
                self.report(key, "rejected",
                            f"plan_gate: job preserved as {rejected.name}: {'; '.join(errors)}")
            entries = gated
            if not entries:
                continue
            path, task = max(entries, key=lambda entry: len(entry[1].get("attempts", [])))
            payload = submission_payload(task) | {"id": key}
            if any(submission_payload(copy) | {"id": key} != payload for _, copy in entries):
                for entry_path, entry_task in entries:
                    if entry_task.get("result", {}).get("reason") != "conflicting_payloads":
                        self.finish(entry_path, entry_task, "held", "conflicting_payloads",
                                    "pending entries share this task ID but differ; inspect all copies before dispatch")
                continue
            for copy_path, _ in entries:
                if copy_path != path:
                    self.archive_duplicate(copy_path)
            if task.get("cancel"):
                continue
            due = task.get("_notBefore", 0)
            if due > time.time():
                earliest = due if earliest is None else min(earliest, due)
                continue
            if not self.dependencies_ready(path, task, key):
                continue
            token = uuid.uuid4().hex
            lock = open_lock(self.lease_file(token))
            try:
                fcntl.flock(lock, fcntl.LOCK_EX)
                task.pop("_destination", None)
                task["_claim"] = {
                    "lease": token, "at": now(),
                    "handoff": handoff(key, "build", token, "worker1", "Run queued local build"),
                }
                write(path, task)
                path.replace(claim_path)
                child = subprocess.Popen(
                    [sys.executable, __file__, "_worker", key, token, str(lock.fileno())],
                    pass_fds=(lock.fileno(),), start_new_session=True,
                )
                task["_claim"].update(pid=child.pid, pgid=child.pid, pidStart=process_start_time(child.pid))
                write(claim_path, task)
            finally:
                lock.close()
            return (child, key, token), earliest
        return None, earliest

    def once(self, sync=False):
        children = {}
        seen = set()
        with open_lock(self.root / ".poller") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                print("A supervisor poller already owns refill.")
                return
            while True:
                due = None
                with self.locked():
                    active = self.active()
                    running = self.control()["mode"] == "running"
                    if running:
                        while active < (1 if sync else self.capacity):
                            job, due = self.claim(seen | {key for _, key, _ in children.values()})
                            if not job:
                                break
                            child, key, token = job
                            children[child.pid] = (child, key, token)
                            active += 1
                if children:
                    pid, status = os.wait()
                    child, key, token = children.pop(pid)
                    child.returncode = os.waitstatus_to_exitcode(status)
                    if child.returncode == HELD:
                        seen.add(key)
                    with self.locked():
                        if not self.path("claimed", key).exists():
                            self.lease_file(token).unlink(missing_ok=True)
                elif active:
                    time.sleep(0.2)
                elif running and due is not None:
                    time.sleep(min(0.2, max(0, due - time.time())))
                else:
                    return

    def owned_task(self, key, token):
        path = self.path("claimed", key)
        task = read(path)
        if task.get("_claim", {}).get("lease") != token or "_destination" in task:
            raise ValueError("stale worker completion")
        return path, task

    def run_child(self, argv, key, token, fd, log, *, timeout, cwd=None, prompt=None,
                  stdout=None, running_cancel_result=None):
        with self.locked():
            path, task = self.owned_task(key, token)
            if task.get("cancel"):
                return None
            child = subprocess.Popen(argv, cwd=cwd, stdin=subprocess.PIPE if prompt else subprocess.DEVNULL,
                                     stdout=log if stdout is None else stdout, stderr=log,
                                     start_new_session=True,
                                     pass_fds=(fd,))
            try:
                task["_claim"].update(childPgid=child.pid, childPgidStart=process_start_time(child.pid))
                write(path, task)
            except BaseException:
                stop_child(child)
                raise
        try:
            deadline = time.monotonic() + timeout
            payload = prompt.encode() if prompt else None
            while True:
                try:
                    child.communicate(input=payload, timeout=0.2)
                    return child.returncode
                except subprocess.TimeoutExpired:
                    payload = None
                with self.locked():
                    _, task = self.owned_task(key, token)
                    cancelled = bool(task.get("cancel"))
                if cancelled or time.monotonic() >= deadline:
                    return running_cancel_result if cancelled else 124
        finally:
            if child.returncode is None:
                stop_child(child)
            with self.locked():
                path, task = self.owned_task(key, token)
                task["_claim"].pop("childPgid")
                task["_claim"].pop("childPgidStart")
                write(path, task)

    def save_evidence(self, key, token, evidence):
        with self.locked():
            path, task = self.owned_task(key, token)
            task["_claim"]["evidence"] = evidence
            write(path, task)
            return bool(task.get("cancel"))

    def run_herdr(self, runner, key, token, fd, log, worktree, deadline, profile, prompt, evidence):
        """Run lead, builder, tester and judge in turn, each in its own pane of one job tab."""
        client = HerdrClient()
        workspace = client.find_workspace()

        def pane_env(role):
            return {"PI_TASK_ID": key, "PI_LOCAL_PROFILE": profile, "PI_ROLE": role}

        tab = client.create_job_tab(workspace, key, worktree, pane_env("lead"), "lead")

        def cancelled():
            with self.locked():
                _, task = self.owned_task(key, token)
                return bool(task.get("cancel"))

        def pane_evidence(role):
            return dict(executionMode="herdr", herdrWorkspace=tab.workspace_id, herdrTab=tab.tab_id,
                        herdrPane=tab.panes[role], herdrAgent=agent_label(key, role),
                        herdrPanes=dict(tab.panes))

        def out_of_time():
            if time.monotonic() < deadline:
                return False
            evidence.update(provider="", model="")  # no model has been prompted yet
            return True

        def stop_startup(rc):
            evidence.update(pane_evidence(list(tab.panes)[-1]))
            cause = "the job was cancelled" if rc is None else "the job deadline passed"
            work_trail.decided(evidence, "visible Herdr panes", "the headless runner",
                               f"Herdr was available; {cause} during pane startup, before any prompt")
            return rc

        try:
            # Every agent is ready before the first prompt, so a Herdr failure can still fall back.
            for role, anchor, direction, read_only, _ in JOB_ROLES:
                # "job-" keeps these apart from the interactive wall's "lead" and "worker*" labels.
                if out_of_time():
                    return stop_startup(124)
                if anchor:
                    tab.add_role_pane(client, role, worktree, pane_env(role), anchor, direction, f"job-{role}")
                if self.save_evidence(key, token, evidence | pane_evidence(role)):
                    return stop_startup(None)
                if not anchor:
                    client.rename_pane(tab.panes[role], f"job-{role}")
                argv = runner + ["--lead-strict"] if read_only else runner
                label = agent_label(key, role)
                if cancelled() or not client.start_agent(label, tab.panes[role], argv, cancelled, deadline):
                    return stop_startup(None if cancelled() or not out_of_time() else 124)
                tab.agents[role] = label

            reports = {}
            cancelled_result = None  # HERDR_PROMPT_CANCELLED once a model has run
            work_trail.decided(evidence, "visible Herdr panes", "the headless runner", "Herdr was available")
            for role, _, _, _, brief in JOB_ROLES:
                evidence.update(pane_evidence(role))
                if self.save_evidence(key, token, evidence):
                    return cancelled_result
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    if cancelled_result is None:
                        evidence.update(provider="", model="")
                    return 124
                log.write(f"=== {role} ===\n".encode())
                label = tab.agents[role]
                step = work_trail.ran(evidence, f"herdr agent prompt {label} (sandboxed pi_local.py {profile})")
                self.save_evidence(key, token, evidence)
                try:
                    rc = self.run_child(client.prompt_argv(label, role_prompt(role, brief, prompt, reports)),
                                        key, token, fd, log, cwd=worktree, timeout=remaining,
                                        running_cancel_result=HERDR_PROMPT_CANCELLED)
                    step["exit"] = None if rc is HERDR_PROMPT_CANCELLED else rc
                    if rc == 0 and not client.wait_settled(label, cancelled, deadline):
                        return HERDR_PROMPT_CANCELLED if time.monotonic() < deadline else 124
                finally:
                    output = client.read_agent_output(label, tab.panes[role])
                    log.write((output + "\n" if output else "Herdr returned no pane output\n").encode())
                if rc != 0:
                    return cancelled_result if rc is None else rc
                cancelled_result = HERDR_PROMPT_CANCELLED
                reports[role] = output
            verdicts = {role: parse_verdict(reports.get(role, "")) for role in VERDICT_ROLES}
            evidence["roleVerdicts"] = verdicts
            self.save_evidence(key, token, evidence)
            if "fail" in verdicts.values():
                return VERDICT_FAILED
            if any(verdict != "pass" for verdict in verdicts.values()):
                return VERDICT_MISSING
            return 0
        finally:
            try:
                client.close_panes(tab.panes.values())
            except HerdrUnavailableError as exc:
                raise HerdrCleanupError(f"Could not close Herdr pane {exc}; keeping claim") from exc

    def execute(self, task, key, token, fd, log, evidence):
        profile = task.get("localProfile")
        source = "submission localProfile"
        if profile is None:
            model = task.get("model")
            if model in (None, "fallback/free"):
                profile = os.environ.get("PI_LOCAL_PROFILE", "basalt")
                source = "PI_LOCAL_PROFILE or the basalt default"
            elif isinstance(model, str):
                profile = LEGACY.get(model)
                source = f"legacy model {model}"
        if not isinstance(profile, str) or profile not in PROFILES or not self.runner.is_file():
            return "held", "profile_unavailable", "request localProfile basalt or ollama and install the isolated runner", HELD
        evidence["profile"] = profile
        repo = task.get("repo")
        repo = Path(repo).expanduser() if isinstance(repo, str) and repo else None
        if repo is None or not (repo / ".git").exists():
            return "failed", "invalid_payload", "missing local Git repository", 1
        timeout = task.get("timeoutSec", os.environ.get("PI_TASK_TIMEOUT_SEC", "1800"))
        try:
            timeout = int(timeout)
            if timeout <= 0:
                raise ValueError
        except (ValueError, TypeError):
            return "failed", "invalid_payload", "timeoutSec must be positive", 1

        runner = [sys.executable, str(self.runner), profile]
        work_trail.decided(evidence, f"local profile {profile}", "another backend or a paid model", source)
        step = work_trail.ran(evidence, f"pi_local.py {profile} --check")
        rc = step["exit"] = self.run_child(runner + ["--check"], key, token, fd, log,
                                           timeout=90 if profile == "basalt" else 30)
        if rc is None:
            return "cancelled", "cancelled", "", None
        if rc:
            work_trail.decided(evidence, "holding the job", "switching backend", "the profile failed readiness")
            return "held", "profile_unavailable", "selected local profile did not pass readiness; see log", rc
        with tempfile.TemporaryFile() as output:
            step = work_trail.ran(evidence, f"pi-worktree.sh create {repo} {key}")
            rc = step["exit"] = self.run_child([self.helper, "create", str(repo), key], key, token, fd,
                                               log, timeout=timeout, stdout=output)
            output.seek(0)
            data = output.read().decode(errors="replace")
            log.write(data.encode())
        if rc is None:
            return "cancelled", "cancelled", "", None
        if rc or not data.strip():
            return "failed", "worktree_error", "could not prepare worktree; see log", rc
        worktree = data.splitlines()[-1]
        evidence.update(worktree=worktree, branch=f"pi/{key}")
        if task.get("files") or task.get("dependsOn"):
            try:
                job_git.require_job_branch(worktree, f"pi/{key}")
            except OSError as exc:
                log.write(f"{exc!a}\n".encode())
                return "failed", "worktree_error", f"the worktree cannot be committed: {exc!a}"[:300], 1
        if task.get("dependsOn"):
            with self.locked():
                commits, blocked = self.dependency_commits(task)
            if commits is None:
                return "held", "dependency_blocked", blocked or "a dependency is no longer done", HELD
            for dependency, commit in commits.items():
                step = work_trail.ran(evidence, f"git merge {commit} ({dependency})")
                try:
                    job_git.merge_dependency(worktree, f"pi/{key}", dependency, commit)
                except OSError as exc:
                    step["exit"] = 1
                    log.write(f"{exc}\n".encode())
                    return ("held", "dependency_conflict",
                            f"could not merge {dependency}; merge {commit} into pi/{key} by hand, or cancel", HELD)
                step["exit"] = 0
            evidence["dependencies"] = commits
        self.save_evidence(key, token, evidence)
        criteria = task.get("acceptanceCriteria") or []
        if not isinstance(criteria, list):
            return "failed", "invalid_payload", "acceptanceCriteria must be an array", 1
        body = task.get("prompt") or task.get("purpose") or task.get("title") or "Queued task"
        prompt = f"Task ID: {key}\nInstructions: {body}\n" + unfinished_note(task)
        prompt += "".join(f"- {item}\n" for item in criteria)
        prompt += format_plan(task.get("plan"))
        files = task.get("files")
        if task.get("dependsOn"):
            prompt += f"Already merged into this branch: {', '.join(evidence['dependencies'])}.\n"
        if files:
            prompt += f"Change only these files: {', '.join(files)}.\n"
        prompt += ("Work only in /workspace and run relevant tests. Never push, merge, publish or access "
                   "secrets. Git history is read-only here, so nobody in this job can commit: leave changes "
                   f"in the worktree for the {'supervisor' if files else 'operator'} to commit"
                   f"{' once the checks pass' if files else ' and review'}, and never fail the work only "
                   "because it is uncommitted. Report changes and test receipts.\n")
        args = runner + ["--headless"]
        verify = task.get("verifyArgv")
        if verify is not None:
            if not isinstance(verify, list) or not verify or not all(isinstance(arg, str) and arg for arg in verify):
                return "failed", "invalid_payload", "verifyArgv must be a nonempty string array", 1
            args += ["--verify-argv", json.dumps(verify)]
        evidence["verification"] = "not requested" if verify is None else "not run"
        # Persist the resolved provider/model as result evidence only
        # now that execution is actually starting: the requested
        # localProfile/model may have resolved (fallback/env/legacy)
        # to a different profile, and a held/unstarted dispatch must
        # not claim a model it never ran. pi_local.target() is the
        # established profile -> model mapping (basalt -> qwen4,
        # ollama -> qwen3.5:9b). Claim evidence is updated first so a
        # stale-lease finish preserves the attribution too.
        own_runner = self.runner.resolve() == (Path(__file__).resolve().parents[1] / "wsl/pi_local.py")
        evidence.update(provider=profile, model=local_target(profile)[1],
                        costBasis="loopback-relay" if own_runner else "custom-runner-unverified")
        deadline = time.monotonic() + timeout
        unstaged = None
        try:
            rc = self.run_herdr(runner, key, token, fd, log, worktree, deadline, profile, prompt, evidence)
        except HerdrUnavailableError as exc:
            message = f"Herdr unavailable ({exc}); falling back to headless runner"
            log.write(f"{message}\n".encode())
            print(f"[pi_supervisor] {key}: {message}", file=sys.stderr, flush=True)
            evidence.update(executionMode="headless", herdrFallbackReason=str(exc))
            work_trail.decided(evidence, "the headless runner", "visible Herdr panes", f"Herdr unavailable: {exc}")
            step = work_trail.ran(evidence, f"pi_local.py {profile} --headless"
                                  + (f" --verify-argv {json.dumps(verify)}" if verify else ""))
            self.save_evidence(key, token, evidence)
            rc = step["exit"] = self.run_child(args, key, token, fd, log, cwd=worktree,
                                               timeout=timeout, prompt=prompt + turn_budget_note())
            if verify and rc in {0, VERIFY_FAILED}:
                evidence["verification"] = "passed" if rc == 0 else "failed"
        else:
            if rc is None:
                evidence.update(provider="", model="")
            elif rc is HERDR_PROMPT_CANCELLED:
                rc = None
            elif rc == 0 and verify is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    rc = 124
                else:
                    if files:  # the check runs after the judge, so fix what was judged first
                        unstaged = self.stage_work(key, worktree, files, log)
                    step = work_trail.ran(evidence, f"pi_local.py {profile} --test-only {json.dumps(verify)}")
                    rc = step["exit"] = self.run_child(runner + ["--test-only", json.dumps(verify)], key,
                                                       token, fd, log, cwd=worktree, timeout=remaining)
                    if rc not in {None, 0, ROLE_STOPPED, 124}:
                        rc = VERIFY_FAILED
                    if rc in {0, VERIFY_FAILED}:
                        evidence["verification"] = "passed" if rc == 0 else "failed"
                    elif rc in {ROLE_STOPPED, 124}:
                        evidence["verification"] = "timed out"
        if rc is None:
            return "cancelled", "cancelled", "", None
        if rc == 0:
            verdicts = evidence.get("roleVerdicts")
            if isinstance(verdicts, dict) and all(verdicts.get(role) == "pass" for role in VERDICT_ROLES):
                if files:
                    return unstaged or self.commit_work(task, key, worktree, log, evidence)
                return "done", "success", "tester and judge passed", 0
            return NEEDS_REVIEW, "not_reviewed", "built without a tester or judge; review the worktree before use", 0
        if rc == VERDICT_FAILED and evidence.get("executionMode") == "herdr":
            verdicts = evidence.get("roleVerdicts", {})
            summary = ", ".join(f"{role}={verdicts.get(role, 'missing')}" for role in VERDICT_ROLES)
            work_trail.decided(evidence, "failing the job", "marking it done",
                               f"role verdicts did not pass ({summary})")
            return "failed", "role_verdict_failed", f"role verdict failed ({summary}); see log", rc
        if rc == VERDICT_MISSING and evidence.get("executionMode") == "herdr":
            verdicts = evidence.get("roleVerdicts", {})
            summary = ", ".join(f"{role}={verdicts.get(role, 'missing')}" for role in VERDICT_ROLES)
            work_trail.decided(evidence, "failing the job", "marking it done",
                               f"missing or unparseable role verdict ({summary})")
            return "failed", "role_verdict_missing", f"missing or unparseable role verdict ({summary}); see log", rc
        if rc == BACKEND_OVERLOADED:
            tries = sum(row.get("reason") in RETRYABLE_REASONS for row in task.get("attempts", [])) + 1
            if task.get("idempotent") is True and tries < MAX_ATTEMPTS:
                evidence["retryDelaySec"] = 2 ** tries
                work_trail.decided(evidence, "a delayed retry", "failing now",
                                   f"idempotent, attempt {tries} of {MAX_ATTEMPTS}")
                return "retry", "backend_overloaded", "Basalt returned HTTP 429; backing off", rc
            work_trail.decided(evidence, "lead review", "another retry", "retry cap reached or not idempotent")
            return "failed", "backend_overloaded", "Basalt HTTP 429 retry cap reached or work not marked idempotent; lead review required", rc
        if rc == TURN_BUDGET:
            # A clean stop with every change kept in the worktree, so one
            # more attempt may finish it. Not a replay, so it need not be
            # idempotent: the sandbox has no network and writes only there.
            earlier = task.get("attempts", [])
            if (len(earlier) + 1 < MAX_ATTEMPTS
                    and not any(row.get("reason") == "turn_budget_exhausted" for row in earlier)):
                evidence["retryDelaySec"] = 0
                work_trail.decided(evidence, "one more attempt", "failing now", "out of turns for the first time")
                return "retry", "turn_budget_exhausted", "out of turns; continuing once in the same worktree", rc
            work_trail.decided(evidence, "lead review", "another attempt", "out of turns again, or no attempts left")
            return "failed", "turn_budget_exhausted", "out of turns with no retry left; make the job smaller", rc
        if rc in {ROLE_STOPPED, 124}:
            work_trail.decided(evidence, "stopping", "an automatic retry", "role ceiling or timeout")
            return "failed", "role_stopped", "role ceiling or no progress; inspect worktree and log before continuing", rc
        if rc == HELD:
            # Readiness was lost before execution: no model ran.
            evidence.update(provider="", model="")
            return "held", "profile_unavailable", "profile lost readiness before execution; see log", rc
        if rc == VERIFY_FAILED:
            work_trail.decided(evidence, "failing the job", "a retry", "failed verification is never retried")
            return "failed", "deterministic_test_failure", "operator-specified sandbox verification failed; see log", rc
        if rc == TRANSIENT:
            # No model request was delivered: no model ran.
            evidence.update(provider="", model="")
            tries = sum(row.get("reason") in RETRYABLE_REASONS for row in task.get("attempts", [])) + 1
            if task.get("idempotent") is True and tries < MAX_ATTEMPTS:
                evidence["retryDelaySec"] = 2 ** tries
                work_trail.decided(evidence, "a delayed retry", "failing now",
                                   f"idempotent, attempt {tries} of {MAX_ATTEMPTS}")
                return "retry", "transient_transport", "no model request was delivered; backing off", rc
            work_trail.decided(evidence, "lead review", "another retry", "retry cap reached or not idempotent")
            return "failed", "transient_transport", "retry cap reached or work not marked idempotent; lead review required", rc
        work_trail.decided(evidence, "lead review", "replaying the job", "side effects are unknown")
        return "failed", "ambiguous_side_effect", f"runner exit {rc}; lead review required; see log", rc

    def stage_work(self, key, worktree, files, log):
        """Stage the judged files; returns a needs_review outcome when they are not exactly what was asked."""
        try:
            changed = job_git.changes(worktree, files)
            extra = sorted(set(changed) - set(files))
            if extra:
                return self.unexpected("changed files the job does not list", extra, log)
            if not changed:
                return NEEDS_REVIEW, "no_changes", "checks passed but the job changed nothing", 0
            job_git.stage(worktree, f"pi/{key}", list(changed))
            hidden = job_git.left_out(worktree, files)
            if hidden:
                return self.unexpected("Git ignores files the job lists", hidden, log)
        except (OSError, ValueError) as exc:
            log.write(f"{exc!a}\n".encode())
            return NEEDS_REVIEW, "commit_failed", "checks passed but the work could not be staged; see log", 0
        return None

    @staticmethod
    def unexpected(what, names, log):
        log.write(f"{what}: {names!a}\n".encode())
        return NEEDS_REVIEW, "unexpected_files", f"{what}: {', '.join(map(ascii, names))[:300]}", 0

    def commit_work(self, task, key, worktree, log, evidence):
        """Commit a passed job to its own branch; anything unexpected waits for a person."""
        if evidence["verification"] != "passed":
            return NEEDS_REVIEW, "not_committed", "no verifyArgv passed, so the work was not committed", 0
        try:
            changed = job_git.changes(worktree, task["files"])
            late = sorted(name for name, differs in changed.items() if differs)
            if late:
                return self.unexpected("the check changed files after the judge", late, log)
            title = " ".join(str(task.get("title") or key).replace("\0", " ").split())
            step = work_trail.ran(evidence, f"git commit ({len(changed)} files on pi/{key})")
            evidence["commit"] = job_git.commit_staged(worktree, f"pi/{key}", f"{title}\n\nSwarm-Job: {key}")
            step["exit"] = 0
        except (OSError, ValueError) as exc:
            log.write(f"{exc!a}\n".encode())
            return NEEDS_REVIEW, "commit_failed", "checks passed but the commit failed; see log", 0
        return "done", "success", "tester and judge passed; work committed", 0

    def worker(self, key, token, fd):
        with self.locked():
            path, task = self.owned_task(key, token)
            self.logs.mkdir(parents=True, exist_ok=True)
            started = time.monotonic()
            log_path = self.logs / f"sup-{key}-{token}.log"
            # provider/model keys are always present in worker result
            # evidence; empty means execution never started, so the
            # build ledger must not infer a model from the profile.
            evidence = {"logFile": str(log_path), "provider": "", "model": ""}
            task["_claim"]["evidence"] = evidence.copy()
            write(path, task)
            self.report(key, "claimed", f"lease={token}")
        with log_path.open("xb", buffering=0) as log:
            try:
                outcome = self.execute(task, key, token, fd, log, evidence)
            except HerdrCleanupError as exc:
                log.write(f"{exc}\n".encode())
                return 1
            except (OSError, ValueError, TypeError) as exc:
                log.write(f"Supervisor error: {exc}\n".encode())
                outcome = ("failed", "ambiguous_side_effect", "supervisor error; lead review required", 1)
        with self.locked():
            path, task = self.owned_task(key, token)
            state, reason, detail, rc = outcome
            if task.get("cancel"):
                state, reason, detail = "cancelled", "cancelled", task["cancel"]["reason"]
            if state == "retry":
                task["_notBefore"] = time.time() + evidence["retryDelaySec"]
            else:
                task.pop("_notBefore", None)
            self.finish(path, task, state, reason, detail, rc, **evidence)
            try:
                with self.ledger.open("a", encoding="utf-8") as ledger:
                    ledger.write(json.dumps(dict(ts=now(), taskId=key, role="supervisor",
                                                 event="supervisor_complete", mode="free", exitCode=rc,
                                                 model=f"local/{evidence.get('profile', 'unavailable')}",
                                                 lease=token, status=state, reason=reason)) + "\n")
            except OSError as exc:
                print(f"Supervisor: audit ledger not written: {exc}", file=sys.stderr)
            try:
                self.run_ledger.parent.mkdir(parents=True, exist_ok=True)
                with self.run_ledger.open("a", encoding="utf-8") as runs:
                    runs.write(json.dumps(run_record(
                        key, token, evidence, state, reason,
                        round(time.monotonic() - started, 3))) + "\n")
            except OSError as exc:
                print(f"Supervisor: run ledger not written: {exc}", file=sys.stderr)
        return HELD if state == "held" else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("once").add_argument("--sync", action="store_true")
    for command in ("report", "status", "submit"):
        commands.add_parser(command)
    guards = commands.add_parser("guards", help="list recorded guards; --run executes the tracked guards")
    guards.add_argument("--run", action="store_true")
    correct = commands.add_parser("correct", help="Record a failure correction with a permanent guard")
    correct.add_argument("task_id")
    correct.add_argument("--root-cause", required=True)
    correct.add_argument("--fix", required=True)
    correct.add_argument("--guard-kind", required=True, choices=sorted(GUARD_KINDS))
    correct.add_argument("--guard", required=True)
    correct.add_argument("--guard-id", help="tracked guard id from supervisor/guards.json; "
                                            "required for kind test or check")
    commands.add_parser("morning", help="print the decision log for recent runs").add_argument(
        "count", nargs="?", type=int, default=5)
    for command in ("pause", "drain", "resume", "cancel"):
        sub = commands.add_parser(command)
        if command == "cancel":
            sub.add_argument("task_id")
        sub.add_argument("reason")
    worker = commands.add_parser("_worker", help=argparse.SUPPRESS)
    worker.add_argument("task_id")
    worker.add_argument("token")
    worker.add_argument("fd", type=int)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        queue = Queue()
        if args.command in (None, "once"):
            queue.once(getattr(args, "sync", False))
        elif args.command == "_worker":
            if not re.fullmatch(r"[a-f0-9]{32}", args.token):
                raise ValueError("invalid lease token")
            if not os.path.samestat(os.fstat(args.fd), queue.lease_file(args.token).stat()):
                raise ValueError("invalid lease descriptor")
            return queue.worker(args.task_id, args.token, args.fd)
        elif args.command == "submit":
            queue.submit(json.load(sys.stdin))
            start_service()
        elif args.command == "status":
            with queue.locked():
                print(f"Active jobs : {queue.active(reap=False)} / {queue.capacity}")
                print(f"Version     : {version()}")
                print("Admission   : " + json.dumps(queue.control()))
                for state in STATES:
                    print(f"{state.title():12}: {len(list((queue.root / state).glob('*.json')))}")
        elif args.command == "report":
            path = queue.reports / (datetime.now().date().isoformat() + ".md")
            print(path.read_text(encoding="utf-8") if path.exists() else f"No report yet ({path}).")
        elif args.command == "guards":
            if args.run:
                failures = run_guards(load_guards(), Path(__file__).resolve().parents[1])
                for guard_id, why in failures:
                    print(f"Guard {guard_id} failed: {why}", file=sys.stderr)
                return 1 if failures else 0
            return queue.guards()
        elif args.command == "correct":
            queue.correct(args.task_id, args.root_cause, args.fix, args.guard_kind, args.guard,
                          args.guard_id)
        elif args.command == "morning":
            print(work_trail.morning_text(work_trail.latest(queue.trail, args.count), queue.trail))
        else:
            reason = args.reason.strip()
            if not reason:
                raise ValueError("an operator reason is required")
            if args.command == "cancel":
                queue.cancel(args.task_id, reason)
            else:
                queue.set_mode({"pause": "paused", "drain": "draining", "resume": "running"}[args.command], reason)
                if args.command == "drain":
                    while True:
                        with queue.locked():
                            if not queue.active():
                                break
                        time.sleep(0.2)
    except (OSError, ValueError) as exc:
        print(f"Supervisor: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
