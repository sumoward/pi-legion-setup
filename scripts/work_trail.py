"""Per-run 'show me your work' trail for swarm job runs.

The queue supervisor appends one JSON record per run to
``~/pi-logs/work-trail.jsonl`` (override with ``PI_WORK_TRAIL_PATH``).
Each record captures the inputs, decisions taken, alternatives
considered, commands and tests run, evidence, cost and remaining
uncertainty, so the operator can audit every run from one append-only
file. The trail never mutates the queue; it is written once per run at
completion and read back by the morning sample.

    python3 scripts/work_trail.py morning [COUNT]   # short decision-log sample
"""
import json
import os
from datetime import datetime, timezone
from pathlib import Path
import sys

TRAIL_VERSION = 1
MAX_PROMPT_CHARS = 2000
MORNING_DECISIONS = 2
MORNING_NOTES = 2


def now():
    return datetime.now(timezone.utc).isoformat()


def default_path():
    return Path(os.environ.get("PI_WORK_TRAIL_PATH", Path.home() / "pi-logs" / "work-trail.jsonl"))


def _text(value, limit=MAX_PROMPT_CHARS):
    text = " ".join(str(value).split()) if value else ""
    return text[:limit] + ("…" if len(text) > limit else "")


def uncertainty(state, reason, evidence):
    """Remaining uncertainty for a finished run, as short operator notes."""
    notes = []
    if state == "done":
        notes.append("build handoff only; independent review and tests still required")
    elif state == "held":
        notes.append("profile readiness must be restored before resubmission; backend was not switched")
    elif reason == "role_stopped":
        notes.append("role ceiling or no progress; inspect worktree and log before continuing")
    elif reason == "ambiguous_side_effect":
        notes.append("side effect is unclear; lead review required")
    elif reason == "transient_transport":
        notes.append("no model request was delivered; transport failure stays unresolved until a retry succeeds")
    elif state == "cancelled":
        notes.append("operator cancelled; verify worktree and log state before resubmission")
    if not (evidence.get("provider") and evidence.get("model")):
        notes.append("no model ran; the $0 cost reflects absent calls, not a measured spend")
    return notes


def build_record(task, key, token, evidence, outcome, trail):
    """Assemble the audit record for one completed run.

    ``outcome`` is the supervisor's ``(state, reason, detail, exit_code)``
    tuple; ``trail`` collects the commands, decisions and alternatives
    the supervisor observed while the run executed.
    """
    state, reason, detail, exit_code = outcome
    return {
        "trailVersion": TRAIL_VERSION,
        "ts": now(),
        "taskId": key,
        "lease": token,
        "attempts": len(task.get("attempts", [])),
        "inputs": {
            "prompt": _text(task.get("prompt") or task.get("purpose") or task.get("title") or "Queued task"),
            "repo": task.get("repo"),
            "localProfile": task.get("localProfile"),
            "model": task.get("model"),
            "acceptanceCriteria": task.get("acceptanceCriteria") or [],
            "verifyArgv": task.get("verifyArgv"),
            "timeoutSec": task.get("timeoutSec"),
            "idempotent": task.get("idempotent") is True,
        },
        "decisions": list(trail.get("decisions", [])),
        "alternatives": list(trail.get("alternatives", [])),
        "commands": list(trail.get("commands", [])),
        "evidence": dict(evidence),
        "cost": {"mode": "free", "costUsd": 0.0, "costKnown": True,
                 "provider": evidence.get("provider", ""), "model": evidence.get("model", "")},
        "uncertainty": uncertainty(state, reason, evidence),
        "outcome": {"state": state, "reason": reason, "detail": detail, "exitCode": exit_code},
    }


def append(path, record):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as out:
        out.write(json.dumps(record, ensure_ascii=False) + "\n")
        out.flush()


def latest(path, limit=5):
    """The most recent well-formed trail records, oldest first."""
    if limit < 1:
        raise ValueError("limit must be positive")
    if not path.exists():
        return []
    records = []
    for line in reversed(path.read_text(encoding="utf-8", errors="replace").splitlines()):
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict):
            records.append(record)
            if len(records) >= limit:
                break
    records.reverse()
    return records


def morning_text(records, source=None):
    """A short morning decision-log sample from the most recent runs."""
    if not records:
        return f"No work-trail runs recorded yet{f' ({source})' if source else ''}."
    total = sum(record.get("cost", {}).get("costUsd", 0) or 0 for record in records)
    lines = [f"Morning decision log — {len(records)} recent run(s), ${total:.2f} recorded:"]
    for record in records:
        outcome = record.get("outcome", {})
        detail = outcome.get("detail", "")
        lines.append(f"- {record.get('ts', '?')} {record.get('taskId', '?')}: "
                     f"{outcome.get('state', '?')} ({outcome.get('reason', '?')})"
                     + (f" — {detail}" if detail else ""))
        for decision in record.get("decisions", [])[:MORNING_DECISIONS]:
            lines.append(f"    decision: {decision}")
        for note in record.get("uncertainty", [])[:MORNING_NOTES]:
            if note != detail:
                lines.append(f"    open: {note}")
    return "\n".join(lines)


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if args and args[0] == "morning":
        args = args[1:]
    try:
        count = int(args[0]) if args else 5
        if count < 1:
            raise ValueError
    except (IndexError, ValueError):
        print("usage: work_trail.py morning [COUNT]", file=sys.stderr)
        return 2
    path = default_path()
    print(morning_text(latest(path, count), source=str(path)))
    return 0


if __name__ == "__main__":
    sys.exit(main())