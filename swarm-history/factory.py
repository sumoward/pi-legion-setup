#!/usr/bin/env python3
"""Supervised factory mode: several features in parallel, free first.

Pi Swarm's default stays single-feature free mode (one request split
across workers). Factory mode is opt-in for several independent
features at once:

- one worktree + branch per feature, file-ownership conflict checks;
- free local workers by default; an optional paid/subscription lead
  (architect/reviewer) only behind explicit cost caps;
- cost caps per run and per day, plus a kill switch;
- a merge queue gated on eval evidence (pass, no critical failures,
  false-completion at/under threshold) and supervised approval —
  factory mode never merges anything itself;
- every feature outcome recorded in the build ledger with the exact
  provider/model/classification and known-or-unknown cost;
- an allowlisted status summary for T3/dashboard/phone.

State lives in ``~/pi-factory/state.json`` (atomic writes). Planning
and state transitions are pure functions over that state so they are
testable without a live swarm; dispatch itself stays with the
existing queue/Herdr/T3 lanes.

    python3 swarm-history/factory.py plan --features features.json
    python3 swarm-history/factory.py status
    python3 swarm-history/factory.py start <feature-id>
    python3 swarm-history/factory.py complete <id> --cost-usd 0
    python3 swarm-history/factory.py eval <id> --passed 8 --total 8
    python3 swarm-history/factory.py merge-next
    python3 swarm-history/factory.py kill --reason "stop"
    python3 swarm-history/factory.py resume
"""
import argparse
import json
import math
import os
import re
import subprocess
import tempfile
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

SCHEMA_VERSION = 1
DEFAULT_STATE = "~/pi-factory/state.json"
# Worker-count default for the current Legion (Basalt, 4 slots):
# lead + 3 workers = 4 active model calls. Benchmarked 2026-12-20
# (docs/FACTORY-MODE.md): concurrency 4 had the best throughput and
# no failures; queue depth is unlimited, active calls are capped.
# Configurable per run; re-benchmark on other hardware.
DEFAULT_WORKER_COUNT = 3
SUPERVISED_MAX_PARALLEL = 4  # active model calls incl. lead
CLASSIFICATIONS = ("free", "local", "subscription", "paid", "unknown")
FEATURE_STATES = ("queued", "running", "eval", "merge_queue", "ready",
                  "blocked", "done", "failed")
_SLUG = re.compile(r"[^a-z0-9]+")
_SECRET = re.compile(
    r"(?i)(api[_-]?key|access[_-]?token|token|password|secret|authorization)"
    r"(\s*[:=]\s*)(\S+)")
_BEARER = re.compile(r"(?i)\b(?:Bearer|Basic)\s+[A-Za-z0-9._~+/=!-]+")
_BARE = re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"
                   r"|\bgithub_pat_[A-Za-z0-9_]{20,}\b|\bsk-[A-Za-z0-9_-]{20,}\b")


def _redact(value, limit=200):
    out = " ".join(str(value or "").split())
    out = _BARE.sub("[redacted]", _BEARER.sub("Bearer [redacted]", out))
    out = _SECRET.sub(r"\1\2[redacted]", out)
    return out[:limit]


def _now():
    return datetime.now(timezone.utc).isoformat()


