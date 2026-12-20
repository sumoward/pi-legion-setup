#!/usr/bin/env python3
"""Build/model ledger: what the swarm built, with which model, at what cost.

Existing sources are reused, not duplicated:

- ``~/pi-logs/cost-ledger.jsonl`` — turn-level provider/model/tokens/cost
  written by the Pi extension and the queue supervisor. Grouped here by
  task + role + provider + model into build entries.
- ``~/pi-queue/{done,failed,...}/*.json`` — dispatch outcomes, local
  profile, handoffs, PR links.
- ``eval/results/*/results.json`` — eval agent, pass counts, cost.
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
    python3 swarm-history/build_ledger.py --serve   # ledger page :8792
"""
import argparse
import html
import ipaddress
import json
import math
import os
import re
import sys
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SCHEMA_VERSION = 1
CLASSIFICATIONS = ("free", "local", "subscription", "paid", "unknown")
MAX_FILE_BYTES = 8 * 1024 * 1024
MAX_ROWS = 20000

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
        "timestamp": _ts(raw.get("timestamp") or raw.get("ts") or raw.get("at")
                         or raw.get("createdAt") or raw.get("created_at")),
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


def import_cost_ledger(path="~/pi-logs/cost-ledger.jsonl"):
    """Group turn-level cost rows into per-task build entries."""
    rows, warnings = _read_jsonl(path)
    groups, completions = {}, {}
    for row in rows:
        task = str(row.get("taskId") or row.get("task_id") or "local")
        if str(row.get("role") or "").lower() == "supervisor":
            completions[task] = row
            if not (row.get("provider") or row.get("model")
                    or row.get("costUsd") is not None or row.get("cost") is not None):
                continue  # pure completion marker, no contribution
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
        done = completions.get(group["taskId"])
        if done:
            group["outcome"] = _text(done.get("status") or "done", 60)
        entries.append(normalize(group, "cost-ledger"))
    return [e for e in entries if e], warnings


def import_queue(queue_root="~/pi-queue"):
    """Dispatch outcomes from queue receipts (done/failed/cancelled)."""
    root = Path(os.path.expanduser(str(queue_root)))
    entries, warnings = [], []
    for state in ("done", "failed", "cancelled"):
        for path in sorted((root / state).glob("*.json"))[:500]:
            if path.is_symlink() or not path.is_file() \
                    or path.stat().st_size > MAX_FILE_BYTES:
                warnings.append(f"queue/{state}/{path.name}: skipped")
                continue
            try:
                data = json.loads(path.read_text(errors="replace"))
            except ValueError:
                warnings.append(f"queue/{state}/{path.name}: malformed")
                continue
            if not isinstance(data, dict):
                continue
            attempts = data.get("attempts") if isinstance(data.get("attempts"), list) else []
            last = attempts[-1] if attempts and isinstance(attempts[-1], dict) else {}
            result = data.get("result") if isinstance(data.get("result"), dict) else {}
            profile = str(data.get("localProfile") or "")
            entries.append(normalize({
                "id": f"queue:{data.get('id') or path.stem}",
                "taskId": data.get("id") or path.stem,
                "title": data.get("title") or path.stem,
                "timestamp": result.get("at") or data.get("updatedAt"),
                "repo": data.get("repo"), "branch": data.get("branch"),
                "prUrl": data.get("prUrl"),
                "role": (last.get("handoff") or {}).get("owner", "")
                if isinstance(last.get("handoff"), dict) else "",
                "provider": profile, "model": "",
                "classification": "local" if profile in ("basalt", "ollama") else "",
                # Cost is never inferred from the profile: earlier
                # attempts or paid lanes may have spent money. The
                # cost ledger is the $0 evidence.
                "costUsd": None,
                "outcome": state,
                "tests": last.get("reason", ""),
            }, "queue"))
    return [e for e in entries if e], warnings


def import_eval(eval_root="eval/results"):
    root = Path(os.path.expanduser(str(eval_root)))
    entries, warnings = [], []
    if not root.is_dir():
        return entries, warnings
    for path in sorted(root.glob("*/results.json"))[:200]:
        if path.is_symlink() or not path.is_file() \
                or path.stat().st_size > MAX_FILE_BYTES:
            continue
        try:
            data = json.loads(path.read_text(errors="replace"))
        except ValueError:
            warnings.append(f"eval/{path.parent.name}: malformed")
            continue
        if not isinstance(data, dict):
            continue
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
    # (outcome/PR): merge into the cost entry instead of double-counting.
    cost_by_task = {e["taskId"]: e for e in imported
                    if e["provenance"] == "cost-ledger" and e["taskId"]}
    merged = []
    for entry in imported:
        if entry["provenance"] == "queue" and entry["taskId"] in cost_by_task:
            target = cost_by_task[entry["taskId"]]
            for field in ("prUrl", "branch", "repo"):
                if entry[field] and not target[field]:
                    target[field] = entry[field]
            if target["outcome"] == "unknown":
                target["outcome"] = entry["outcome"]
            if target["title"] == target["taskId"]:
                target["title"] = entry["title"]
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


NON_BUILD_OUTCOMES = ("failed", "cancelled", "rejected")


