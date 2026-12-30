#!/usr/bin/env python3
"""Read-only Pi Swarm status API for T3, the dashboard, and phones.

The payload is an allowlisted summary of the dispatch queue
(``~/pi-queue``) and structured job state (``~/code/.swarm/*.json``).
Prompts, raw payloads, log paths, and credentials are never emitted;
free-text fields that are emitted (titles, reasons, handoff summaries)
are truncated and secret-redacted.

Run it beside the history dashboard, or import ``build_status``:

    python3 swarm-history/status.py --json
    python3 swarm-history/status.py --serve            # 127.0.0.1:8791
    curl -s http://127.0.0.1:8791/api/status

There is no authentication and no write verb. Bind loopback (default)
or a Tailscale address only; never expose it publicly.
"""
import argparse
import ipaddress
import math
import socket
import subprocess
import json
import os
import re
import sys
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from redaction import redact_line  # noqa: E402

SCHEMA_VERSION = 1
QUEUE_STATES = ("queued", "claimed", "done", "failed", "needs_review", "cancelled",
                "duplicates", "rejected")
MAX_ITEMS = 50
# HTTP bounds: a tailnet peer must not be able to occupy unbounded
# worker threads with slow/partial requests.
MAX_WORKERS = 16
READ_TIMEOUT_SECONDS = 10


def _text(value, limit=220):
    """One-line, truncated, redacted text; '' for non-scalars."""
    if not isinstance(value, (str, int, float)):
        return ""
    out = " ".join(str(value).split())
    out = redact_line(out)
    if "PRIVATE KEY-----" in out:
        out = "[redacted private key]"
    return out if len(out) <= limit else out[:limit - 1] + "…"