def _num(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if math.isfinite(value) and value >= 0 else None


def slugify(title):
    slug = _SLUG.sub("-", str(title or "").lower()).strip("-")[:48].strip("-")
    if not slug:
        raise ValueError("feature title must contain letters or digits")
    return slug


def _lane(raw, default_provider, default_model, default_class):
    raw = raw if isinstance(raw, dict) else {}
    classification = str(raw.get("classification") or default_class).lower()
    if classification not in CLASSIFICATIONS:
        raise ValueError(f"unknown classification: {classification}")
    return {
        "provider": str(raw.get("provider") or default_provider)[:80],
        "model": str(raw.get("model") or default_model)[:120],
        "classification": classification,
        "estimatedCostUsd": _num(raw.get("estimatedCostUsd")),
    }


def _ownership(raw):
    paths = []
    for item in raw or []:
        path = str(item).strip().replace("\\", "/").strip("/")
        if not path or path.startswith("../") or "/../" in path or path == "..":
            raise ValueError(f"unsafe ownership path: {item!r}")
        paths.append(path)
    return sorted(set(paths))


def _overlaps(a, b):
    return a == b or a.startswith(b.rstrip("/") + "/") \
        or b.startswith(a.rstrip("/") + "/")


def ownership_conflicts(features):
    """Pairs of features whose declared file ownership overlaps."""
    conflicts = []
    for i, left in enumerate(features):
        for right in features[i + 1:]:
            hits = [f"{a} ~ {b}" for a in left["ownership"]
                    for b in right["ownership"] if _overlaps(a, b)]
            if hits:
                conflicts.append({"features": [left["id"], right["id"]],
                                  "paths": hits})
    return conflicts


def empty_state():
    return {"schemaVersion": SCHEMA_VERSION,
            "stateId": uuid.uuid4().hex[:12], "killSwitch": False,
            "killReason": "", "runs": [], "features": [],
            "dailySpend": {}, "updatedAt": _now()}


def load_state(path=DEFAULT_STATE):
    path = Path(os.path.expanduser(str(path)))
    if not path.is_file() or path.is_symlink():
        return empty_state()
    data = json.loads(path.read_text())
    if not isinstance(data, dict) or data.get("schemaVersion") != SCHEMA_VERSION:
        raise ValueError(f"unsupported factory state: {path}")
    state = empty_state()
    state.update(data)
    return state


def save_state(state, path=DEFAULT_STATE):
    path = Path(os.path.expanduser(str(path)))
    if path.is_symlink():
        raise ValueError("refusing to write through a symlinked state file")
    path.parent.mkdir(parents=True, exist_ok=True)
    state["updatedAt"] = _now()
    fd, tmp_name = tempfile.mkstemp(dir=path.parent,
                                    prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write(json.dumps(state, indent=2) + "\n")
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return state


class state_lock:
    """Serialize CLI read-transition-save transactions across processes."""

    def __init__(self, path=DEFAULT_STATE):
        self.path = Path(os.path.expanduser(str(path)))
        self.handle = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.handle = open(self.path.with_suffix(".lock"), "a+")
        try:
            import fcntl
            fcntl.flock(self.handle.fileno(), fcntl.LOCK_EX)
        except (ImportError, OSError):
            pass
        return self

    def __exit__(self, *exc):
        self.handle.close()
        return False


def plan_run(state, features, *, run_id=None, worker_count=DEFAULT_WORKER_COUNT,
             max_parallel=None,
             supervised=True, lead=None, worker=None,
             run_cost_cap_usd=None, daily_cost_cap_usd=None, today=None):
    """Validate and queue a factory run. Returns (state, run).

    Refuses: kill switch on, fewer than 2 features (that is
    single-feature mode), more parallel than supervised allows,
    ownership conflicts, a paid lead without caps, or estimates that
    breach the run/daily caps. Unknown estimates for paid lanes are
    refused rather than guessed.
    """
    if state.get("killSwitch"):
        raise ValueError("kill switch is on; resume before planning")
    if not isinstance(features, list) or len(features) < 2:
        raise ValueError("factory mode needs at least 2 features; "
                         "1 feature is single-feature free mode")
    if not isinstance(worker_count, int) or isinstance(worker_count, bool) \
            or worker_count < 1:
        raise ValueError("worker_count must be a positive integer")
    # Queue can hold many features; active model calls are capped.
    # Default: one feature per worker, lead takes the remaining slot.
    if max_parallel is None:
        max_parallel = worker_count
    if supervised and max_parallel + 1 > SUPERVISED_MAX_PARALLEL:
        raise ValueError(
            f"supervised factory caps active model calls at "
            f"{SUPERVISED_MAX_PARALLEL} (lead + workers); "
            f"max_parallel={max_parallel} plus lead exceeds it")
    if max_parallel < 1:
        raise ValueError("max_parallel must be at least 1")
    if max_parallel > worker_count:
        raise ValueError("max_parallel cannot exceed worker_count: "
                         "each running feature needs a worker")
    lead_lane = _lane(lead, "basalt", "qwen4", "local")
    worker_lane = _lane(worker, "basalt", "qwen4", "local")
    run_cap, daily_cap = _num(run_cost_cap_usd), _num(daily_cost_cap_usd)
    paid = [lane for lane in (lead_lane, worker_lane)
            if lane["classification"] == "paid"]
    if paid and (run_cap is None or daily_cap is None):
        raise ValueError("paid lanes require explicit run and daily cost caps")
    estimate = 0.0
    for lane in (lead_lane, worker_lane):
        if lane["classification"] in ("free", "local"):
            continue
        if lane["estimatedCostUsd"] is None:
            if lane["classification"] == "paid":
                raise ValueError("paid lane needs an estimated cost; "
                                 "unknown spend is not planned")
            continue  # subscription: cost unknown, recorded as such
        estimate += lane["estimatedCostUsd"] * len(features)
    if run_cap is not None and estimate > run_cap:
        raise ValueError(f"estimated ${estimate:.2f} breaches run cap "
                         f"${run_cap:.2f}")
    today = today or _now()[:10]
    spent_today = _num(state.get("dailySpend", {}).get(today)) or 0.0
    if daily_cap is not None and spent_today + estimate > daily_cap:
        raise ValueError(f"estimated ${estimate:.2f} + spent "
                         f"${spent_today:.2f} breaches daily cap "
                         f"${daily_cap:.2f}")
    if not state.get("stateId"):
        state["stateId"] = uuid.uuid4().hex[:12]
    run_id = slugify(run_id or f"factory-{today}")
    if any(r["id"] == run_id for r in state["runs"]):
        raise ValueError(f"duplicate run id: {run_id}")
    planned, seen = [], set()
    for raw in features:
        if not isinstance(raw, dict) or not raw.get("title"):
            raise ValueError("each feature needs a title")
        fid = slugify(raw.get("id") or raw["title"])
        if fid in seen or any(f["id"] == fid for f in state["features"]):
            raise ValueError(f"duplicate feature id: {fid}")
        seen.add(fid)
        planned.append({
            "id": fid, "runId": run_id, "stateId": state["stateId"],
            "title": str(raw["title"])[:200],
            "state": "queued", "branch": f"factory/{fid}",
            "worktree": f".worktrees/{fid}",
            "ownership": _ownership(raw.get("ownership")),
            # Group membership is stable: a grouped thread/feature
            # stays in its group and shows working status in place;
            # it is never moved to a separate "Working" section
            # (Brian UX note, T3 video, 2026-12-20).
            "group": str(raw.get("group") or "")[:80],
            "lead": lead_lane, "worker": worker_lane,
            "costUsd": None, "costKnown": False, "eval": None,
            "prUrl": "", "createdAt": _now(), "updatedAt": _now(),
            "history": [{"at": _now(), "event": "queued"}],
        })
    conflicts = ownership_conflicts(planned)
    if conflicts:
        raise ValueError(f"file-ownership conflicts: {conflicts}")
    run = {"id": run_id, "supervised": bool(supervised),
           "maxParallel": int(max_parallel), "workerCount": int(worker_count),
           "activeModelCallCap": int(max_parallel) + 1,
           "runCostCapUsd": run_cap, "dailyCostCapUsd": daily_cap,
           "estimatedCostUsd": round(estimate, 6),
           "featureIds": [f["id"] for f in planned], "createdAt": _now()}
    state["runs"].append(run)
    state["features"].extend(planned)
    return state, run


def _feature(state, feature_id):
    for feature in state["features"]:
        if feature["id"] == feature_id:
            return feature
    raise ValueError(f"unknown feature: {feature_id}")


def _transition(feature, new_state, event):
    feature["state"] = new_state
    feature["updatedAt"] = _now()
    feature["history"].append({"at": _now(), "event": event})


def check_startable(state, feature_id):
    """Validate a claim without mutating state (worktree precheck)."""
    feature = _feature(state, feature_id)
    _start_checks(state, feature)
    return feature


def _start_checks(state, feature):
    feature_id = feature["id"]
    if state.get("killSwitch"):
        raise ValueError("kill switch is on")
    feature = _feature(state, feature_id)
    if feature["state"] != "queued":
        raise ValueError(f"feature is {feature['state']}, not queued")
    run = next(r for r in state["runs"] if r["id"] == feature["runId"])
    running = [f for f in state["features"]
               if f["runId"] == run["id"] and f["state"] == "running"]
    if len(running) >= run["maxParallel"]:
        raise ValueError(f"parallelism cap {run['maxParallel']} reached")
    estimate = sum(lane["estimatedCostUsd"] or 0.0
                   for lane in (feature["lead"], feature["worker"])
                   if lane["classification"] == "paid")
    if estimate:
        run_spent = sum(f["costUsd"] or 0.0 for f in state["features"]
                        if f["runId"] == run["id"] and f["costKnown"])
        today = _now()[:10]
        daily_spent = _num(state.get("dailySpend", {}).get(today)) or 0.0
        if run["runCostCapUsd"] is not None \
                and run_spent + estimate > run["runCostCapUsd"]:
            raise ValueError("feature estimate breaches remaining run cap")
        if run["dailyCostCapUsd"] is not None \
                and daily_spent + estimate > run["dailyCostCapUsd"]:
            raise ValueError("feature estimate breaches remaining daily cap")
    return feature


def start_feature(state, feature_id):
    """Claim a queued feature if parallelism/caps/kill switch allow."""
    feature = check_startable(state, feature_id)
    _transition(feature, "running", "started")
    return feature


def record_cost(state, feature_id, cost_usd, today=None):
    """Record actual known cost; breach of caps trips the kill switch."""
    feature = _feature(state, feature_id)
    cost = _num(cost_usd)
    if cost is None:
        raise ValueError("cost must be a non-negative number; "
                         "leave unknown cost unrecorded")
    feature["costUsd"] = round((feature["costUsd"] or 0.0) + cost, 6)
    feature["costKnown"] = True
    today = today or _now()[:10]
    state["dailySpend"][today] = round(
        (_num(state["dailySpend"].get(today)) or 0.0) + cost, 6)
    run = next(r for r in state["runs"] if r["id"] == feature["runId"])
    run_spent = sum(f["costUsd"] or 0.0 for f in state["features"]
                    if f["runId"] == run["id"] and f["costKnown"])
    breached = []
    if run["runCostCapUsd"] is not None and run_spent > run["runCostCapUsd"]:
        breached.append("run cap")
    if run["dailyCostCapUsd"] is not None \
            and state["dailySpend"][today] > run["dailyCostCapUsd"]:
        breached.append("daily cap")
    if breached:
        state["killSwitch"] = True
        state["killReason"] = f"cost cap breached: {', '.join(breached)}"
        for other in state["features"]:
            if other["state"] in ("running", "eval"):
                other["haltedFrom"] = other["state"]
                _transition(other, "blocked", state["killReason"])
    return feature


def complete_feature(state, feature_id, *, pr_url="", cost_usd=None,
                     today=None):
    feature = _feature(state, feature_id)
    # In-flight work halted by a cost breach/kill switch can still be
    # reconciled (result + actual cost recorded) without dispatching
    # new work; eval gate still applies afterwards.
    reconciling = (feature["state"] == "blocked"
                   and feature.get("haltedFrom") == "running")
    if reconciling:
        feature.pop("haltedFrom", None)
    elif feature["state"] != "running":
        raise ValueError(f"feature is {feature['state']}, not running")
    if pr_url and not re.fullmatch(
            r"https://github\.com/[\w.-]+/[\w.-]+/pull/\d+", pr_url):
        raise ValueError("pr_url must be a GitHub pull request URL")
    feature["prUrl"] = pr_url
    _transition(feature, "eval", "build complete; awaiting eval gate")
    if cost_usd is not None:
        record_cost(state, feature_id, cost_usd, today=today)
    if reconciling and feature["state"] == "blocked":
        # Recording the reconciled cost re-tripped the halt; the
        # feature itself is done building, so it awaits eval.
        feature.pop("haltedFrom", None)
        _transition(feature, "eval", "reconciled after halt; awaiting eval")
    return feature


def eval_gate(feature, *, max_false_completion_rate=0.0):
    """(passed, reason) from recorded eval evidence only."""
    ev = feature.get("eval")
    if not isinstance(ev, dict):
        return False, "no eval evidence recorded"
    if ev.get("criticalFailures", 0) > 0:
        return False, "critical eval failures"
    if ev.get("total", 0) <= 0 or ev.get("passed", 0) < ev.get("total", 0):
        return False, "eval suite not fully passing"
    if ev.get("falseCompletionRate", 1.0) > max_false_completion_rate:
        return False, "false-completion rate above threshold"
    return True, "eval gate passed"


def record_eval(state, feature_id, *, passed, total, critical_failures=0,
                false_completion_rate=0.0):
    feature = _feature(state, feature_id)
    if feature["state"] == "blocked" and feature.get("haltedFrom") == "running":
        raise ValueError("feature halted during build; complete it first")
    if feature["state"] not in ("eval", "blocked"):
        raise ValueError(f"feature is {feature['state']}, not awaiting eval")
    feature.pop("haltedFrom", None)
    for name, value in (("passed", passed), ("total", total),
                        ("critical_failures", critical_failures)):
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise ValueError(f"{name} must be a non-negative integer")
    if passed > total:
        raise ValueError("passed cannot exceed total")
    rate = _num(false_completion_rate)
    if rate is None or rate > 1:
        raise ValueError("false_completion_rate must be between 0 and 1")
    feature["eval"] = {"passed": passed, "total": total,
                       "criticalFailures": critical_failures,
                       "falseCompletionRate": rate, "at": _now()}
    ok, reason = eval_gate(feature)
    _transition(feature, "merge_queue" if ok else "blocked", reason)
    return feature


def merge_queue(state):
    """FIFO of eval-gated features awaiting supervised merge approval."""
    queued = [f for f in state["features"] if f["state"] == "merge_queue"]
    return sorted(queued, key=lambda f: f["updatedAt"])


def approve_merge(state, feature_id, *, approved_by):
    """Supervised approval only; merging itself stays a human action."""
    if not str(approved_by or "").strip():
        raise ValueError("merge approval needs a named approver")
    feature = _feature(state, feature_id)
    if feature["state"] != "merge_queue":
        raise ValueError(f"feature is {feature['state']}, not in merge queue")
    ok, reason = eval_gate(feature)
    if not ok:
        raise ValueError(reason)
    feature["mergeApprovedBy"] = str(approved_by)[:80]
    _transition(feature, "ready", f"merge approved by {approved_by}; "
                                  "merge remains a human action")
    return feature


def mark_merged(state, feature_id, *, commit=""):
    feature = _feature(state, feature_id)
    if feature["state"] != "ready":
        raise ValueError(f"feature is {feature['state']}, not merge-ready")
    feature["commit"] = str(commit)[:64]
    _transition(feature, "done", "merged by human")
    return feature


def kill(state, reason=""):
    state["killSwitch"] = True
    state["killReason"] = str(reason or "manual kill switch")[:200]
    for feature in state["features"]:
        if feature["state"] in ("running", "eval"):
            feature["haltedFrom"] = feature["state"]
            _transition(feature, "blocked", f"kill switch: {state['killReason']}")
    return state


def resume(state):
    state["killSwitch"] = False
    state["killReason"] = ""
    for feature in state["features"]:
        if feature["state"] == "blocked" and feature.get("haltedFrom"):
            prior = feature.pop("haltedFrom")
            _transition(feature, prior, "resumed after halt")
    return state


def worktree_commands(feature, repo="."):
    """Exact git commands for the feature worktree (not executed)."""
    return [["git", "-C", repo, "worktree", "add", "-b", feature["branch"],
             feature["worktree"]]]


def create_worktree(feature, repo="."):
    """Create the feature worktree/branch; refuses unsafe repo paths."""
    repo_path = Path(repo).expanduser()
    if not (repo_path / ".git").exists():
        raise ValueError(f"not a git repository: {repo}")
    target = repo_path / feature["worktree"]
    if target.exists():
        branch = subprocess.run(
            ["git", "-C", str(target), "branch", "--show-current"],
            capture_output=True, text=True, timeout=30, check=False)
        common = subprocess.run(
            ["git", "-C", str(target), "rev-parse", "--git-common-dir"],
            capture_output=True, text=True, timeout=30, check=False)
        repo_common = subprocess.run(
            ["git", "-C", str(repo_path), "rev-parse", "--git-common-dir"],
            capture_output=True, text=True, timeout=30, check=False)
        def _abs(out, base):
            path = Path(out.strip())
            return (base / path).resolve() if not path.is_absolute() \
                else path.resolve()
        same_repo = common.returncode == 0 and repo_common.returncode == 0 \
            and _abs(common.stdout, target) == _abs(repo_common.stdout,
                                                    repo_path)
        if same_repo and branch.stdout.strip() == feature["branch"]:
            return str(target)  # retry after a rejected claim reuses it
        raise ValueError(f"worktree already exists: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(worktree_commands(feature, str(repo_path))[0],
                            capture_output=True, text=True, timeout=60,
                            check=False)
    if result.returncode != 0:
        raise ValueError(f"git worktree add failed: {result.stderr.strip()}")
    return str(target)


def ledger_entry(feature, outcome=None):
    """Build-ledger record for a feature; unknown cost stays unknown."""
    worker, lead = feature["worker"], feature["lead"]
    paid_lead = lead["classification"] in ("paid", "subscription")
    lane = lead if paid_lead else worker
    return {
        "id": (f"factory:{feature['stateId']}:{feature['runId']}:"
               f"{feature['id']}" if feature.get("stateId") else
               f"factory:{feature['runId']}:{feature['id']}"),
        "timestamp": _now(),
        "title": feature["title"], "taskId": feature["id"],
        "branch": feature["branch"], "prUrl": feature.get("prUrl", ""),
        "commit": feature.get("commit", ""), "role": "factory",
        "provider": lane["provider"], "model": lane["model"],
        "classification": lane["classification"],
        "costUsd": feature["costUsd"] if feature["costKnown"] else None,
        "outcome": outcome or feature["state"],
        "tests": (f"eval {feature['eval']['passed']}/"
                  f"{feature['eval']['total']}"
                  if feature.get("eval") else ""),
    }


def _ledger_version(entry_id, base_id):
    """1 for the base id, N for ``<base>:vN``, else None."""
    if entry_id == base_id:
        return 1
    match = re.fullmatch(re.escape(base_id) + r":v(\d+)",
                         str(entry_id or ""))
    return int(match.group(1)) if match else None


def _same_ledger_entry(entry, existing):
    """Material equality: everything except id/timestamp/supersedes.

    Cost is material, so unknown -> $0 (or $0 -> unknown) is a real
    change that must be recorded, never silently dropped; $0 stays
    proven-only.
    """
    ignored = {"id", "timestamp", "supersedes"}
    keys = (set(entry) | set(existing)) - ignored
    return all(entry.get(key) == existing.get(key) for key in keys)


def record_ledger(feature, ledger_path="~/pi-logs/build-ledger.jsonl",
                  outcome=None):
    """Append the feature to the build ledger.

    An identical retry is idempotent and returns the stored entry.
    A changed record for the same feature (e.g. ``complete`` then
    ``mark-merged``, or a corrected cost) appends a ``:vN`` entry
    that supersedes the previous one: the append-only history is
    preserved and aggregation counts the feature once, at its
    latest outcome/cost. A differing duplicate is never silently
    ignored.

    Identity is the state-namespaced id (legacy un-namespaced ids
    are still followed so pre-namespace chains continue, and a
    manual correction linked by ``supersedes`` — whatever its id —
    is the active record a later factory update supersedes,
    carrying the corrected fields forward). Rows whose stored
    taskId is a different feature never match, so a redacted id
    cannot merge unrelated features; ids that ledger redaction
    would mangle (e.g. a ``rotate-token`` run) use hyphens.
    """
    try:
        import build_ledger
    except ImportError:  # when run as a script from elsewhere
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import build_ledger
    raw = ledger_entry(feature, outcome)
    entry = build_ledger.normalize(raw, "factory")
    bases = [entry["id"]]
    if entry["id"] != raw["id"]:  # redaction would mangle this id
        raw = {**raw, "id": raw["id"].replace(":", "-")}
        entry = build_ledger.normalize(raw, "factory")
        bases.insert(0, entry["id"])
    legacy = f"factory:{feature['runId']}:{feature['id']}"
    for base in (legacy, legacy.replace(":", "-")):
        norm = build_ledger.normalize({**raw, "id": base},
                                      "factory")["id"]
        if norm not in bases:
            bases.append(norm)
    for attempt in range(3):
        rows = build_ledger.read_entries(ledger_path)
        chain = []
        for row in rows:
            if row.get("taskId") not in (None, "", entry["taskId"]):
                continue  # different feature; never supersede it
            for base in bases:
                version = _ledger_version(row.get("id"), base)
                if version is not None:
                    chain.append((version, base, row))
                    break
        if not chain:
            candidate = entry
        else:
            version, base, latest = max(chain, key=lambda i: i[0])
            # Follow manual corrections linked by supersedes.
            successor = {r.get("supersedes"): r for r in rows
                         if r.get("supersedes")}
            active = latest
            while active.get("id") in successor:
                active = successor[active["id"]]
            stored = build_ledger.normalize(active, "factory")
            # Last factory-origin snapshot, tracked separately from
            # the active row: a manual correction may occupy a
            # factory-style :vN id, and corrections may chain.
            factory_rows = [i for i in chain
                            if i[2].get("provenance") == "factory"]
            # A backfilled/imported completion may lack factory
            # provenance; its lineage root is still the baseline
            # the factory values were emitted from.
            baseline = (max(factory_rows, key=lambda i: i[0])[2]
                        if factory_rows else
                        min(chain, key=lambda i: i[0])[2])
            if active is baseline:
                merged = entry
            else:
                # Carry corrected fields forward: apply only what
                # the factory changed since its own last snapshot
                # (outcome/commit/...), keep corrected values.
                before = build_ledger.normalize(baseline, "factory")
                merged = {**stored, "timestamp": entry["timestamp"],
                          **{k: v for k, v in entry.items()
                             if k not in ("id", "timestamp",
                                          "supersedes")
                             and before.get(k) != v}}
                # Explicit merge facts beat correction defaults
                # (a cost-only correction stores outcome "recorded"
                # and no commit); corrected cost still carries.
                # Commit/PR link only fill blanks, so a corrected
                # commit or PR link is never reverted.
                if outcome:
                    merged["outcome"] = entry["outcome"]
                for key in ("commit", "prUrl"):
                    if entry.get(key) and not merged.get(key):
                        merged[key] = entry[key]
            if _same_ledger_entry(merged, stored):
                return stored  # identical retry; already recorded
            candidate = {**merged, "id": f"{base}:v{version + 1}",
                         "supersedes": active["id"]}
            if len(candidate["id"]) > 160:
                # normalize() truncates ids at 160 chars on read-back;
                # refuse rather than write a record that would
                # collide with, or fail to supersede, its predecessor.
                raise ValueError(
                    f"ledger id too long to version: {base}")
        try:
            return build_ledger.append_entry(candidate, ledger_path)
        except ValueError as exc:
            if "duplicate" not in str(exc) or attempt == 2:
                raise
            # A concurrent writer appended between our read and
            # append; re-read and re-evaluate instead of dropping
            # this record.
    raise AssertionError("unreachable")

def status_summary(state):
    """Allowlisted factory view for T3/dashboard/phone."""
    counts = {name: 0 for name in FEATURE_STATES}
    for feature in state["features"]:
        counts[feature["state"]] = counts.get(feature["state"], 0) + 1
    return {
        "schemaVersion": SCHEMA_VERSION,
        "killSwitch": bool(state.get("killSwitch")),
        "killReason": _redact(state.get("killReason")),
        "counts": counts,
        "mergeQueue": [f["id"] for f in merge_queue(state)],
        "dailySpend": {k: v for k, v in
                       sorted(state.get("dailySpend", {}).items())[-7:]},
        "features": [{
            "id": f["id"], "title": _redact(f["title"]), "state": f["state"],
            "group": _redact(f.get("group", ""), 80),
            "branch": f["branch"], "prUrl": f.get("prUrl", ""),
            "lead": f"{f['lead']['provider']}/{f['lead']['model']}",
            "leadClass": f["lead"]["classification"],
            "worker": f"{f['worker']['provider']}/{f['worker']['model']}",
            "workerClass": f["worker"]["classification"],
            "costUsd": f["costUsd"] if f["costKnown"] else None,
            "costKnown": f["costKnown"],
            "eval": f.get("eval"),
        } for f in state["features"][-50:]],
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--state", default=DEFAULT_STATE)
    parser.add_argument("--ledger", default="~/pi-logs/build-ledger.jsonl")
    sub = parser.add_subparsers(dest="command", required=True)
    plan = sub.add_parser("plan")
    plan.add_argument("--features", required=True,
                      help="JSON file: [{title, ownership[]}]")
    plan.add_argument("--run-id")
    plan.add_argument("--worker-count", type=int,
                      default=DEFAULT_WORKER_COUNT,
                      help="active workers (default 3: lead+3 on Legion)")
    plan.add_argument("--max-parallel", type=int, default=None,
                      help="features running at once (default: worker count)")
    plan.add_argument("--unsupervised", action="store_true")
    plan.add_argument("--lead-json", default="{}")
    plan.add_argument("--worker-json", default="{}")
    plan.add_argument("--run-cost-cap-usd", type=float)
    plan.add_argument("--daily-cost-cap-usd", type=float)
    start = sub.add_parser("start")
    start.add_argument("feature")
    start.add_argument("--repo", default=".",
                       help="git repo for the feature worktree")
    start.add_argument("--no-worktree", action="store_true",
                       help="claim only; provision the worktree yourself")
    for name in ("merge-next", "status", "resume"):
        sub.add_parser(name).add_argument("feature", nargs="?")
    complete = sub.add_parser("complete")
    complete.add_argument("feature")
    complete.add_argument("--pr-url", default="")
    complete.add_argument("--cost-usd", type=float)
    ev = sub.add_parser("eval")
    ev.add_argument("feature")
    ev.add_argument("--passed", type=int, required=True)
    ev.add_argument("--total", type=int, required=True)
    ev.add_argument("--critical-failures", type=int, default=0)
    ev.add_argument("--false-completion-rate", type=float, default=0.0)
    approve = sub.add_parser("approve-merge")
    approve.add_argument("feature")
    approve.add_argument("--approved-by", required=True)
    merged = sub.add_parser("mark-merged")
    merged.add_argument("feature")
    merged.add_argument("--commit", default="")
    kill_cmd = sub.add_parser("kill")
    kill_cmd.add_argument("--reason", default="")
    args = parser.parse_args(argv)
    read_only = args.command in ("status", "merge-next")
    lock = state_lock(args.state)
    if not read_only:
        lock.__enter__()
    try:
        state = load_state(args.state)
        if args.command == "plan":
            features = json.loads(Path(args.features).read_text())
            state, run = plan_run(
                state, features, run_id=args.run_id,
                worker_count=args.worker_count,
                max_parallel=args.max_parallel,
                supervised=not args.unsupervised,
                lead=json.loads(args.lead_json),
                worker=json.loads(args.worker_json),
                run_cost_cap_usd=args.run_cost_cap_usd,
                daily_cost_cap_usd=args.daily_cost_cap_usd)
            result = {"run": run}
        elif args.command == "start":
            feature = _feature(state, args.feature)
            worktree = None
            if not args.no_worktree:
                # Validate the claim first, then provision, then
                # claim: neither a rejected claim nor a failed
                # worktree strands the feature.
                check_startable(state, args.feature)
                worktree = create_worktree(feature, args.repo)
            result = {"feature": start_feature(state, args.feature),
                      "worktree": worktree}
        elif args.command == "complete":
            feature = complete_feature(state, args.feature,
                                       pr_url=args.pr_url,
                                       cost_usd=args.cost_usd)
            record_ledger(feature, args.ledger)
            result = {"feature": feature}
        elif args.command == "eval":
            feature = record_eval(
                state, args.feature, passed=args.passed, total=args.total,
                critical_failures=args.critical_failures,
                false_completion_rate=args.false_completion_rate)
            result = {"feature": feature}
        elif args.command == "approve-merge":
            result = {"feature": approve_merge(
                state, args.feature, approved_by=args.approved_by)}
        elif args.command == "mark-merged":
            feature = mark_merged(state, args.feature, commit=args.commit)
            record_ledger(feature, args.ledger, outcome="merged")
            result = {"feature": feature}
        elif args.command == "merge-next":
            queue = merge_queue(state)
            result = {"next": queue[0]["id"] if queue else None,
                      "queue": [f["id"] for f in queue]}
        elif args.command == "kill":
            kill(state, args.reason)
            result = status_summary(state)
        elif args.command == "resume":
            resume(state)
            result = status_summary(state)
        else:
            result = status_summary(state)
        if not read_only:
            save_state(state, args.state)
    except (ValueError, json.JSONDecodeError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 2
    finally:
        if not read_only:
            lock.__exit__()
    print(json.dumps({"ok": True, **result}, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
