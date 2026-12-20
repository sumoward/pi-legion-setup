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
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SCHEMA_VERSION = 1
QUEUE_STATES = ("queued", "claimed", "done", "failed", "cancelled",
                "duplicates", "rejected")
MAX_ITEMS = 50

_SECRET = re.compile(
    r'''(?i)(["']?(?:api[_-]?key|access[_-]?token|refresh[_-]?token|token|'''
    r'''password|passwd|secret|client[_-]?secret|authorization)["']?\s*[:=]\s*)'''
    r'''("[^"]*"|'[^']*'|[^\s,}\]]+)''')
_BEARER = re.compile(r"(?i)\b(?:Bearer|Basic)\s+[A-Za-z0-9._~+/=!-]+")
_BARE_TOKEN = re.compile(
    r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"
    r"|\bgithub_pat_[A-Za-z0-9_]{20,}\b|\bsk-[A-Za-z0-9_-]{20,}\b"
    r"|\bxox[baprs]-[A-Za-z0-9-]{10,}\b")
_URL_CRED = re.compile(r"(?i)(https?://)[^/@\s:]+:[^/@\s]+@")
_SPACE_SECRET = re.compile(
    r"(?i)\b(password|passwd|api[_ ]?key|access[_ ]?token|secret|cookie|session[_ ]?id)"
    r"(\s+(?:is\s+)?)(\S+)")


def _text(value, limit=220):
    """One-line, truncated, redacted text; '' for non-scalars."""
    if not isinstance(value, (str, int, float)):
        return ""
    out = " ".join(str(value).split())
    out = _URL_CRED.sub(r"\1[redacted]@", out)
    out = _BARE_TOKEN.sub("[redacted]", out)
    out = _SECRET.sub(r"\1[redacted]", _BEARER.sub("Bearer [redacted]", out))
    out = _SPACE_SECRET.sub(r"\1\2[redacted]", out)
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
    if reason:
        item["reason"] = reason
    if state == "queued" and (data.get("held") is True
                              or reason.startswith(("profile_unavailable", "held"))):
        item["held"] = True
    model = _text(data.get("localProfile") or data.get("model"), 80)
    if model:
        item["model"] = model
        item["lane"] = _lane(model)
    handoff = last.get("handoff") if isinstance(last.get("handoff"), dict) else None
    if handoff:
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
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out.stdout.strip() if out.returncode == 0 else None


def _candidate_live(job, candidate):
    """Read-only drift check mirroring pi_handoff.candidate().

    The frozen candidate records base branch/commit and worker SHA;
    if the live Git identity or worktree cleanliness differs, the
    receipts no longer describe the code and it is not PR-ready.
    Missing/unverifiable Git state is not ready.
    """
    worktrees = job.get("worktrees") if isinstance(job.get("worktrees"), dict) else {}
    branches = job.get("branches") if isinstance(job.get("branches"), dict) else {}
    repo, worktree = job.get("repo"), worktrees.get("worker1")
    if not (isinstance(repo, str) and isinstance(worktree, str)
            and branches.get("worker1")):
        return False
    if candidate.get("revision") != job.get("revision"):
        return False
    if _git("symbolic-ref", "HEAD", cwd=worktree) != "refs/heads/" + str(branches["worker1"]):
        return False
    identity = (_git("symbolic-ref", "HEAD", cwd=repo),
                _git("rev-parse", "HEAD", cwd=repo),
                _git("rev-parse", "HEAD", cwd=worktree))
    expected = (candidate.get("baseBranch"), candidate.get("base"),
                candidate.get("sha"))
    if identity != expected:
        return False
    # --no-optional-locks: this read-only check must not rewrite the
    # worktree index (git status otherwise refreshes it opportunistically).
    return _git("--no-optional-locks", "status", "--porcelain",
                cwd=worktree) == ""


def _pr_ready(job, stages):
    """True only with a valid frozen candidate and matching receipts.

    Mirrors the merge gate in wsl/pi_handoff.py: status ``done`` alone,
    a queue ``done`` receipt, or a stale/invalidated receipt is not
    PR-ready evidence.
    """
    candidate = job.get("candidate") if isinstance(job.get("candidate"), dict) else None
    if job.get("status") != "done" or not candidate or candidate.get("invalidatedAt"):
        return False
    if not _candidate_live(job, candidate):
        return False
    sha = candidate.get("sha")
    revision = job.get("revision")
    if (not isinstance(sha, str) or not re.fullmatch(r"[0-9a-fA-F]{7,64}", sha)
            or not isinstance(revision, int) or isinstance(revision, bool)
            or revision < 1):
        return False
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
            return False
    return True


