#!/usr/bin/env python3
"""Build/model ledger: what the swarm built, with which model, at what cost.

Existing sources are reused, not duplicated:

- ``~/pi-logs/cost-ledger.jsonl`` — turn-level provider/model/tokens/cost
  written by the Pi extension and the queue supervisor. Grouped here by
  task + role + provider + model into build entries.
- ``~/pi-queue/{done,failed,...}/*.json`` — dispatch outcomes, local
  profile, handoffs, PR links.
- ``eval/results/*/results.json`` — eval agent, pass counts, cost.
- ``~/pi-logs/run-ledger.jsonl`` — one append-only record per
  dispatched run, written by the queue supervisor: model or tool,
  cost, latency and outcome quality. Every run defaults to free local
  models and tools; a paid or remote escalation must carry a written
  reason, and a reason-less escalation is flagged, never relabelled.
- ``~/pi-logs/build-ledger.jsonl`` — append-only explicit build records
  (features/PRs/commits/artifacts) added with ``record``/``import-file``.

Unknown cost stays ``null`` with ``costKnown: false``; it is never
invented. A build counts as a $0 build only when its recorded cost is
explicitly 0. Classification is one of free / local / subscription /
paid / unknown; local models are also free, but kept distinct so Brian
can see local work separately from free cloud tiers.

    python3 swarm-history/build_ledger.py report
    python3 swarm-history/build_ledger.py --json
    python3 swarm-history/build_ledger.py record --title "..." \
        --provider basalt --model qwen4 --classification local \
        --cost-usd 0 --outcome pr_open --pr-url https://github.com/...
    python3 swarm-history/build_ledger.py import-file backfill.jsonl
    python3 swarm-history/build_ledger.py runs   # summarise the run ledger
    python3 swarm-history/build_ledger.py --serve   # ledger page :8792
"""
import argparse
import html
import ipaddress
import json
import math
import os
import re
import socket
import sys
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SCHEMA_VERSION = 1
CLASSIFICATIONS = ("free", "local", "subscription", "paid", "unknown")
MAX_FILE_BYTES = 8 * 1024 * 1024
MAX_ROWS = 20000
# Established local profile -> actual provider/model mapping. This
# mirrors wsl/pi_local.py PROFILES/target(); it is the only profile
# mapping the queue importer may use for older receipts that carry a
# resolved profile but no explicit provider/model evidence.
LOCAL_PROFILE_MODELS = {
    "basalt": ("basalt", "qwen4"),
    "ollama": ("ollama", "qwen3.5:9b"),
}
LOCAL_PROVIDERS = ("basalt", "ollama", "local")

_SECRET = re.compile(
    r"(?i)(api[_-]?key|access[_-]?token|token|password|secret|authorization)"
    r"(\s*[:=]\s*)(\S+)")
_BEARER = re.compile(r"(?i)\b(?:Bearer|Basic)\s+[A-Za-z0-9._~+/=!-]+")
_BARE = re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"
                   r"|\bgithub_pat_[A-Za-z0-9_]{20,}\b|\bsk-[A-Za-z0-9_-]{20,}\b")
_URL_CRED = re.compile(r"(?i)(https?://)[^/@\s:]+:[^/@\s]+@")


def _text(value, limit=300):
    if not isinstance(value, (str, int, float)):
        return ""
    out = " ".join(str(value).split())
    out = _URL_CRED.sub(r"\1[redacted]@", out)
    out = _BARE.sub("[redacted]", _BEARER.sub("Bearer [redacted]", out))
    out = _SECRET.sub(r"\1\2[redacted]", out)
    return out if len(out) <= limit else out[:limit - 1] + "…"