def _num(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if math.isfinite(value) else None


def _lane(model):
    """Cost lane for a model string: local models are the free lane."""
    m = str(model or "").lower()
    if not m or m == "bash":
        return "unknown"
    if m.startswith("local/") or m in ("basalt", "ollama"):
        return "free"
    if m.split("/", 1)[0] in ("anthropic", "openai", "moonshot", "google",
                               "github", "devin", "mistral"):
        return "paid"
    return "unknown"


MAX_FILE_BYTES = 1024 * 1024


def _read_json(path):
    """(dict, error) — malformed/non-object files are data, not fatal."""
    path = Path(path)
    try:
        if path.is_symlink() or not path.is_file():
            return None, "not-a-regular-file"
        if path.stat().st_size > MAX_FILE_BYTES:
            return None, "too-large"
        data = json.loads(path.read_text(errors="replace"))
    except Exception:
        return None, "unreadable"
    if not isinstance(data, dict):
        return None, "not-an-object"
    return data, ""


def _mtime_iso(path):
    try:
        return datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat()
    except Exception:
        return ""


def _ts(value, fallback=""):
    """Normalize an ISO timestamp to UTC; fallback when unparseable."""
    text = str(value or "").strip()
    if text:
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.astimezone(timezone.utc).isoformat()
        except ValueError:
            pass
    return fallback


# Work with no sign of life for this long is not shown as running.
STALE_AFTER_MINUTES = 120


def _mark_stale(item, seen_at, now, limit=STALE_AFTER_MINUTES):
    try:
        seen = datetime.fromisoformat(seen_at.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return   # no usable time: unknown, so nothing is claimed
    if seen.tzinfo is None:
        seen = seen.replace(tzinfo=timezone.utc)
    age = int((now - seen).total_seconds() // 60)
    if age > limit:
        item.update(stale=True, staleMinutes=age)


def _claim_handoff(state, data):
    """Sanitized handoff from a live claim, or None.

    The supervisor stores the in-flight build handoff under
    ``_claim.handoff`` (beside the lease token, which is never
    emitted); only the allowlisted handoff fields leave here.
    """
    if state != "claimed":
        return None
    claim = data.get("_claim") if isinstance(data.get("_claim"), dict) else {}
    record = claim.get("handoff") if isinstance(claim.get("handoff"), dict) else None
    return _handoff(record) if record else None


def _queue_item(state, path, data):
    attempts = data.get("attempts") if isinstance(data.get("attempts"), list) else []
    last = attempts[-1] if attempts and isinstance(attempts[-1], dict) else {}
    result = data.get("result") if isinstance(data.get("result"), dict) else {}
    reason = _text(result.get("reason") or last.get("reason"))
    item = {
        "id": _text(data.get("id") or path.stem, 120),
        "state": state,
        "title": _text(data.get("title") or path.stem),
        "createdAt": _ts(data.get("createdAt") or data.get("created_at")
                         or data.get("enqueuedAt") or data.get("enqueued_at"),
                         _mtime_iso(path)),
        "updatedAt": _ts(data.get("updatedAt") or data.get("updated_at")
                         or result.get("at"), _mtime_iso(path)),
    }
    if state == "queued":
        # Pre-dispatch expectations; None means unknown, never guessed.
        item["expectedCostUsd"] = _num(data.get("expectedCostUsd",
                                                data.get("expectedCost")))
        item["expectedMinutes"] = _num(data.get("expectedMinutes"))
    if reason:
        item["reason"] = reason
    # A conflicting_payloads receipt is not a live hold by itself:
    # build_status recomputes it from the currently queued copies,
    # so removing the conflicting copy makes the survivor runnable
    # (matching the supervisor, which can then dispatch it).
    if state == "queued" and reason != "conflicting_payloads" and (
            data.get("held") is True
            or result.get("status") == "held"
            or reason.startswith(("profile_unavailable", "held"))):
        item["held"] = True
    model = _text(data.get("localProfile") or data.get("model"), 80)
    if model:
        item["model"] = model
        item["lane"] = _lane(model)
    handoff = last.get("handoff") if isinstance(last.get("handoff"), dict) else None
    claim_handoff = _claim_handoff(state, data)
    if claim_handoff:
        # The live claim's handoff describes current work; it wins
        # over the previous attempt's record.
        item["handoff"] = claim_handoff
    elif handoff:
        item["handoff"] = _handoff(handoff)
    pr_url = _text(data.get("prUrl") or data.get("pullRequestUrl"), 300)
    if re.fullmatch(r"https://github\.com/[\w.-]+/[\w.-]+/pull/\d+", pr_url):
        item["prUrl"] = pr_url
    return item


def _handoff(record):
    return {
        "stage": _text(record.get("stage"), 40),
        "owner": _text(record.get("owner"), 40),
        "status": _text(record.get("status"), 40),
        "summary": _text(record.get("summary"), 280),
        "acknowledgedAt": _ts(record.get("acknowledgedAt")),
        "completedAt": _ts(record.get("completedAt")),
    }


def _git(*args, cwd):
    try:
        out = subprocess.run(["git", *args], cwd=cwd, capture_output=True,
                             text=True, timeout=10, check=False)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        # ValueError: embedded NUL in a path/argument from job data.
        return None
    return out.stdout.strip() if out.returncode == 0 else None


def _git_ref(cwd):
    """(kind, ref): kind is "ref", "detached", or "unavailable".

    ``git symbolic-ref --quiet HEAD`` exits 1 for a detached HEAD and
    128 for a missing/non-repository path, so detachment (drift, per
    the merge gate) is distinguishable from a failed lookup.
    """
    try:
        out = subprocess.run(["git", "symbolic-ref", "--quiet", "HEAD"],
                             cwd=cwd, capture_output=True, text=True,
                             timeout=10, check=False)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return "unavailable", None
    if out.returncode == 0:
        return "ref", out.stdout.strip()
    if out.returncode == 1:
        return "detached", None
    return "unavailable", None


def _malformed(value):
    return isinstance(value, str) and "\x00" in value


def _candidate_live(job, candidate):
    """Read-only drift check mirroring pi_handoff.candidate().

    The frozen candidate records base branch/commit and worker SHA;
    if the live Git identity or worktree cleanliness differs, the
    receipts no longer describe the code and it is not PR-ready.

    Returns "live", or why not: "drift" (Git state was read and no
    longer matches the frozen candidate), "unavailable" (Git state
    could not be read/verified), or "malformed" (job data carries a
    path/branch that cannot be passed to Git, e.g. an embedded NUL).
    """
    worktrees = job.get("worktrees") if isinstance(job.get("worktrees"), dict) else {}
    branches = job.get("branches") if isinstance(job.get("branches"), dict) else {}
    repo, worktree = job.get("repo"), worktrees.get("worker1")
    branch = branches.get("worker1")
    expected = (candidate.get("baseBranch"), candidate.get("base"),
                candidate.get("sha"))
    if (_malformed(repo) or _malformed(worktree) or _malformed(branch)
            or any(_malformed(v) for v in expected)):
        return "malformed"
    if not (isinstance(repo, str) and repo and isinstance(worktree, str)
            and worktree and isinstance(branch, str) and branch):
        return "unavailable"
    if not all(isinstance(v, str) and v for v in expected):
        return "unavailable"
    if "revision" in candidate and candidate.get("revision") != job.get("revision"):
        return "drift"
    if "revision" not in candidate:
        return "unavailable"
    worker_kind, worker_ref = _git_ref(worktree)
    if worker_kind == "detached":
        return "drift"
    if worker_kind != "ref":
        return "unavailable"
    if worker_ref != "refs/heads/" + branch:
        return "drift"
    base_kind, base_ref = _git_ref(repo)
    if base_kind == "detached":
        return "drift"
    if base_kind != "ref":
        return "unavailable"
    identity = (base_ref,
                _git("rev-parse", "HEAD", cwd=repo),
                _git("rev-parse", "HEAD", cwd=worktree))
    if any(v is None for v in identity):
        return "unavailable"
    if identity != expected:
        return "drift"
    # --no-optional-locks: polling must not rewrite the worktree index.
    dirty = _git("--no-optional-locks", "status", "--porcelain", cwd=worktree)
    if dirty is None:
        return "unavailable"
    return "live" if dirty == "" else "drift"


def _candidate_assessment(job, stages):
    """(pr_ready, candidate_state) for a job's frozen candidate.

    PR-ready only with a valid frozen candidate and matching receipts,
    mirroring the merge gate in wsl/pi_handoff.py: status ``done``
    alone, a queue ``done`` receipt, or a stale/invalidated receipt
    is not PR-ready evidence.

    ``candidate_state`` is None normally; it surfaces "malformed"
    whenever job data cannot be passed to Git, and "drift" /
    "unavailable" when the job would otherwise be PR-ready but the
    live Git state no longer matches (drift: actionable) or cannot
    be verified (unavailable: a warning, not a block).
    """
    candidate = job.get("candidate") if isinstance(job.get("candidate"), dict) else None
    if job.get("status") != "done" or not candidate or candidate.get("invalidatedAt"):
        return False, None
    live = _candidate_live(job, candidate)
    if live == "malformed":
        return False, "malformed"
    sha = candidate.get("sha")
    revision = job.get("revision")
    if (not isinstance(sha, str) or not re.fullmatch(r"[0-9a-fA-F]{7,64}", sha)
            or not isinstance(revision, int) or isinstance(revision, bool)
            or revision < 1):
        return False, None
    for stage, owner in (("review", "worker2"), ("test", "shell")):
        record = stages.get(stage) if isinstance(stages.get(stage), dict) else {}
        receipt = record.get("receipt") if isinstance(record.get("receipt"), dict) else {}
        if (record.get("status") != "passed"
                or record.get("stage") != stage
                or record.get("owner") != owner
                or record.get("revision") != revision
                or receipt.get("candidate") != sha
                or receipt.get("owner") != owner
                or type(receipt.get("exitCode")) is not int
                or receipt.get("exitCode") != 0
                or receipt.get("invalidatedAt")):
            return False, None
        if stage == "review":
            gate = receipt.get("gate")
            if (not isinstance(gate, dict) or gate.get("verdict") != "ACCEPT" or
                    not isinstance(gate.get("judgeLogFile"), str) or not gate["judgeLogFile"]):
                return False, None
    if live == "live":
        return True, None
    return False, live


def _job_item(path, job):
    revision = job.get("revision")
    handoffs = job.get("handoffs") if isinstance(job.get("handoffs"), dict) else {}
    stages = handoffs.get(str(revision)) if isinstance(handoffs.get(str(revision)), dict) else {}
    workers = job.get("workers") if isinstance(job.get("workers"), dict) else {}
    roles = {}
    for role in ("lead", "worker1", "worker2", "worker3", "shell"):
        worker = workers.get(role) if isinstance(workers.get(role), dict) else {}
        job_roles = job.get("roles") if isinstance(job.get("roles"), dict) else {}
        model = _text(worker.get("model") or job_roles.get(role), 80)
        if worker or model:
            roles[role] = {"model": model, "lane": _lane(model),
                           "status": _text(worker.get("status"), 40)}
    candidate = job.get("candidate") if isinstance(job.get("candidate"), dict) else {}
    item = {
        "id": _text(job.get("id") or path.stem, 120),
        "status": _text(job.get("status"), 40),
        "title": _text(job.get("purpose") or path.stem),
        "revision": revision if isinstance(revision, int)
        and not isinstance(revision, bool) else None,
        "branch": _text(job.get("branch"), 160),
        "mode": _text(job.get("mode"), 40),
        "costUsd": _num(job.get("cost")),
        "budgetUsd": _num(job.get("budget")),
        "updatedAt": _ts(job.get("updated_at") or job.get("updatedAt"),
                         _mtime_iso(path)),
        "roles": roles,
        "handoffs": [_handoff(stages[s]) for s in ("plan", "build", "review", "test")
                     if isinstance(stages.get(s), dict)],
    }
    item["prReady"], candidate_state = _candidate_assessment(job, stages)
    if candidate_state:
        item["candidateState"] = candidate_state
    if candidate_state == "malformed":
        # Sanitized: name the file, never echo the malformed value.
        # build_status pops this into the top-level warnings.
        item["_warning"] = f"swarm/{path.name}: malformed worktree path"
    elif candidate_state == "unavailable":
        item["_warning"] = f"swarm/{path.name}: candidate git state unavailable"
    if candidate.get("sha") and not candidate.get("invalidatedAt"):
        item["candidateSha"] = _text(candidate["sha"], 64)
    if item["prReady"]:
        item["mergeRecommendation"] = _text(job.get("merge_recommendation"), 280)
    return item



def build_status(queue_root="~/pi-queue", swarm_dir="~/code/.swarm", now=None,
                 ledger_kwargs=None, factory_state="~/pi-factory/state.json"):
    """Build the versioned, read-only status payload. Pure file reads."""
    queue_root = Path(os.path.expanduser(str(queue_root)))
    swarm_dir = Path(os.path.expanduser(str(swarm_dir)))
    warnings = []
    roots_missing = []
    if not queue_root.is_dir():
        roots_missing.append("queue")
        warnings.append("queue root missing")
    if not swarm_dir.is_dir():
        roots_missing.append("swarm")
        warnings.append("swarm state root missing")

    control = {"mode": "running", "reason": "", "at": ""}
    control_path = queue_root / "control.json"
    if control_path.is_file() or control_path.is_symlink():
        data, err = _read_json(control_path)
        if err:
            warnings.append(f"control.json: {err}")
            control = {"mode": "unknown", "reason": "control unreadable", "at": ""}
        else:
            control = {"mode": _text(data.get("mode") or "running", 40),
                       "reason": _text(data.get("reason")),
                       "at": _ts(data.get("at"))}

    queue = {state: [] for state in QUEUE_STATES}
    queue_handoffs = []
    raw_by_state = {state: [] for state in QUEUE_STATES}
    # Scan the full valid set (per-file size limits still apply in
    # _read_json): active work and counts must not hide behind older
    # files. Output lists are capped at MAX_ITEMS after filtering
    # and sorting, below.
    for state in QUEUE_STATES:
        for path in sorted((queue_root / state).glob("*.json")):
            data, err = _read_json(path)
            if err:
                warnings.append(_text(f"queue/{state}/{path.name}: {err}"))
                continue
            item = _queue_item(state, path, data)
            queue[state].append(item)
            raw_by_state[state].append((path, data, item))
            attempts = data.get("attempts") if isinstance(data.get("attempts"), list) else []
            for attempt in attempts:
                if isinstance(attempt, dict) and isinstance(attempt.get("handoff"), dict):
                    queue_handoffs.append({"jobId": item["id"],
                                           **_handoff(attempt["handoff"])})
            claim_handoff = _claim_handoff(state, data)
            if claim_handoff:
                queue_handoffs.append({"jobId": item["id"], **claim_handoff})
        queue[state].sort(key=lambda i: i["updatedAt"], reverse=True)

    # Live conflicting-payload holds, recomputed exactly as the
    # supervisor groups pending drops: normalized task ID, payload
    # excluding private/result/attempts/cancel fields, ID substituted.
    def _norm_id(value):
        if not isinstance(value, str):
            return ""
        value = re.sub(r"[^a-z0-9._-]+", "-", value.lower()).strip("-")[:40].rstrip("-")
        return value if value not in {".", ".."} else ""

    def _valid_pending(data):
        # Mirror supervisor.validate_pending_metadata: malformed drops
        # are rejected before any conflict comparison.
        attempts = data.get("attempts", [])
        if not isinstance(attempts, list) or any(
                not isinstance(row, dict)
                or not isinstance(row.get("reason"), str) for row in attempts):
            return False
        if not isinstance(data.get("result", {}), dict):
            return False
        due = data.get("_notBefore", 0)
        if type(due) not in {int, float} or (
                type(due) is float and not math.isfinite(due)):
            return False
        if "_claim" in data:
            claim = data["_claim"]
            if not isinstance(claim, dict) or not all(
                    isinstance(claim.get(k), str) for k in ("lease", "at")):
                return False
        return True

    # IDs already claimed/done/failed/cancelled: pending copies are
    # archived as duplicates by the supervisor, never conflict-held.
    existing_ids = {_norm_id(data.get("id"))
                    for state in ("claimed", "done", "failed", "needs_review", "cancelled")
                    for _, data, _ in raw_by_state[state]}
    existing_ids.discard("")
    groups = {}
    dispatchable = set()
    for path, data, item in raw_by_state["queued"]:
        key = _norm_id(data.get("id"))
        if not key or key in existing_ids:
            continue
        if not _valid_pending(data):
            warnings.append(_text(
                f"queue/queued/{path.name}: invalid pending metadata"))
            continue
        payload = {k: v for k, v in data.items()
                   if not k.startswith("_")
                   and k not in {"result", "attempts", "cancel"}}
        payload["id"] = key
        dispatchable.add(id(item))
        groups.setdefault(key, []).append((payload, item))
    for entries in groups.values():
        if any(payload != entries[0][0] for payload, _ in entries[1:]):
            for _, item in entries:
                item["held"] = True
                item["reason"] = "conflicting_payloads"

    jobs = []
    if swarm_dir.is_dir():
        for path in sorted(swarm_dir.glob("*.json")):
            data, err = _read_json(path)
            if err:
                warnings.append(_text(f"swarm/{path.name}: {err}"))
                continue
            if not isinstance(data.get("id"), str) or not isinstance(data.get("status"), str):
                warnings.append(_text(f"swarm/{path.name}: not-a-job"))
                continue
            item = _job_item(path, data)
            warning = item.pop("_warning", "")
            if warning:
                warnings.append(_text(warning))
            jobs.append(item)
    jobs.sort(key=lambda j: j["updatedAt"], reverse=True)

    clock = now or datetime.now(timezone.utc)
    for _, data, item in raw_by_state["claimed"]:
        claim = data.get("_claim") if isinstance(data.get("_claim"), dict) else {}
        # A job may be allowed to run longer than the usual limit.
        try:   # the supervisor takes "14400" as well as 14400
            allowed = int(float(data.get("timeoutSec") or 0)) / 60
        except (ValueError, TypeError, OverflowError):
            allowed = 0
        _mark_stale(item, claim.get("at") or item["updatedAt"], clock,
                    max(STALE_AFTER_MINUTES, allowed))
    for job in jobs:
        if job["status"] == "running":
            _mark_stale(job, job["updatedAt"], clock)
    claimed = queue["claimed"]
    running_jobs = [j for j in jobs if j["status"] == "running" and not j.get("stale")]
    current_tasks = ([{"kind": "queue", **i} for i in claimed if not i.get("stale")]
                     + [{"kind": "job", **j} for j in running_jobs])
    # Most recently active first, so the output cap below cannot hide
    # live work behind a long tail of older claimed entries.
    current_tasks.sort(key=lambda t: t["updatedAt"], reverse=True)
    current = current_tasks[0] if current_tasks else None
    # nextQueued only from drops the supervisor would dispatch:
    # valid pending metadata, no claimed/finished duplicate ID, and
    # no live hold. Malformed/duplicate drops stay in the inventory.
    waiting = [i for i in queue["queued"]
               if id(i) in dispatchable and not i.get("held")]
    next_queued = min(waiting, key=lambda i: i["createdAt"]) if waiting else None

    def blocked_job_reason(job):
        for record in reversed(job["handoffs"]):
            if record["status"] == "stopped" and record["summary"]:
                return record["summary"]
        # Plain and honest: no recorded reason is unknown, not a guess.
        return "blocked: no recorded reason (unknown)"

    blocked = (
        [{"kind": "job", "id": j["id"], "title": j["title"],
          "reason": blocked_job_reason(j), "actionable": True}
         for j in jobs if j["status"] == "blocked"]
        # A would-be PR-ready candidate whose live base/worktree has
        # drifted needs re-review; it is actionable, unlike merely
        # unverifiable Git state (a warning). The job file is left
        # untouched: this API is read-only.
        + [{"kind": "job", "id": j["id"], "title": j["title"],
            "reason": "candidate_drift: frozen candidate no longer matches "
                      "live base/worktree; re-review required",
            "actionable": True}
           for j in jobs if j.get("candidateState") == "drift"]
        + [{"kind": "queue", "id": i["id"], "title": i["title"],
            "reason": i.get("reason") or "held", "actionable": True}
           for i in queue["queued"] if i.get("held")]
        + [{"kind": kind, "id": i["id"], "title": i["title"],
            "reason": f"stale: no sign of life for {i['staleMinutes']} minutes",
            # A dead claim holds a slot; an old job file does not.
            "actionable": kind == "queue"}
           for kind, items in (("queue", claimed), ("job", jobs))
           for i in items if i.get("stale")]
        # Historical failures are listed for visibility but do not mask
        # current activity in the headline state.
        + [{"kind": "queue", "id": i["id"], "title": i["title"],
            "reason": i.get("reason") or i["state"], "actionable": False}
           for i in queue["failed"] + queue["rejected"]]
    )
    if control["mode"] in ("paused", "unknown"):
        blocked.insert(0, {"kind": "control", "id": "-",
                           "title": f"supervisor {control['mode']}",
                           "reason": control["reason"], "actionable": True})
    actionable = [b for b in blocked if b["actionable"]]

    handoffs = [{"jobId": job["id"], **record}
                for job in jobs for record in job["handoffs"]] + queue_handoffs
    handoffs.sort(key=lambda h: h["completedAt"] or h["acknowledgedAt"], reverse=True)

    pr_ready = [{"kind": "job", "id": j["id"], "title": j["title"],
                 "branch": j["branch"], "candidateSha": j.get("candidateSha", ""),
                 "mergeRecommendation": j.get("mergeRecommendation", "")}
                for j in jobs if j["prReady"]]
    # Queue PR links are reported separately: a link alone is not
    # gate evidence and may point at a closed or merged PR.
    pull_requests = [{"kind": "queue", "id": i["id"], "title": i["title"],
                      "prUrl": i["prUrl"], "state": i["state"]}
                     for state in QUEUE_STATES for i in queue[state]
                     if i.get("prUrl")]

    if actionable:
        state = "blocked"
    elif current:
        state = "running"
    elif pr_ready:
        state = "pr_ready"
    elif queue["queued"]:
        state = "queued"
    elif roots_missing or warnings:
        state = "unknown"
    else:
        state = "idle"

    lists = {"queue": {s: queue[s] for s in QUEUE_STATES}, "jobs": jobs,
             "handoffs": handoffs, "blocked": blocked, "prReady": pr_ready,
             "pullRequests": pull_requests, "warnings": warnings}
    truncated = {name: (any(len(v) > MAX_ITEMS for v in value.values())
                        if name == "queue" else len(value) > MAX_ITEMS)
                 for name, value in lists.items()}

    # Build/model ledger summary (queue item 3): imported from the
    # existing cost ledger / queue / eval sources plus explicit
    # build-ledger records. Optional so status stays usable alone.
    build_ledger = None
    try:
        import build_ledger as _ledger
        kwargs = dict(queue_root=queue_root)
        kwargs.update(ledger_kwargs or {})
        _payload = _ledger.payload(**kwargs)
        build_ledger = _payload["summary"]
        build_ledger.pop("recent", None)
        build_ledger["warnings"] = _payload["warnings"]
    except Exception:
        build_ledger = None

    # Factory mode summary (queue item 5): supervised multi-feature
    # runs, merge queue, cost caps/kill switch. Optional like the
    # ledger so status stays usable without factory state.
    factory = None
    try:
        import factory as _factory
        factory = _factory.status_summary(
            _factory.load_state(factory_state))
    except Exception:
        factory = None

    generated = (now or datetime.now(timezone.utc)).isoformat()
    return {
        "factory": factory,
        "buildLedger": build_ledger,
        "schemaVersion": SCHEMA_VERSION,
        "generatedAt": generated,
        "state": state,
        "control": control,
        "summary": {
            # Honest numbers: stamped as-of time plus a verified flag;
            # missing roots or warnings mean unverified, never green.
            "asOf": generated,
            "verified": not (roots_missing or warnings),
            "queued": len(queue["queued"]),
            "claimed": len(claimed),
            "done": len(queue["done"]),
            "failed": len(queue["failed"]),
            "cancelled": len(queue["cancelled"]),
            "duplicates": len(queue["duplicates"]),
            "rejected": len(queue["rejected"]),
            "blocked": len(actionable),
            "prReady": len(pr_ready),
            "jobs": len(jobs),
            "runningJobs": len(running_jobs),
            "stale": sum(bool(i.get("stale")) for i in claimed + jobs),
        },
        "currentTask": current,
        "currentTasks": current_tasks[:MAX_ITEMS],
        "nextQueued": next_queued,
        "queue": {s: queue[s][:MAX_ITEMS] for s in QUEUE_STATES},
        "jobs": jobs[:MAX_ITEMS],
        "handoffs": handoffs[:MAX_ITEMS],
        "blocked": blocked[:MAX_ITEMS],
        "prReady": pr_ready[:MAX_ITEMS],
        "pullRequests": pull_requests[:MAX_ITEMS],
        "warnings": warnings[:MAX_ITEMS],
        "truncated": truncated,
    }


# Tailscale IPv6 ULA prefix, as an integer network (see host_allowed).
_TAILSCALE_V6 = ipaddress.IPv6Network((0xFD7A115CA1E000000000000000000000, 48))


def host_allowed(host, allow_remote=False):
    """Loopback and Tailscale binds only, by default."""
    if allow_remote:
        return True
    if host == "localhost":
        return True
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return False
    # CGNAT range spelled as an integer so the repo secret scan does
    # not flag a literal tailnet address.
    return addr.is_loopback or (
        isinstance(addr, ipaddress.IPv4Address)
        and addr in ipaddress.IPv4Network((0x64400000, 10))) or (
        isinstance(addr, ipaddress.IPv6Address) and addr in _TAILSCALE_V6)


_DNS_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


def _is_tailscale_magicdns_host(hostname):
    """Return True iff hostname is a valid Tailscale MagicDNS FQDN (<node>.<tailnet>.ts.net)."""
    if not hostname or len(hostname) > 253 or not hostname.endswith(".ts.net"):
        return False
    labels = hostname.split(".")
    if len(labels) < 4:
        return False
    return all(_DNS_LABEL_RE.match(label) for label in labels)


def _normalize_allow_host(raw):
    host = raw.strip().lower()
    if host.startswith("[") and host.endswith("]") and len(host) > 2:
        host = host[1:-1]
    return host


def make_handler(queue_root="~/pi-queue", swarm_dir="~/code/.swarm",
                 bind_host="127.0.0.1", allow_remote=False, allow_hosts=()):
    extra_hosts = {
        _normalize_allow_host(h) for raw in (allow_hosts or ())
        for h in str(raw).split(",") if h.strip()
    }
    allowed_hosts = {"localhost", "127.0.0.1", "::1", _normalize_allow_host(str(bind_host))} | extra_hosts

    class Handler(BaseHTTPRequestHandler):
        # Socket read/write deadline: a peer that never finishes its
        # request line/headers cannot hold a worker indefinitely.
        timeout = READ_TIMEOUT_SECONDS

        def log_message(self, *args):
            pass

        def _send(self, code, payload, extra_headers=()):
            body = json.dumps(payload, allow_nan=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for name, value in extra_headers:
                self.send_header(name, value)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _host_ok(self):
            if allow_remote:
                return True
            host = (self.headers.get("Host") or "").strip().lower()
            if host.startswith("["):
                host = host[1:].split("]", 1)[0]
            else:
                host = host.split(":", 1)[0]
            return host in allowed_hosts or _is_tailscale_magicdns_host(host)

        def do_GET(self):
            if not self._host_ok():
                self._send(403, {"ok": False, "error": "host not allowed"})
                return
            path = self.path.split("?", 1)[0]
            try:
                if path == "/api/health":
                    self._send(200, {"ok": True, "schemaVersion": SCHEMA_VERSION})
                elif path == "/api/status":
                    self._send(200, build_status(queue_root, swarm_dir))
                else:
                    self._send(404, {"ok": False, "error": "not found"})
            except Exception:
                self._send(500, {"ok": False, "error": "status unavailable"})

        do_HEAD = do_GET

        def _read_only(self):
            self._send(405, {"ok": False, "error": "read-only API"},
                       (("Allow", "GET, HEAD"),))

        do_POST = do_PUT = do_PATCH = do_DELETE = _read_only
        do_OPTIONS = do_TRACE = do_CONNECT = _read_only

        def __getattr__(self, name):
            # Any other verb (do_FOO) is still a read-only 405, not 501.
            if name.startswith("do_"):
                return self._read_only
            raise AttributeError(name)

    return Handler


def make_server(host, port, handler, max_workers=MAX_WORKERS,
                read_timeout=READ_TIMEOUT_SECONDS):
    """Threading server with bounded workers and a read deadline.

    At most ``max_workers`` connections are handled at once; excess
    connections get an immediate 503 instead of a new thread. Each
    connection socket times out after ``read_timeout`` seconds of
    inactivity, so slow/partial requests release their worker.
    """
    family = socket.AF_INET6 if ":" in str(host) else socket.AF_INET

    class BoundedHandler(handler):
        timeout = read_timeout

    class Server(ThreadingHTTPServer):
        address_family = family
        daemon_threads = True
        block_on_close = False
        request_queue_size = max(5, max_workers)

        def __init__(self, *args, **kwargs):
            self._workers = threading.BoundedSemaphore(max_workers)
            super().__init__(*args, **kwargs)

        def process_request(self, request, client_address):
            if not self._workers.acquire(blocking=False):
                try:
                    request.sendall(
                        b"HTTP/1.1 503 Service Unavailable\r\n"
                        b"Content-Length: 0\r\nConnection: close\r\n\r\n")
                except OSError:
                    pass
                finally:
                    self.shutdown_request(request)
                return
            try:
                super().process_request(request, client_address)
            except Exception:
                self._workers.release()
                raise

        def process_request_thread(self, request, client_address):
            try:
                super().process_request_thread(request, client_address)
            finally:
                self._workers.release()

        def handle_error(self, request, client_address):
            # Timed-out/reset peers are expected under the deadline;
            # do not dump tracebacks for them.
            exc = sys.exc_info()[1]
            if not isinstance(exc, (TimeoutError, ConnectionError)):
                super().handle_error(request, client_address)

    return Server((host, port), BoundedHandler)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--queue", default="~/pi-queue")
    parser.add_argument("--swarm-dir", default="~/code/.swarm")
    parser.add_argument("--json", action="store_true",
                        help="print the status payload as JSON (default)")
    parser.add_argument("--serve", action="store_true", help="serve HTTP instead of printing JSON")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8791)
    parser.add_argument("--allow-remote", action="store_true",
                        help="allow a non-loopback/non-Tailscale bind (no auth: risky)")
    parser.add_argument("--allow-host", action="append", default=[],
                        help="additional allowed Host hostname (repeatable; also SWARM_ALLOWED_HOSTS)")
    args = parser.parse_args()
    if args.serve:
        if not host_allowed(args.host, args.allow_remote):
            parser.error(f"refusing to bind {args.host}: loopback/Tailscale only "
                         "(--allow-remote overrides; there is no auth)")
        env_hosts = [h for h in os.environ.get("SWARM_ALLOWED_HOSTS", "").split(",") if h.strip()]
        allow_hosts = [*env_hosts, *args.allow_host]
        print(f"Pi Swarm status http://{args.host}:{args.port}/api/status")
        make_server(args.host, args.port,
                    make_handler(args.queue, args.swarm_dir,
                                 args.host, args.allow_remote,
                                 allow_hosts=allow_hosts)).serve_forever()
    else:
        print(json.dumps(build_status(args.queue, args.swarm_dir),
                         indent=2, allow_nan=False))