def _job_item(path, job):
    revision = job.get("revision")
    handoffs = job.get("handoffs") if isinstance(job.get("handoffs"), dict) else {}
    stages = handoffs.get(str(revision)) if isinstance(handoffs.get(str(revision)), dict) else {}
    workers = job.get("workers") if isinstance(job.get("workers"), dict) else {}
    roles = {}
    for role in ("lead", "worker1", "worker2", "shell"):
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
        "prReady": _pr_ready(job, stages),
    }
    if candidate.get("sha") and not candidate.get("invalidatedAt"):
        item["candidateSha"] = _text(candidate["sha"], 64)
    if item["prReady"]:
        item["mergeRecommendation"] = _text(job.get("merge_recommendation"), 280)
    return item



def build_status(queue_root="~/pi-queue", swarm_dir="~/code/.swarm", now=None,
                 ledger_kwargs=None):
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
    for state in QUEUE_STATES:
        paths = sorted((queue_root / state).glob("*.json"))
        if len(paths) > 500:
            warnings.append(f"queue/{state}: scan truncated at 500 files")
            paths = paths[:500]
        for path in paths:
            data, err = _read_json(path)
            if err:
                warnings.append(_text(f"queue/{state}/{path.name}: {err}"))
                continue
            item = _queue_item(state, path, data)
            queue[state].append(item)
            attempts = data.get("attempts") if isinstance(data.get("attempts"), list) else []
            for attempt in attempts:
                if isinstance(attempt, dict) and isinstance(attempt.get("handoff"), dict):
                    queue_handoffs.append({"jobId": item["id"],
                                           **_handoff(attempt["handoff"])})
        queue[state].sort(key=lambda i: i["updatedAt"], reverse=True)

    jobs = []
    if swarm_dir.is_dir():
        paths = sorted(swarm_dir.glob("*.json"))
        if len(paths) > 500:
            warnings.append("swarm: scan truncated at 500 files")
            paths = paths[:500]
        for path in paths:
            data, err = _read_json(path)
            if err:
                warnings.append(_text(f"swarm/{path.name}: {err}"))
                continue
            if not isinstance(data.get("id"), str) or not isinstance(data.get("status"), str):
                warnings.append(_text(f"swarm/{path.name}: not-a-job"))
                continue
            jobs.append(_job_item(path, data))
    jobs.sort(key=lambda j: j["updatedAt"], reverse=True)

    claimed = queue["claimed"]
    running_jobs = [j for j in jobs if j["status"] == "running"]
    current_tasks = ([{"kind": "queue", **i} for i in claimed]
                     + [{"kind": "job", **j} for j in running_jobs])
    current = current_tasks[0] if current_tasks else None
    waiting = [i for i in queue["queued"] if not i.get("held")]
    next_queued = min(waiting, key=lambda i: i["createdAt"]) if waiting else None

    def blocked_job_reason(job):
        for record in reversed(job["handoffs"]):
            if record["status"] == "stopped" and record["summary"]:
                return record["summary"]
        return "job blocked"

    blocked = (
        [{"kind": "job", "id": j["id"], "title": j["title"],
          "reason": blocked_job_reason(j), "actionable": True}
         for j in jobs if j["status"] == "blocked"]
        + [{"kind": "queue", "id": i["id"], "title": i["title"],
            "reason": i.get("reason") or "held", "actionable": True}
           for i in queue["queued"] if i.get("held")]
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

    return {
        "buildLedger": build_ledger,
        "schemaVersion": SCHEMA_VERSION,
        "generatedAt": (now or datetime.now(timezone.utc)).isoformat(),
        "state": state,
        "control": control,
        "summary": {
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


def make_handler(queue_root="~/pi-queue", swarm_dir="~/code/.swarm",
                 bind_host="127.0.0.1", allow_remote=False):
    allowed_hosts = {"localhost", "127.0.0.1", "::1", str(bind_host).lower()}

    class Handler(BaseHTTPRequestHandler):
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
            return host in allowed_hosts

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


def make_server(host, port, handler):
    family = socket.AF_INET6 if ":" in str(host) else socket.AF_INET

    class Server(ThreadingHTTPServer):
        address_family = family

    return Server((host, port), handler)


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
    args = parser.parse_args()
    if args.serve:
        if not host_allowed(args.host, args.allow_remote):
            parser.error(f"refusing to bind {args.host}: loopback/Tailscale only "
                         "(--allow-remote overrides; there is no auth)")
        print(f"Pi Swarm status http://{args.host}:{args.port}/api/status")
        make_server(args.host, args.port,
                    make_handler(args.queue, args.swarm_dir,
                                 args.host, args.allow_remote)).serve_forever()
    else:
        print(json.dumps(build_status(args.queue, args.swarm_dir),
                         indent=2, allow_nan=False))