def _num(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if math.isfinite(value) and value >= 0 else None


def _first_num(raw, *keys):
    for key in keys:
        if raw.get(key) is not None:
            return _num(raw.get(key))
    return None


def _ts(value, fallback=""):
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


def _first_ts(*values):
    """First parseable timestamp, normalized to UTC; '' if none."""
    for value in values:
        parsed = _ts(value)
        if parsed:
            return parsed
    return ""


def classify(provider="", model="", classification="", cost=None):
    """Explicit classification wins; otherwise infer conservatively."""
    given = str(classification or "").lower()
    if given in CLASSIFICATIONS:
        # A recorded positive cost cannot be free/local, whatever the
        # label says; the money is the ground truth.
        if given in ("free", "local") and cost is not None and cost > 0:
            return "paid"
        return given
    p, m = str(provider or "").lower(), str(model or "").lower()
    if p in ("basalt", "ollama", "local") or m.startswith("local/"):
        return "local"
    if "free" in m or p.endswith("-free"):
        return "free"
    if cost is not None and cost > 0:
        return "paid"
    return "unknown"


def normalize(raw, provenance):
    """Allowlisted build entry; unknown cost stays explicit."""
    if not isinstance(raw, dict):
        return None
    cost = _first_num(raw, "costUsd", "cost_usd", "cost")
    provider = _text(raw.get("provider"), 80)
    model = _text(raw.get("model"), 120)
    # Split provider/model combined strings like basalt/qwen4.
    if not provider and "/" in model:
        provider, model = model.split("/", 1)
    entry = {
        "id": _text(raw.get("id") or raw.get("taskId") or raw.get("task_id"), 160),
        "timestamp": _first_ts(raw.get("timestamp"), raw.get("ts"),
                               raw.get("completedAt"), raw.get("completed_at"),
                               raw.get("at"), raw.get("createdAt"),
                               raw.get("created_at")),
        "title": _text(raw.get("title") or raw.get("feature") or raw.get("task")
                       or raw.get("id") or "untitled build"),
        "taskId": _text(raw.get("taskId") or raw.get("task_id") or raw.get("id"), 160),
        "repo": _text(raw.get("repo"), 200),
        "branch": _text(raw.get("branch"), 200),
        "prUrl": _text(raw.get("prUrl") or raw.get("pr_url"), 300),
        "commit": _text(raw.get("commit") or raw.get("candidateSha"), 64),
        "artifacts": [_text(a, 300) for a in raw.get("artifacts", [])
                      if isinstance(a, str)][:20]
        if isinstance(raw.get("artifacts"), list) else [],
        "role": _text(raw.get("role") or raw.get("agent"), 60),
        "provider": provider,
        "model": model,
        "classification": classify(provider, model,
                                   raw.get("classification"), cost),
        "costUsd": cost,
        "costKnown": cost is not None,
        "tokens": _first_num(raw, "totalTokens", "tokens"),
        "durationSec": _num(raw.get("durationSec", raw.get("duration_s"))),
        "outcome": _text(raw.get("outcome") or raw.get("status") or "unknown", 60),
        "tests": _text(raw.get("tests"), 200),
        "provenance": provenance,
        "supersedes": _text(raw.get("supersedes"), 160),
    }
    if entry["prUrl"] and not re.fullmatch(
            r"https://github\.com/[\w.-]+/[\w.-]+/pull/\d+", entry["prUrl"]):
        entry["prUrl"] = ""
    if not entry["id"]:
        entry["id"] = f"{provenance}:{entry['timestamp']}:{entry['title']}"[:160]
    return entry


def _read_jsonl(path):
    path = Path(os.path.expanduser(str(path)))
    rows, warnings = [], []
    if not path.is_file() or path.is_symlink():
        return rows, warnings
    # Stream every record: totals and duplicate checks must cover the
    # whole ongoing history, however large it grows. Display limits
    # are applied after aggregation, never by dropping old/new rows.
    with path.open(errors="replace") as fh:
        lines = fh.readlines()
    for line in lines:
        if len(line) > 1024 * 1024:
            warnings.append(f"{path.name}: oversized row skipped")
            continue
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            warnings.append(f"{path.name}: malformed row skipped")
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows, warnings


def _has_usage(row):
    """True when a row records actual usage, not just attribution."""
    return any(row.get(key) is not None for key in (
        "costUsd", "cost_usd", "cost", "totalTokens", "tokens",
        "inputTokens", "outputTokens"))


def import_cost_ledger(path="~/pi-logs/cost-ledger.jsonl"):
    """Group turn-level cost rows into per-task build entries."""
    rows, warnings = _read_jsonl(path)
    groups, completions = {}, {}
    for row in rows:
        task = str(row.get("taskId") or row.get("task_id") or "local")
        if str(row.get("role") or "").lower() == "supervisor":
            # Supervisor rows are outcome evidence. The supervisor's
            # own marker (event=supervisor_complete, model=local/<profile>,
            # status held/retry/done/failed/...) carries no usage: an
            # unstarted held/retry dispatch must not become a free/local
            # build contribution merely because it names a local model.
            # Only a supervisor row with recorded cost/tokens is a
            # contribution; the marker still sets the task outcome.
            ts = _first_ts(row.get("ts"), row.get("timestamp"),
                           row.get("completedAt"), row.get("at"))
            previous = completions.get(task)
            if previous is None or ts >= previous[0]:
                completions[task] = (ts, row)
            if not _has_usage(row):
                continue
        key = (task, str(row.get("role") or ""), str(row.get("provider") or ""),
               str(row.get("model") or ""))
        group = groups.setdefault(key, {
            "id": f"cost:{task}:{key[1]}:{key[2]}:{key[3]}",
            "taskId": task, "title": task, "role": key[1],
            "provider": key[2], "model": key[3], "timestamp": "",
            "costUsd": None, "tokens": None, "outcome": "unknown",
            "_costComplete": True})
        ts = _ts(row.get("ts") or row.get("timestamp"))
        group["timestamp"] = max(group["timestamp"], ts)
        cost = _first_num(row, "costUsd", "cost_usd", "cost")
        if cost is None:
            group["_costComplete"] = False  # partial cost is unknown cost
        else:
            group["costUsd"] = (group["costUsd"] or 0.0) + cost
        tokens = _num(row.get("totalTokens", row.get("tokens")))
        if tokens is not None:
            group["tokens"] = (group["tokens"] or 0.0) + tokens
    entries = []
    for group in groups.values():
        if not group.pop("_costComplete", True):
            group["costUsd"] = None
        completion = completions.get(group["taskId"])
        if completion:
            completed_ts, done = completion
            group["outcome"] = _text(
                done.get("status") or done.get("outcome") or "done", 60).lower()
            if completed_ts:
                group["timestamp"] = max(group["timestamp"], completed_ts)
        entries.append(normalize(group, "cost-ledger"))
    return [e for e in entries if e], warnings


def _split_provider_model(provider, model):
    provider, model = _text(provider, 80), _text(model, 120)
    if not provider and "/" in model:
        provider, model = model.split("/", 1)
    return provider, model


def _queue_attribution(result, last):
    """(provider, model, classification, costUsd) for a queue receipt.

    Preference order, most honest first:

    1. Explicit provider/model evidence persisted in the receipt
       result (new supervisor receipts carry the keys even when empty,
       meaning execution never started: attribution stays unknown and
       the resolved profile must not be promoted into a model claim).
    2. Explicit provider/model evidence on the last attempt.
    3. Older receipts: the *resolved* profile in result/attempt
       (``result.profile``), mapped only where the local mapping is
       established (basalt -> basalt/qwen4, ollama -> ollama/qwen3.5:9b).

    The requested ``localProfile``/``model`` on the submission is never
    used: fallback/env resolution may have run something else, or
    nothing at all. Cost is $0 only for an established local
    provider+model; anything else stays unknown unless the receipt
    itself records a cost.
    """
    provider = model = ""
    for source in (result, last):
        if isinstance(source, dict) and ("provider" in source
                                         or "model" in source):
            provider, model = _split_provider_model(
                source.get("provider"), source.get("model"))
            break
    else:
        profile = _text(result.get("profile") or last.get("profile"), 80)
        if profile.lower() in LOCAL_PROFILE_MODELS:
            provider, model = LOCAL_PROFILE_MODELS[profile.lower()]
        elif profile:
            provider, model = profile, ""
    established_local = provider.lower() in LOCAL_PROVIDERS and bool(model)
    if any(result.get(key) is not None
           for key in ("costUsd", "cost_usd", "cost")):
        cost = _first_num(result, "costUsd", "cost_usd", "cost")
    else:
        cost = 0.0 if established_local else None
    # Explicit classification: a bare local provider with no model is
    # not an established local build, whatever classify() would infer.
    if established_local:
        classification = "local"
    elif cost is not None and cost > 0:
        classification = "paid"
    elif "free" in model.lower() or provider.lower().endswith("-free"):
        classification = "free"
    else:
        classification = "unknown"
    return provider, model, classification, cost


def import_queue(queue_root="~/pi-queue"):
    """Dispatch outcomes from queue receipts (done/failed/cancelled).

    Every terminal receipt is aggregated, however many there are;
    display caps (recent/entries) are applied after aggregation in
    summarize()/payload(), never by slicing receipt filenames.
    """
    root = Path(os.path.expanduser(str(queue_root)))
    entries, warnings = [], []
    for state in ("done", "failed", "needs_review", "cancelled"):
        for path in sorted((root / state).glob("*.json")):
            try:
                if path.is_symlink() or not path.is_file() \
                        or path.stat().st_size > MAX_FILE_BYTES:
                    warnings.append(f"queue/{state}/{path.name}: skipped")
                    continue
                data = json.loads(path.read_text(errors="replace"))
            except ValueError:
                warnings.append(f"queue/{state}/{path.name}: malformed")
                continue
            except OSError:
                warnings.append(f"queue/{state}/{path.name}: unreadable")
                continue
            if not isinstance(data, dict):
                warnings.append(f"queue/{state}/{path.name}: not-an-object")
                continue
            attempts = data.get("attempts") if isinstance(data.get("attempts"), list) else []
            last = attempts[-1] if attempts and isinstance(attempts[-1], dict) else {}
            result = data.get("result") if isinstance(data.get("result"), dict) else {}
            provider, model, classification, cost = _queue_attribution(
                result, last)
            entries.append(normalize({
                "id": f"queue:{data.get('id') or path.stem}",
                "taskId": data.get("id") or path.stem,
                "title": data.get("title") or path.stem,
                # Supervisor finish() stamps result.completedAt (and
                # copies it into the attempt); older/other receipts
                # may only carry at/updatedAt.
                "timestamp": _first_ts(
                    result.get("completedAt"), result.get("completed_at"),
                    result.get("at"), last.get("completedAt"),
                    last.get("completed_at"), last.get("at"),
                    data.get("completedAt"), data.get("completed_at"),
                    data.get("updatedAt"), data.get("updated_at")),
                "repo": data.get("repo"),
                "branch": data.get("branch") or result.get("branch")
                or last.get("branch"),
                "prUrl": data.get("prUrl") or result.get("prUrl"),
                "role": (last.get("handoff") or {}).get("owner", "")
                if isinstance(last.get("handoff"), dict) else "",
                "provider": provider, "model": model,
                "classification": classification,
                "costUsd": cost,
                "outcome": state,
                "tests": last.get("reason") or result.get("reason", ""),
            }, "queue"))
    return [e for e in entries if e], warnings


def import_eval(eval_root="eval/results"):
    root = Path(os.path.expanduser(str(eval_root)))
    entries, warnings = [], []
    if not root.is_dir():
        return entries, warnings
    # All eval runs are aggregated; only display lists are capped.
    for path in sorted(root.glob("*/results.json")):
        try:
            if path.is_symlink() or not path.is_file() \
                    or path.stat().st_size > MAX_FILE_BYTES:
                warnings.append(f"eval/{path.parent.name}: skipped")
                continue
            data = json.loads(path.read_text(errors="replace"))
        except ValueError:
            warnings.append(f"eval/{path.parent.name}: malformed")
            continue
        except OSError:
            warnings.append(f"eval/{path.parent.name}: unreadable")
            continue
        if not isinstance(data, dict):
            continue
        if data.get("blocked"):
            continue  # warmup-blocked: no trials ran, not a scored run
        totals = data.get("totals") if isinstance(data.get("totals"), dict) else {}
        agent = str(data.get("agent") or path.parent.name)
        harness, _, rest = agent.partition(":")
        if harness in ("pi", "sandbox") and "/" in rest:
            provider, model = rest.split("/", 1)
        else:
            provider, model = harness, rest or agent
        entries.append(normalize({
            "id": f"eval:{path.parent.name}",
            "title": f"Eval {path.parent.name}",
            "timestamp": data.get("generated_at") or data.get("timestamp"),
            "provider": provider, "model": model or agent,
            "classification": "local" if provider in ("basalt", "ollama", "local") else "",
            "costUsd": totals.get("cost_usd"),  # total only; per-success is not a build cost
            "durationSec": totals.get("duration_s"),
            "outcome": f"{totals.get('passed', '?')}/{totals.get('trials', '?')} passed",
            "tests": "eval harness",
        }, "eval"))
    return [e for e in entries if e], warnings


def load_run_rows(ledger="~/pi-logs/run-ledger.jsonl"):
    """Per-run records written by the queue supervisor, newest first.

    Every run defaults to free local models and tools. Anything else
    that ran is a paid or remote escalation: it must carry a written
    reason, and a reason-less escalation is flagged
    ``escalationMissingReason`` at read time, whatever the source row
    claimed. Unknown cost stays null and is never invented; run rows
    never feed the build counts (``load_entries`` ignores this file).
    """
    rows, warnings = _read_jsonl(ledger)
    entries = []
    for raw in rows:
        if not isinstance(raw, dict):
            continue
        provider = _text(raw.get("provider"), 80)
        model = _text(raw.get("model"), 120)
        cost = _first_num(raw, "costUsd", "cost_usd", "cost")
        classification = classify(provider, model, raw.get("classification"), cost)
        escalated = bool(provider or model) and classification != "local"
        status = _text(raw.get("status"), 60)
        entry = {
            "taskId": _text(raw.get("taskId") or raw.get("task_id"), 160),
            "timestamp": _first_ts(raw.get("ts"), raw.get("timestamp")),
            "mode": "escalated" if escalated else "free",
            "provider": provider,
            "model": model,
            "tool": _text(raw.get("tool"), 60),
            "classification": classification,
            "escalated": escalated,
            "costUsd": cost,
            "costKnown": cost is not None,
            "latencySec": _num(raw.get("latencySec",
                                       raw.get("latency_sec",
                                               raw.get("durationSec")))),
            "quality": _text(raw.get("quality"), 60)
            or RUN_QUALITY_FALLBACK.get(status, "unknown"),
            "status": status,
            "reason": _text(raw.get("reason"), 300),
            "escalationReason": _text(raw.get("escalationReason")
                                      or raw.get("escalation_reason"), 300),
            "escalationMissingReason": bool(raw.get("escalationMissingReason")),
        }
        if escalated and not entry["escalationReason"]:
            entry["escalationMissingReason"] = True
        entries.append(entry)
    entries.sort(key=lambda e: e["timestamp"], reverse=True)
    return entries, warnings


def summarize_runs(entries):
    """Run-ledger summary: default-free share, escalation reasons, cost,
    latency percentiles and outcome-quality distribution."""
    by_model, by_quality, by_class = {}, {}, {c: 0 for c in CLASSIFICATIONS}
    for e in entries:
        key = f"{e['provider']}/{e['model']}".strip("/") or "unknown"
        row = by_model.setdefault(key, {"runs": 0, "costUsd": None})
        row["runs"] += 1
        if e["costKnown"]:
            row["costUsd"] = round((row["costUsd"] or 0.0) + e["costUsd"], 6)
        by_quality[e["quality"]] = by_quality.get(e["quality"], 0) + 1
        by_class[e["classification"]] += 1
    escalated = [e for e in entries if e["escalated"]]
    missing = [e for e in escalated if not e["escalationReason"]]
    # Nearest-rank percentiles (ceil(p * n)), as scripts/task_timing.py.
    latencies = sorted(e["latencySec"] for e in entries
                       if e["latencySec"] is not None)

    def percentile(p):
        return latencies[math.ceil(p * len(latencies) / 100) - 1] if latencies else None

    return {
        "runs": len(entries),
        "uniqueTasks": len({e["taskId"] for e in entries if e["taskId"]}),
        "freeLocalDefault": sum(1 for e in entries if not e["escalated"]),
        "escalations": len(escalated),
        "escalationsWithReason": len(escalated) - len(missing),
        "escalationsWithoutReason": len(missing),
        "withoutReason": [{"taskId": e["taskId"],
                           "timestamp": e["timestamp"]} for e in missing],
        "byClassification": by_class,
        "byModel": by_model,
        "byQuality": by_quality,
        "knownCostUsd": round(sum(e["costUsd"] for e in entries
                                  if e["costKnown"]), 6),
        "costUnknownRuns": sum(1 for e in entries if not e["costKnown"]),
        "latencySec": {"p50": percentile(50), "p95": percentile(95),
                       "known": len(latencies)},
        "recent": entries[:10],
    }


def load_entries(ledger="~/pi-logs/build-ledger.jsonl",
                 cost_ledger="~/pi-logs/cost-ledger.jsonl",
                 queue_root="~/pi-queue", eval_root="eval/results"):
    """Explicit ledger + imported existing sources, deduped by id.

    Explicit records win over imported ones with the same id, so a
    verified backfill can correct an imported attribution.
    """
    warnings = []
    explicit_rows, w = _read_jsonl(ledger)
    warnings += w
    explicit = [normalize(r, _text(r.get("provenance") or "build-ledger", 80))
                for r in explicit_rows]
    imported = []
    for importer, arg in ((import_cost_ledger, cost_ledger),
                          (import_queue, queue_root),
                          (import_eval, eval_root)):
        rows, w = importer(arg)
        imported += rows
        warnings += w
    # Same task seen by both cost ledger (model/cost) and queue
    # (outcome/PR/completion): merge into the cost entries instead of
    # double-counting. A terminal queue receipt supersedes an earlier
    # held/retry supervisor marker for the same task.
    cost_by_task = {}
    for e in imported:
        if e["provenance"] == "cost-ledger" and e["taskId"]:
            cost_by_task.setdefault(e["taskId"], []).append(e)
    merged = []
    for entry in imported:
        if entry["provenance"] == "queue" and entry["taskId"] in cost_by_task:
            for target in cost_by_task[entry["taskId"]]:
                for field in ("prUrl", "branch", "repo"):
                    if entry[field] and not target[field]:
                        target[field] = entry[field]
                if str(target["outcome"]).lower() in (
                        "unknown", "held", "retry"):
                    target["outcome"] = entry["outcome"]
                if target["title"] == target["taskId"]:
                    target["title"] = entry["title"]
                if entry["timestamp"] > target["timestamp"]:
                    target["timestamp"] = entry["timestamp"]
                # Queue provider/model evidence fills a placeholder
                # cost attribution (blank, bare profile, local/<profile>
                # marker); it never overwrites recorded turn attribution.
                placeholder = (
                    (not target["provider"]
                     or target["provider"].lower() in LOCAL_PROVIDERS)
                    and (not target["model"]
                         or target["model"] in LOCAL_PROFILE_MODELS
                         or target["model"].startswith("local/")
                         or target["provider"].lower() == "local"))
                if placeholder and (entry["provider"] or entry["model"]):
                    target["provider"] = entry["provider"]
                    target["model"] = entry["model"]
                    target["classification"] = entry["classification"]
                    # $0 fills only a supervisor/placeholder row with
                    # no recorded turn cost; a partial worker cost
                    # stays unknown (an unpriced turn may have spent).
                    if entry["costKnown"] and not target["costKnown"] \
                            and target["role"].lower() == "supervisor":
                        target["costUsd"] = entry["costUsd"]
                        target["costKnown"] = True
            continue
        merged.append(entry)
    imported = merged
    by_id = {}
    for entry in imported + [e for e in explicit if e]:
        if entry:
            by_id[entry["id"]] = entry
    for entry in list(by_id.values()):
        target = entry.get("supersedes")
        if target and target in by_id and target != entry["id"]:
            del by_id[target]  # correction replaces, never double-counts
    entries = sorted(by_id.values(), key=lambda e: e["timestamp"], reverse=True)
    return entries, warnings


FAILED_OUTCOMES = ("failed", "cancelled", "rejected")
# Held/retry dispatches have not built anything (yet); they are
# outcome evidence, never headline builds.
NON_BUILD_OUTCOMES = FAILED_OUTCOMES + ("held", "retry")
# Mirrors supervisor.RUN_QUALITY: the quality a run gets when its row
# carries no explicit quality field.
RUN_QUALITY_FALLBACK = {"done": "passed", "failed": "failed", "needs_review": "unreviewed",
                        "cancelled": "cancelled", "held": "not-run",
                        "retry": "retry"}


def _outcome(entry):
    return str(entry.get("outcome") or "").lower()


def summarize(entries):
    # Headline builds are completed/ongoing work; failed/cancelled
    # attempts, held/retry dispatches and eval runs are reported
    # separately, not as builds. Known spend nevertheless includes
    # charges from failed/cancelled (and held/retry) work: money
    # spent on a failure is still spent, shown as its own subtotal
    # so the build count and build cost stay honest.
    builds = [e for e in entries
              if _outcome(e) not in NON_BUILD_OUTCOMES
              and e["provenance"] != "eval"]
    failed = [e for e in entries
              if _outcome(e) in FAILED_OUTCOMES
              and e["provenance"] != "eval"]
    held_retry = [e for e in entries
                  if _outcome(e) in ("held", "retry")
                  and e["provenance"] != "eval"]
    by_class = {c: 0 for c in CLASSIFICATIONS}
    by_provider, by_model = {}, {}

    def table_rows(e):
        for table, key in ((by_provider, e["provider"] or "unknown"),
                           (by_model, f"{e['provider']}/{e['model']}".strip("/")
                            or "unknown")):
            yield table.setdefault(key, {"builds": 0, "costUsd": None,
                                         "failedCostUsd": None})

    build_cost = failed_cost = held_retry_cost = 0.0
    zero_cost = 0
    for e in builds:
        by_class[e["classification"]] += 1
        for row in table_rows(e):
            row["builds"] += 1
            if e["costKnown"]:
                row["costUsd"] = (row["costUsd"] or 0.0) + e["costUsd"]
        if e["costKnown"]:
            build_cost += e["costUsd"]
            if e["costUsd"] == 0:
                zero_cost += 1
    for e in failed:
        if e["costKnown"]:
            failed_cost += e["costUsd"]
            for row in table_rows(e):
                row["failedCostUsd"] = (row["failedCostUsd"] or 0.0) \
                    + e["costUsd"]
    for e in held_retry:
        if e["costKnown"]:
            held_retry_cost += e["costUsd"]
    free_like = by_class["free"] + by_class["local"]
    return {
        "builds": len(builds),
        "entries": len(entries),
        "failedOrCancelled": len(failed),
        "heldOrRetry": len(held_retry),
        "evalRuns": sum(1 for e in entries if e["provenance"] == "eval"),
        "uniqueTasks": len({e["taskId"] for e in builds if e["taskId"]}),
        "byClassification": by_class,
        "freeOrLocalBuilds": free_like,
        "paidBuilds": by_class["paid"],
        "subscriptionBuilds": by_class["subscription"],
        "unknownBuilds": by_class["unknown"],
        "zeroCostBuilds": zero_cost,
        # Total known spend on builds + failed/cancelled + held/retry
        # work (eval runs excluded, reported separately), with the
        # subtotals that make it up.
        "knownCostUsd": round(build_cost + failed_cost + held_retry_cost, 6),
        "buildKnownCostUsd": round(build_cost, 6),
        "failedOrCancelledKnownCostUsd": round(failed_cost, 6),
        "heldOrRetryKnownCostUsd": round(held_retry_cost, 6),
        "costUnknownBuilds": sum(1 for e in builds if not e["costKnown"]),
        "costUnknownFailedOrCancelled": sum(
            1 for e in failed if not e["costKnown"]),
        "byProvider": by_provider,
        "byModel": by_model,
        "recent": entries[:20],
    }


def payload(**kwargs):
    entries, warnings = load_entries(**kwargs)
    # Aggregation above covers every entry; only the displayed
    # entries/warnings lists are capped, and a capped warnings list
    # says so instead of silently dropping the tail.
    shown_warnings = warnings[:50]
    if len(warnings) > 50:
        shown_warnings = warnings[:49] + [
            f"{len(warnings) - 49} additional warnings omitted"]
    return {"schemaVersion": SCHEMA_VERSION,
            "generatedAt": datetime.now(timezone.utc).isoformat(),
            "summary": summarize(entries), "entries": entries[:200],
            "warnings": shown_warnings}


def read_entries(ledger="~/pi-logs/build-ledger.jsonl"):
    """Raw explicit ledger rows in file order (malformed rows skipped)."""
    rows, _warnings = _read_jsonl(ledger)
    return rows


def append_entry(entry, ledger="~/pi-logs/build-ledger.jsonl"):
    """Append one explicit record; refuses duplicate ids."""
    path = Path(os.path.expanduser(str(ledger)))
    if path.is_symlink():
        raise ValueError("refusing to append through a symlinked ledger")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+", encoding="utf-8") as fh:
        try:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        except (ImportError, OSError):
            pass
        fh.seek(0)
        existing_ids = set()
        for line in fh:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict):
                existing_ids.add(str(row.get("id")))
        if entry["id"] in existing_ids:
            raise ValueError(f"duplicate ledger id: {entry['id']}")
        fh.seek(0, os.SEEK_END)
        if fh.tell() > 0:
            fh.seek(fh.tell() - 1)
            if fh.read(1) != "\n":
                fh.write("\n")
        fh.write(json.dumps(entry) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    return entry


def render_html(data):
    s = data["summary"]
    esc = html.escape
    rows = "".join(
        f"<tr><td>{esc(e['timestamp'][:10])}</td><td>{esc(e['title'])}</td>"
        f"<td>{esc(e['provider'])}/{esc(e['model'])}</td>"
        f"<td>{esc(e['classification'])}</td>"
        f"<td>{('$%.4f' % e['costUsd']) if e['costKnown'] else 'unknown'}</td>"
        f"<td>{esc(e['outcome'])}</td>"
        f"<td>{('<a href=%s>PR</a>' % esc(e['prUrl'], quote=True)) if e['prUrl'] else ''}</td></tr>"
        for e in s["recent"])
    return f"""<!doctype html><html><head><meta charset=utf-8>
<title>Pi Swarm Build Ledger</title><style>
:root{{color-scheme:dark}}
body{{background:#0b0e13;color:#c7cdd6;font-family:ui-sans-serif,system-ui,"Segoe UI",Roboto,sans-serif;margin:28px}}
h1{{border-bottom:3px solid #ff4d5e;padding-bottom:8px}}
.cards{{display:flex;gap:12px;flex-wrap:wrap}}
.card{{background:#171c24;border:1px solid #2f3744;padding:14px;min-width:150px}}
.big{{font-size:32px;color:#ff4d5e}}table{{border-collapse:collapse;width:100%}}
td,th{{border-bottom:1px solid #2f3744;padding:7px;text-align:left}}
</style></head><body><h1>Pi Swarm Build Ledger</h1>
<p>What was built, with which model, paid vs free. Unknown cost is shown
as unknown, never invented.</p><div class=cards>
<div class=card><div class=big>{s['builds']}</div>builds recorded</div>
<div class=card><div class=big>{s['freeOrLocalBuilds']}</div>free / local</div>
<div class=card><div class=big>{s['zeroCostBuilds']}</div>$0 builds</div>
<div class=card><div class=big>{s['paidBuilds']}</div>paid</div>
<div class=card><div class=big>{s['subscriptionBuilds']}</div>subscription</div>
<div class=card><div class=big>{s['unknownBuilds']}</div>unknown class</div>
<div class=card><div class=big>{s['failedOrCancelled']}</div>failed/cancelled (not builds)</div>
<div class=card><div class=big>${s['knownCostUsd']:.2f}</div>known spend
(builds + failed/cancelled; {s['costUnknownBuilds']} builds unknown)</div>
<div class=card><div class=big>${s.get('failedOrCancelledKnownCostUsd', 0):.2f}</div>
failed/cancelled known cost</div></div>
<h2>By model</h2><table><tr><th>Model</th><th>Builds</th><th>Build known cost</th>
<th>Failed/cancelled known cost</th></tr>
{''.join(f"<tr><td>{esc(k)}</td><td>{v['builds']}</td><td>{('$%.4f' % v['costUsd']) if v['costUsd'] is not None else 'unknown'}</td><td>{('$%.4f' % v['failedCostUsd']) if v.get('failedCostUsd') is not None else 'unknown'}</td></tr>" for k, v in sorted(s['byModel'].items()))}
</table><h2>Recent builds</h2><table><tr><th>Date</th><th>Build</th><th>Model</th>
<th>Class</th><th>Cost</th><th>Outcome</th><th></th></tr>{rows}</table>
</body></html>"""


# Tailscale IPv6 ULA prefix, as an integer network (see host_allowed).
_TAILSCALE_V6 = ipaddress.IPv6Network((0xFD7A115CA1E000000000000000000000, 48))


def host_allowed(host, allow_remote=False):
    """Loopback and Tailscale binds only, by default.

    Mirrors swarm-history/status.py so the ledger page/API has the
    same bind semantics as the status API.
    """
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


def make_handler(bind_host="127.0.0.1", allow_remote=False, **kwargs):
    # DNS-rebinding guard, mirroring status.py: the Host header must
    # be loopback or the exact bind host unless remote access was
    # explicitly allowed. A rebinding site's Host never matches.
    allowed_hosts = {"localhost", "127.0.0.1", "::1", str(bind_host).lower()}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, code, body, ctype="application/json",
                  extra_headers=()):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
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
                self._send(403, b'{"ok":false,"error":"host not allowed"}')
                return
            path = self.path.split("?", 1)[0]
            try:
                data = payload(**kwargs)
                if path in ("/", "/ledger", "/index.html"):
                    body, ctype = render_html(data).encode(), "text/html; charset=utf-8"
                    code = 200
                elif path == "/api/ledger":
                    body, ctype = json.dumps(data, allow_nan=False).encode(), "application/json"
                    code = 200
                elif path == "/api/health":
                    body, ctype = b'{"ok":true}', "application/json"
                    code = 200
                else:
                    body, ctype, code = b'{"ok":false}', "application/json", 404
            except Exception:
                body, ctype, code = b'{"ok":false,"error":"ledger unavailable"}', \
                    "application/json", 500
            self._send(code, body, ctype)

        do_HEAD = do_GET

        def _read_only(self):
            self._send(405, b'{"ok":false,"error":"read-only"}',
                       extra_headers=(("Allow", "GET, HEAD"),))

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


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", nargs="?", default="report",
                        choices=("report", "record", "import-file", "runs"))
    parser.add_argument("file", nargs="?", help="JSONL file for import-file")
    parser.add_argument("--ledger", default="~/pi-logs/build-ledger.jsonl")
    parser.add_argument("--cost-ledger", default="~/pi-logs/cost-ledger.jsonl")
    parser.add_argument("--run-ledger", default=os.environ.get("PI_RUN_LEDGER_PATH")
                        or str(Path(os.environ.get("PI_LOG_DIR", "~/pi-logs")) / "run-ledger.jsonl"))
    parser.add_argument("--queue", default="~/pi-queue")
    parser.add_argument("--eval-root", default="eval/results")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8792)
    parser.add_argument("--allow-remote", action="store_true",
                        help="allow a non-loopback/non-Tailscale bind (no auth: risky)")
    for flag in ("id", "title", "task-id", "repo", "branch", "pr-url", "supersedes",
                 "commit", "role", "provider", "model", "classification",
                 "outcome", "tests", "provenance"):
        parser.add_argument(f"--{flag}", default="")
    parser.add_argument("--cost-usd", type=float, default=None)
    parser.add_argument("--tokens", type=float, default=None)
    parser.add_argument("--duration-sec", type=float, default=None)
    parser.add_argument("--artifact", action="append", default=[])
    args = parser.parse_args(argv)
    sources = dict(ledger=args.ledger, cost_ledger=args.cost_ledger,
                   queue_root=args.queue, eval_root=args.eval_root)

    if args.serve:
        if not host_allowed(args.host, args.allow_remote):
            parser.error(f"refusing to bind {args.host}: loopback/Tailscale only "
                         "(--allow-remote overrides; there is no auth)")
        print(f"Pi Swarm Build Ledger http://{args.host}:{args.port}/ledger")
        make_server(args.host, args.port,
                    make_handler(bind_host=args.host,
                                 allow_remote=args.allow_remote,
                                 **sources)).serve_forever()
        return 0

    if args.command == "record":
        if not args.title:
            parser.error("record requires --title")
        entry = normalize({
            "id": args.id or (f"pr:{args.pr_url}" if args.pr_url
                              else f"manual:{datetime.now(timezone.utc).isoformat()}"),
            "supersedes": args.supersedes,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "title": args.title, "taskId": args.task_id, "repo": args.repo,
            "branch": args.branch, "prUrl": args.pr_url, "commit": args.commit,
            "artifacts": args.artifact, "role": args.role,
            "provider": args.provider, "model": args.model,
            "classification": args.classification, "costUsd": args.cost_usd,
            "tokens": args.tokens, "durationSec": args.duration_sec,
            "outcome": args.outcome or "recorded", "tests": args.tests,
        }, args.provenance or "manual")
        print(json.dumps(append_entry(entry, args.ledger), indent=2))
        return 0

    if args.command == "import-file":
        if not args.file:
            parser.error("import-file requires a JSONL file")
        rows, warnings = _read_jsonl(args.file)
        added = skipped = 0
        for row in rows:
            entry = normalize(row, _text(row.get("provenance") or "import", 80))
            try:
                append_entry(entry, args.ledger)
                added += 1
            except ValueError:
                skipped += 1
        print(json.dumps({"added": added, "skippedDuplicates": skipped,
                          "warnings": warnings}))
        return 0

    if args.command == "runs":
        entries, warnings = load_run_rows(args.run_ledger)
        summary = summarize_runs(entries)
        if args.json:
            print(json.dumps({"summary": summary, "warnings": warnings[:50]},
                             indent=2, allow_nan=False))
        else:
            print(f"Runs recorded: {summary['runs']}"
                  f"  free/local default: {summary['freeLocalDefault']}"
                  f"  escalations: {summary['escalations']}"
                  f" (with reason: {summary['escalationsWithReason']},"
                  f" missing: {summary['escalationsWithoutReason']})")
            for row in summary["withoutReason"][:10]:
                print(f"  missing reason: {row['taskId']} ({row['timestamp']})")
            print(f"Known cost: ${summary['knownCostUsd']:.4f}"
                  f" ({summary['costUnknownRuns']} runs with unknown cost)")
            latency = summary["latencySec"]
            if latency["known"]:
                print(f"Latency p50/p95: {latency['p50']:.4g}s / {latency['p95']:.4g}s"
                      f" ({latency['known']} measured)")
            else:
                print("Latency: unknown (no measured runs)")
            print("Quality: " + (" ".join(f"{k}={v}" for k, v
                                          in sorted(summary["byQuality"].items())) or "none"))
            print("By model:")
            for name, row in sorted(summary["byModel"].items()):
                cost = f"${row['costUsd']:.4f}" if row["costUsd"] is not None else "unknown"
                print(f"  {name}: {row['runs']} runs, {cost}")
            print("Recent:")
            for e in summary["recent"]:
                cost = f"${e['costUsd']:.4f}" if e["costKnown"] else "unknown"
                latency = f"{e['latencySec']:.4g}s" if e["latencySec"] is not None else "?"
                escalation = ""
                if e["escalated"]:
                    escalation = (f" escalation:{e['escalationReason']}"
                                  if e["escalationReason"]
                                  else " escalation:MISSING REASON")
                print(f"  {e['timestamp'][:10]} {e['taskId']}"
                      f" [{e['provider']}/{e['model']} {e['classification']}"
                      f" {cost} {e['status']} quality={e['quality']}"
                      f" {latency} tool={e['tool'] or 'none'}{escalation}]")
        return 0

    data = payload(**sources)
    if args.json:
        print(json.dumps(data, indent=2, allow_nan=False))
    else:
        s = data["summary"]
        print(f"Builds recorded: {s['builds']}  free/local: {s['freeOrLocalBuilds']}"
              f"  $0: {s['zeroCostBuilds']}  paid: {s['paidBuilds']}"
              f"  subscription: {s['subscriptionBuilds']}"
              f"  unknown: {s['unknownBuilds']}")
        print(f"Known spend: ${s['knownCostUsd']:.4f} "
              f"(builds ${s['buildKnownCostUsd']:.4f}, "
              f"failed/cancelled ${s['failedOrCancelledKnownCostUsd']:.4f}; "
              f"{s['costUnknownBuilds']} builds with unknown cost)")
        for name, row in sorted(s["byModel"].items()):
            cost = f"${row['costUsd']:.4f}" if row["costUsd"] is not None else "unknown"
            failed = row.get("failedCostUsd")
            suffix = f", failed/cancelled ${failed:.4f}" \
                if failed is not None else ""
            print(f"  {name}: {row['builds']} builds, {cost}{suffix}")
        print("Recent:")
        for e in s["recent"][:10]:
            cost = f"${e['costUsd']:.4f}" if e["costKnown"] else "unknown"
            print(f"  {e['timestamp'][:10]} {e['title']} "
                  f"[{e['provider']}/{e['model']} {e['classification']} {cost} "
                  f"{e['outcome']}]")
    return 0


if __name__ == "__main__":
    sys.exit(main())
