"""Pi Swarm lane: dispatch through the supervisor queue (SB-05).

Dispatch calls ``supervisor/pi_supervisor.py submit`` as a subprocess
with a full plan object (the supervisor's plan gate rejects anything
less); poll and health only read the queue directory
(``PI_QUEUE_DIR``, default ``~/pi-queue``).  Nothing here talks to a
model, and no queue record text is ever treated as a command.

Outcome mapping, from the queue record (directory + ``result``):

- ``queued`` -> progress; a ``held`` result -> question (an operator
  must look), a ``retry`` result -> progress.
- ``claimed`` -> progress (including "cancellation requested").
- ``done`` -> completion **only** when the record says it was
  verified: tester and judge verdicts both ``pass`` and no failed
  verification.  A ``done`` record without that evidence is unclear
  and becomes a question, never a success.
- ``needs_review`` -> question: built, but nobody has passed it.
- a failed tester/judge verdict or failed verification -> failure,
  whatever directory the record sits in.
- ``failed`` / ``rejected`` / ``cancelled`` -> failure.
- no record, or only a duplicates-archive copy -> ``unknown``.
  Missing is never success.
- an unreadable record, conflicting terminal records, or a record
  whose ``result`` disagrees with its directory -> question (unclear).

Dispatch is idempotent on ``task.client_id``: the external id is
derived deterministically from it (slug plus a short hash, so ids
that differ only in punctuation or past the supervisor's 40-character
truncation still differ), an existing queue record for that id is
returned instead of resubmitting, and the supervisor itself ignores
duplicate submissions.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import shlex
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .base import (
    Health, Lane, LaneError, LaneEvent, lane_environment, task_client_id,
    task_field)

# Queue directories the supervisor maintains (supervisor/pi_supervisor.py
# STATES).  "held"/"retry" are result statuses whose records live back
# in queued/, not directories of their own.
QUEUE_STATES = (
    "queued",
    "claimed",
    "done",
    "failed",
    "needs_review",
    "cancelled",
    "duplicates",
    "rejected",
)
_TERMINAL = ("done", "failed", "needs_review", "cancelled")
# Most authoritative first when several records share one id.  A
# duplicates-archive copy never outranks the real record.
_PRIORITY = {state: rank for rank, state in enumerate(
    ("done", "failed", "needs_review", "cancelled",
     "claimed", "queued", "rejected", "duplicates"))}

_REPO_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_SUPERVISOR = _REPO_ROOT / "supervisor" / "pi_supervisor.py"

# Registry/config keys this lane accepts and ignores, so a lane-file
# entry can be handed over whole.  Anything else unknown is an error.
_IGNORED_CONFIG_KEYS = {"adapter", "enabled", "voice", "url"}


def _supervisor_task_id(value: Any) -> str:
    """The supervisor's own id normalisation (pi_supervisor.task_id)."""
    if not isinstance(value, str):
        return ""
    value = re.sub(r"[^a-z0-9._-]+", "-", value.lower()).strip("-")[:40].rstrip("-")
    return value if value not in {".", ".."} else ""


def external_id_for(client_id: Any) -> str:
    """Deterministic supervisor task id for a switchboard client_id."""
    client_id = str(client_id)
    slug = _supervisor_task_id(client_id)[:24].strip("-.") or "task"
    digest = hashlib.sha256(client_id.encode("utf-8")).hexdigest()[:12]
    return f"sb-{slug}-{digest}"


_redact_line = None