def summarize(entries):
    # Headline builds are completed/ongoing work; failed/cancelled
    # attempts and eval runs are reported separately, not as builds.
    builds = [e for e in entries
              if e["outcome"] not in NON_BUILD_OUTCOMES
              and e["provenance"] != "eval"]
    by_class = {c: 0 for c in CLASSIFICATIONS}
    by_provider, by_model = {}, {}
    known_cost = 0.0
    zero_cost = 0
    for e in builds:
        by_class[e["classification"]] += 1
        for table, key in ((by_provider, e["provider"] or "unknown"),
                           (by_model, f"{e['provider']}/{e['model']}".strip("/")
                            or "unknown")):
            row = table.setdefault(key, {"builds": 0, "costUsd": None})
            row["builds"] += 1
            if e["costKnown"]:
                row["costUsd"] = (row["costUsd"] or 0.0) + e["costUsd"]
        if e["costKnown"]:
            known_cost += e["costUsd"]
            if e["costUsd"] == 0:
                zero_cost += 1
    free_like = by_class["free"] + by_class["local"]
    return {
        "builds": len(builds),
        "entries": len(entries),
        "failedOrCancelled": sum(1 for e in entries
                                 if e["outcome"] in NON_BUILD_OUTCOMES),
        "evalRuns": sum(1 for e in entries if e["provenance"] == "eval"),
        "uniqueTasks": len({e["taskId"] for e in builds if e["taskId"]}),
        "byClassification": by_class,
        "freeOrLocalBuilds": free_like,
        "paidBuilds": by_class["paid"],
        "subscriptionBuilds": by_class["subscription"],
        "unknownBuilds": by_class["unknown"],
        "zeroCostBuilds": zero_cost,
        "knownCostUsd": round(known_cost, 6),
        "costUnknownBuilds": sum(1 for e in builds if not e["costKnown"]),
        "byProvider": by_provider,
        "byModel": by_model,
        "recent": entries[:20],
    }


def payload(**kwargs):
    entries, warnings = load_entries(**kwargs)
    return {"schemaVersion": SCHEMA_VERSION,
            "generatedAt": datetime.now(timezone.utc).isoformat(),
            "summary": summarize(entries), "entries": entries[:200],
            "warnings": warnings[:50]}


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
body{{background:#fff1e5;color:#33302e;font-family:Georgia,serif;margin:28px}}
h1{{border-bottom:3px solid #990f3d;padding-bottom:8px}}
.cards{{display:flex;gap:12px;flex-wrap:wrap}}
.card{{background:#fff8f0;border:1px solid #ccc;padding:14px;min-width:150px}}
.big{{font-size:32px;color:#990f3d}}table{{border-collapse:collapse;width:100%}}
td,th{{border-bottom:1px solid #ddd;padding:7px;text-align:left}}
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
<div class=card><div class=big>${s['knownCostUsd']:.2f}</div>known cost
({s['costUnknownBuilds']} unknown)</div></div>
<h2>By model</h2><table><tr><th>Model</th><th>Builds</th><th>Known cost</th></tr>
{''.join(f"<tr><td>{esc(k)}</td><td>{v['builds']}</td><td>{('$%.4f' % v['costUsd']) if v['costUsd'] is not None else 'unknown'}</td></tr>" for k, v in sorted(s['byModel'].items()))}
</table><h2>Recent builds</h2><table><tr><th>Date</th><th>Build</th><th>Model</th>
<th>Class</th><th>Cost</th><th>Outcome</th><th></th></tr>{rows}</table>
</body></html>"""


def make_handler(**kwargs):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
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
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        do_HEAD = do_GET

        def _read_only(self):
            body = b'{"ok":false,"error":"read-only"}'
            self.send_response(405)
            self.send_header("Allow", "GET, HEAD")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_POST = do_PUT = do_PATCH = do_DELETE = _read_only
        do_OPTIONS = do_TRACE = do_CONNECT = _read_only

    return Handler


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", nargs="?", default="report",
                        choices=("report", "record", "import-file"))
    parser.add_argument("file", nargs="?", help="JSONL file for import-file")
    parser.add_argument("--ledger", default="~/pi-logs/build-ledger.jsonl")
    parser.add_argument("--cost-ledger", default="~/pi-logs/cost-ledger.jsonl")
    parser.add_argument("--queue", default="~/pi-queue")
    parser.add_argument("--eval-root", default="eval/results")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8792)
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
        try:
            addr = ipaddress.ip_address(args.host)
            bind_ok = addr.is_loopback or (
                isinstance(addr, ipaddress.IPv4Address)
                and addr in ipaddress.IPv4Network((0x64400000, 10)))
        except ValueError:
            bind_ok = args.host == "localhost"
        if not bind_ok:
            parser.error("refusing non-loopback/non-Tailscale bind (no auth)")
        print(f"Pi Swarm Build Ledger http://{args.host}:{args.port}/ledger")
        ThreadingHTTPServer((args.host, args.port), make_handler(**sources)).serve_forever()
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

    data = payload(**sources)
    if args.json:
        print(json.dumps(data, indent=2, allow_nan=False))
    else:
        s = data["summary"]
        print(f"Builds recorded: {s['builds']}  free/local: {s['freeOrLocalBuilds']}"
              f"  $0: {s['zeroCostBuilds']}  paid: {s['paidBuilds']}"
              f"  subscription: {s['subscriptionBuilds']}"
              f"  unknown: {s['unknownBuilds']}")
        print(f"Known cost: ${s['knownCostUsd']:.4f} "
              f"({s['costUnknownBuilds']} builds with unknown cost)")
        for name, row in sorted(s["byModel"].items()):
            cost = f"${row['costUsd']:.4f}" if row["costUsd"] is not None else "unknown"
            print(f"  {name}: {row['builds']} builds, {cost}")
        print("Recent:")
        for e in s["recent"][:10]:
            cost = f"${e['costUsd']:.4f}" if e["costKnown"] else "unknown"
            print(f"  {e['timestamp'][:10]} {e['title']} "
                  f"[{e['provider']}/{e['model']} {e['classification']} {cost} "
                  f"{e['outcome']}]")
    return 0


if __name__ == "__main__":
    sys.exit(main())