def _clean(text: Any, limit: int = 240) -> str:
    """One plain line of record text, redacted, safe to speak/store.

    Record text is data from a file an AI may have written; it is
    collapsed, truncated and passed through
    ``swarm-history/redaction.py``.  If the redaction rules cannot be
    loaded the text is dropped rather than shown raw.
    """
    global _redact_line
    text = " ".join(str(text or "").split())
    if not text:
        return ""
    if _redact_line is None:
        path = _REPO_ROOT / "swarm-history" / "redaction.py"
        try:
            spec = importlib.util.spec_from_file_location(
                "switchboard_pi_redaction", path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            _redact_line = module.redact_line
        except Exception:
            return ""
    return _redact_line(text)[:limit].rstrip()


def _text_field(task: Any, *names: str) -> str:
    for name in names:
        value = task_field(task, name)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _full_plan(task: Any, title: str, prompt: str, repo: str) -> dict:
    """A complete plan object for the supervisor's plan gate.

    A plan supplied with the task is used as given (the gate judges
    it); otherwise one is stated from the task itself.
    """
    plan = task_field(task, "plan")
    if isinstance(plan, Mapping):
        return dict(plan)
    criteria = task_field(task, "acceptanceCriteria") or task_field(
        task, "acceptance_criteria")
    if not (isinstance(criteria, list) and criteria
            and all(isinstance(item, str) and item.strip() for item in criteria)):
        criteria = [
            f"The work described is done: {title}",
            "Relevant tests pass and the tester and judge both pass it",
            "Changes are left uncommitted in the worktree for review",
        ]
    return {
        "why": f"Brian asked Pi Swarm to do this through the switchboard: {title}",
        "how": prompt,
        "successCriteria": criteria,
        "nonGoals": [
            "Merging, pushing, publishing, sending, buying or deleting anything",
            "Changing files the task does not name",
        ],
        "inputs": [f"The repository at {repo}", "The task prompt above"],
        "stopConditions": [
            "The task is unclear or needs a decision only Brian can make",
            "A step would need approval, a secret, or spending money",
        ],
        "assumptions": [
            "The selected free local Pi profile is ready",
            "The repository named is the right checkout to work in",
        ],
    }


class PiQueueLane(Lane):
    """Async lane backed by the Pi Swarm supervisor queue.

    ``queue_dir`` defaults to ``$PI_QUEUE_DIR`` or ``~/pi-queue``;
    passing it explicitly also points the supervisor subprocess at it
    (and at sibling log/report folders, unless the environment already
    sets those), which is how tests use a real temporary queue without
    touching the real one.  ``command`` overrides the supervisor argv
    prefix (list or string); ``supervisor`` overrides just the script
    path.  ``env`` is merged over the process environment without its secrets; a value of
    ``None`` removes that variable.  ``repo`` is the checkout jobs
    work in unless a task names its own.
    """

    def __init__(
        self,
        id: str | Mapping[str, Any] = "pi",
        name: str | None = None,
        *,
        queue_dir: str | Path | None = None,
        supervisor: str | Path | None = None,
        command: str | list[str] | tuple[str, ...] | None = None,
        repo: str | Path | None = None,
        env: Mapping[str, str | None] | None = None,
        timeout_sec: int | None = None,
        submit_timeout: float = 30.0,
        local_profile: str | None = None,
        live: bool = False,
        cost_class: str = "free",
        private_ok: bool = True,
        allow_paid: bool = False,
        **extra_config: Any,
    ) -> None:
        # A whole lane-file entry may be handed over as one mapping.
        if isinstance(id, Mapping):
            entry = dict(id)
            id = entry.pop("id", "pi")
            name = name or entry.pop("name", None) or entry.pop("spoken_name", None) \
                or entry.pop("spokenName", None)
            queue_dir = queue_dir or entry.pop("queue_dir", None) \
                or entry.pop("queueDir", None)
            command = command or entry.pop("command", None)
            repo = repo or entry.pop("repo", None)
            live = bool(entry.pop("live", live))
            cost_class = entry.pop("cost_class", None) \
                or entry.pop("costClass", None) or cost_class
            private_ok = bool(entry.pop("private_ok", entry.pop("privateOk", private_ok)))
            allow_paid = bool(entry.pop("allow_paid", entry.pop("allowPaid", allow_paid)))
            extra_config = {**entry, **extra_config}
        unknown = set(extra_config) - _IGNORED_CONFIG_KEYS
        if unknown:
            raise TypeError(
                f"PiQueueLane got unexpected config keys: {sorted(unknown)}")
        if live:
            raise ValueError("the Pi Swarm queue lane is async; it cannot converse")
        super().__init__(
            id, name or "Pi Swarm", live=False, cost_class=cost_class,
            private_ok=private_ok, allow_paid=allow_paid)

        self._env_overrides = dict(env) if env else {}
        merged = self._merged_env()
        self._explicit_queue_dir = queue_dir is not None
        if queue_dir is not None:
            self.queue_dir = Path(queue_dir).expanduser()
        elif merged.get("PI_QUEUE_DIR"):
            self.queue_dir = Path(merged["PI_QUEUE_DIR"]).expanduser()
        else:
            self.queue_dir = Path.home() / "pi-queue"
        self.repo = str(Path(repo).expanduser()) if repo else str(_REPO_ROOT)
        self.timeout_sec = timeout_sec
        self.submit_timeout = float(submit_timeout)
        self.local_profile = local_profile
        if command is not None:
            argv = shlex.split(command) if isinstance(command, str) else list(command)
            if not argv or not all(isinstance(arg, str) and arg for arg in argv):
                raise ValueError("command must be a nonempty argv list or string")
            # A lane file may spell the whole dispatch command,
            # ".../pi_supervisor.py submit"; the subcommand is ours
            # to append (submit for dispatch, cancel for cancel).
            if argv[-1] == "submit":
                argv = argv[:-1]
            # Resolve a repo-relative supervisor path so the lane
            # works from any working directory.
            argv = [str(_REPO_ROOT / arg)
                    if arg.endswith(".py") and not Path(arg).is_absolute()
                    and (_REPO_ROOT / arg).is_file() else arg
                    for arg in argv]
            if not argv:
                raise ValueError("command must name the supervisor, not just submit")
            self._argv = argv
        else:
            script = Path(supervisor).expanduser() if supervisor else _DEFAULT_SUPERVISOR
            self._argv = [sys.executable, str(script)]
        self._by_client_id: dict[str, str] = {}

    # -- environment / subprocess ----------------------------------------

    def _merged_env(self) -> dict[str, str]:
        return lane_environment(self._env_overrides)

    def _subprocess_env(self) -> dict[str, str]:
        env = self._merged_env()
        if self._explicit_queue_dir:
            # Point the supervisor at this queue.  Setting PI_QUEUE_DIR
            # also stops the supervisor kicking its systemd timer,
            # which is right for a non-default queue (and for tests);
            # with the default queue the variable is left alone so
            # the timer kick still happens.
            env["PI_QUEUE_DIR"] = str(self.queue_dir)
            env.setdefault("PI_LOG_DIR", str(self.queue_dir.parent / "pi-logs"))
            env.setdefault("PI_REPORT_DIR", str(self.queue_dir.parent / "pi-reports"))
        return env

    def _run_supervisor(self, *args: str, payload: dict | None = None):
        return subprocess.run(
            [*self._argv, *args],
            input=json.dumps(payload) if payload is not None else None,
            capture_output=True, text=True,
            timeout=self.submit_timeout, env=self._subprocess_env())

    # -- queue records (read-only) ----------------------------------------

    def _records(self, external_id: str) -> tuple[list[tuple[str, dict, float]], bool]:
        """(matching (state, record, mtime) list, unreadable-name-match).

        Records are matched by the ``id`` inside the file, as the
        supervisor matches them, so a renamed record still counts and
        a file that merely shares the name does not.
        """
        matches: list[tuple[str, dict, float]] = []
        unreadable = False
        for state in QUEUE_STATES:
            folder = self.queue_dir / state
            try:
                paths = sorted(folder.glob("*.json"))
            except OSError:
                continue
            for path in paths:
                try:
                    if path.is_symlink():
                        raise ValueError("queue entries must not be symlinks")
                    record = json.loads(path.read_text(encoding="utf-8"))
                    if not isinstance(record, dict):
                        raise ValueError("queue record is not an object")
                except (OSError, ValueError):
                    if path.stem == external_id:
                        unreadable = True
                    continue
                if _supervisor_task_id(record.get("id")) == external_id:
                    try:
                        mtime = path.stat().st_mtime
                    except OSError:
                        mtime = 0.0
                    matches.append((state, record, mtime))
        return matches, unreadable

    def _record(self, external_id: str) -> tuple[str, dict] | None:
        """The one authoritative (state, record), or None if missing.

        Raises LaneError for genuinely unclear sets (conflicting
        terminal records); poll turns that into a question.
        """
        matches, unreadable = self._records(external_id)
        if not matches:
            if unreadable:
                raise LaneError("the queue record is unreadable")
            return None
        terminal = {state for state, _, _ in matches if state in _TERMINAL}
        if len(terminal) > 1:
            raise LaneError(
                "conflicting queue records: " + ", ".join(sorted(terminal)))
        state, record, _ = min(matches, key=lambda item: (_PRIORITY[item[0]], -item[2]))
        if state == "duplicates":
            return None  # retained copy only; the real record is missing
        return state, record

    # -- health ------------------------------------------------------------

    def _check_health(self) -> Health:
        script = self._argv[-1] if len(self._argv) > 1 else self._argv[0]
        if len(self._argv) > 1 and not Path(script).is_file():
            return Health(False, f"{self.name} supervisor not found: {script}")
        if self.queue_dir.is_symlink():
            return Health(False, f"{self.name} queue is a symlink: {self.queue_dir}")
        if self.queue_dir.exists():
            if not self.queue_dir.is_dir():
                return Health(False, f"{self.name} queue is not a folder: {self.queue_dir}")
            mode = self.queue_dir.stat().st_mode
            if mode & 0o022:
                return Health(
                    False,
                    f"{self.name} queue folder is writable by others; "
                    "the supervisor will refuse it")
            detail = f"{self.name} queue is at {self.queue_dir}"
        else:
            parent = self.queue_dir.parent
            if not parent.is_dir() or not os.access(parent, os.W_OK):
                return Health(
                    False, f"{self.name} queue cannot be created under {parent}")
            detail = f"{self.name} queue will be created at {self.queue_dir}"
        return Health(True, detail)

    # -- dispatch ------------------------------------------------------------

    def _dispatch(self, task: Any) -> str:
        client_id = task_client_id(task)
        known = self._by_client_id.get(client_id)
        if known is not None:
            return known
        external_id = external_id_for(client_id)
        try:
            existing = self._record(external_id)
        except LaneError:
            existing = True  # a record exists but is unclear; do not resubmit
        if existing is not None:
            self._by_client_id[client_id] = external_id
            return external_id

        title = _text_field(task, "title") or _text_field(task, "prompt", "purpose")
        prompt = _text_field(task, "prompt", "purpose") or title
        if not prompt:
            raise LaneError(f"{self.name} dispatch needs a title or prompt")
        repo = _text_field(task, "repo", "repository", "cwd", "workdir") or self.repo
        timeout = task_field(task, "timeoutSec") or task_field(task, "timeout_sec") \
            or task_field(task, "timeout") or self.timeout_sec or 1800
        payload: dict[str, Any] = {
            "id": external_id,
            "title": title,
            "prompt": prompt,
            "createdBy": "switchboard",
            "lane": self.id,
            "clientId": client_id,
            "repo": repo,
            "plan": _full_plan(task, title, prompt, repo),
            "idempotent": task_field(task, "idempotent") is True,
            "budgetCapUsd": 0.0,
            "timeoutSec": int(timeout),
            "humanApprovalRequired": ["merge", "publish", "send", "spend", "delete"],
        }
        criteria = task_field(task, "acceptanceCriteria") \
            or task_field(task, "acceptance_criteria")
        if isinstance(criteria, list) and criteria:
            payload["acceptanceCriteria"] = criteria
        verify = task_field(task, "verifyArgv") or task_field(task, "verify_argv")
        if isinstance(verify, list) and verify:
            payload["verifyArgv"] = verify
        profile = _text_field(task, "localProfile", "local_profile") or self.local_profile
        if profile:
            payload["localProfile"] = profile
        priority = _text_field(task, "priority")
        if priority:
            payload["priority"] = priority

        try:
            child = self._run_supervisor("submit", payload=payload)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise LaneError(f"{self.name} submit did not run: {exc}") from exc
        if child.returncode != 0:
            detail = _clean(child.stderr or child.stdout) or f"exit {child.returncode}"
            raise LaneError(f"{self.name} submit was refused: {detail}")
        # Confirm from the queue itself, not just the submit output:
        # "Queued"/"Duplicate submission ignored" plus a record on
        # disk is acceptance; anything else is not success.
        try:
            accepted = self._record(external_id) is not None
        except LaneError:
            accepted = True
        if not accepted:
            raise LaneError(
                f"{self.name} submit reported success but no queue record "
                f"for {external_id} can be found")
        self._by_client_id[client_id] = external_id
        return external_id

    # -- poll ------------------------------------------------------------------

    def _poll(self, external_id: str) -> list[LaneEvent]:
        external_id = _supervisor_task_id(external_id) or str(external_id)
        try:
            found = self._record(external_id)
        except LaneError as exc:
            return [LaneEvent(
                key=f"{external_id}:question:unclear",
                kind="question",
                summary=(f"{self.name} has an unclear result for {external_id}: "
                         f"{exc}. Can you look at the queue record?"))]
        if found is None:
            return [self.unknown_event(external_id, "no queue record found")]
        state, record = found
        return [self._event(external_id, state, record)]

    def _event(self, external_id: str, state: str, record: dict) -> LaneEvent:
        title = _clean(record.get("title") or record.get("prompt"), 120) or external_id
        result = record.get("result") if isinstance(record.get("result"), dict) else {}
        status = str(result.get("status") or "")
        reason = _clean(result.get("reason"), 80)
        detail = _clean(result.get("detail"))
        verdicts = result.get("roleVerdicts")
        if not isinstance(verdicts, dict):
            attempts = record.get("attempts")
            last = attempts[-1] if isinstance(attempts, list) and attempts else {}
            verdicts = last.get("roleVerdicts") if isinstance(last, dict) else None
        verdicts = verdicts if isinstance(verdicts, dict) else {}
        failed_roles = [role for role in ("tester", "judge")
                        if verdicts.get(role) == "fail"]
        verified = all(verdicts.get(role) == "pass" for role in ("tester", "judge"))

        def event(kind: str, key_state: str, summary: str) -> LaneEvent:
            suffix = f":{reason}" if reason and kind in ("failure", "question") else ""
            return LaneEvent(key=f"{external_id}:{key_state}{suffix}",
                             kind=kind, summary=summary)

        # A failed judge/tester or failed verification is a failure
        # wherever the record ended up; it never reads as success.
        # Only a job already waiting for its next try is not over yet.
        retrying = state == "queued" and status == "retry"
        if not retrying and (
                failed_roles or result.get("verification") == "failed"):
            who = " and ".join(failed_roles) if failed_roles else "verification"
            summary = f"{self.name} failed {title}: the {who} did not pass it."
            if detail:
                summary = f"{summary} {detail}"
            return event("failure", "failed", summary)

        if state == "queued":
            if status == "held":
                summary = f"{self.name} is holding {title} and needs a look."
                if detail:
                    summary = f"{summary} {detail}"
                return event("question", "held", summary)
            if status == "retry":
                return event("progress", "retry",
                             f"{self.name} will retry {title}.")
            return event("progress", "queued", f"{self.name} has queued {title}.")
        if state == "claimed":
            if record.get("cancel"):
                return event("progress", "claimed:cancelling",
                             f"{self.name} is cancelling {title}.")
            return event("progress", "claimed", f"{self.name} is working on {title}.")
        if state == "needs_review" and status in ("", "needs_review"):
            summary = (f"{self.name} built {title}, but no tester or judge has "
                       "passed it. Will you review it before it is used?")
            if detail:
                summary = f"{summary} {detail}"
            return event("question", "needs_review", summary)
        if state == "done" and status in ("", "done"):
            if verified:
                return event(
                    "completion", "done:verified",
                    f"{self.name} finished {title}: tester and judge passed.")
            return event(
                "question", "done:unverified",
                f"{self.name} marks {title} done, but the record does not "
                "show tester and judge passing it. Will you check it?")
        if state == "failed" and status in ("", "failed"):
            summary = f"{self.name} failed at {title}."
            if detail:
                summary = f"{summary} {detail}"
            return event("failure", "failed", summary)
        if state == "cancelled" and status in ("", "cancelled"):
            return event("cancelled", "cancelled", f"{self.name} cancelled {title}.")
        if state == "rejected":
            summary = f"{self.name} rejected {title} without running it."
            if detail:
                summary = f"{summary} {detail}"
            return event("failure", "rejected", summary)
        # Terminal directory but the result inside disagrees or is
        # missing: unclear, so ask rather than guess.
        return event(
            "question", f"{state}:unclear",
            f"{self.name} has an unclear result for {title} "
            f"({state}, result {status or 'missing'}). Can you look at it?")

    # -- cancel ------------------------------------------------------------------

    def _cancel(self, external_id: str) -> bool:
        external_id = _supervisor_task_id(external_id) or str(external_id)
        try:
            found = self._record(external_id)
        except LaneError:
            return False
        if found is None:
            return False
        state, record = found
        if state not in ("queued", "claimed") or record.get("cancel"):
            return False  # already finished, or cancellation already asked for
        try:
            child = self._run_supervisor(
                "cancel", external_id, "cancelled from the switchboard")
        except (OSError, subprocess.TimeoutExpired):
            return False
        if child.returncode != 0:
            return False
        # True only if this call really cancelled it (queued) or put
        # the cancellation request on the running job (claimed).
        try:
            after = self._record(external_id)
        except LaneError:
            return False
        if after is None:
            return False
        after_state, after_record = after
        return after_state == "cancelled" or bool(after_record.get("cancel"))


# Aliases for callers that guess the class name from the lane.
PiLane = PiQueueLane
PiSwarmLane = PiQueueLane

__all__ = ["PiLane", "PiQueueLane", "PiSwarmLane", "QUEUE_STATES", "external_id_for"]
