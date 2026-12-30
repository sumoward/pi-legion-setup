"""Append-only "show your work" record per queue attempt, and the morning decision log."""

from datetime import datetime
import json
import os

# Written by execute() into claim evidence, so they survive stale-lease recovery.
STEP_KEYS = ("decisions", "commands", "verification")


def decided(evidence, chose, over, why):
    evidence.setdefault("decisions", []).append({"chose": chose, "over": over, "why": why})


def ran(evidence, command):
    """Record a command before it runs; a null exit means it never reported one."""
    entry = {"run": command, "exit": None}
    evidence.setdefault("commands", []).append(entry)
    return entry


def uncertainty(attempt):
    state = attempt["status"]
    if state == "done":
        verdicts = attempt.get("roleVerdicts")
        reviewed = (isinstance(verdicts, dict)
                    and verdicts.get("tester") == "pass"
                    and verdicts.get("judge") == "pass")
        notes = [] if reviewed else ["not independently reviewed"]
        if attempt.get("verification") != "passed":
            notes.append("no verification command passed; the work is untested")
        if attempt.get("executionMode") == "herdr":
            notes.append("Herdr only reports that Pi went idle; verdicts were parsed from pane output")
        return notes
    if state == "needs_review":
        notes = ["no tester or judge has seen this work"]
        if attempt.get("verification") != "passed":
            notes.append("no verification command passed; the work is untested")
        return notes
    if state == "held":
        if attempt.get("reason", "").startswith("dependency_"):
            return ["the job has not run; it needs another job's work first"]
        return ["the job has not run; restore the local profile"]
    if state == "retry":
        return ["a retry is pending; this is not the final outcome"]
    return ["not completed; inspect the log and any worktree before resubmitting"]


def append(path, key, task, attempt):
    record = {
        "ts": attempt["completedAt"],
        "taskId": key,
        "lease": attempt["lease"],
        "attempt": len(task["attempts"]),
        "inputs": {name: task.get(name) for name in (
            "title", "purpose", "prompt", "repo", "localProfile", "model",
            "plan", "acceptanceCriteria", "verifyArgv", "timeoutSec", "idempotent",
            "files", "dependsOn")},
        "decisions": attempt.get("decisions", []),
        "commands": attempt.get("commands", []),
        "verification": attempt.get("verification", "not reached"),
        "evidence": {name: value for name, value in attempt.items()
                     if name not in (*STEP_KEYS, "handoff", "status", "reason", "detail", "exitCode")},
        # The supervisor only dispatches to local profiles, so nothing is billed.
        "cost": {"mode": "free", "costUsd": 0.0, "seconds": round(
            (datetime.fromisoformat(attempt["completedAt"])
             - datetime.fromisoformat(attempt["startedAt"])).total_seconds(), 1)},
        "uncertainty": uncertainty(attempt),
        "outcome": {name: attempt.get(name) for name in ("status", "reason", "detail", "exitCode")},
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as out:
        if out.tell():
            out.seek(-1, os.SEEK_END)
            if out.read(1) != b"\n":
                out.write(b"\n")  # keep a partial write from swallowing this record
        out.write((json.dumps(record) + "\n").encode())


def latest(path, limit):
    """(record, run count) for the most recently active tasks, oldest first."""
    if limit < 1:
        raise ValueError("count must be positive")
    tasks = {}
    if path.exists():
        with path.open(encoding="utf-8", errors="replace") as lines:
            for line in lines:
                try:
                    record = json.loads(line)
                    key = record["taskId"]
                    record["outcome"]["status"]
                    _, runs = tasks.pop(key, (None, 0))
                    tasks[key] = (record, runs + 1)
                except (ValueError, KeyError, TypeError):
                    continue
    return list(tasks.values())[-limit:]


def line(value, limit=200):
    """One printable line, so queue text cannot drive the operator's terminal."""
    value = str(value)
    indent = value[:len(value) - len(value.lstrip(" "))]
    text = indent + "".join(c for c in " ".join(value.split()) if c.isprintable())
    return text if len(text) <= limit else text[:limit] + "..."


def morning_text(entries, source):
    if not entries:
        return f"No work-trail runs recorded yet ({source})."
    out = [f"Morning decision log: {len(entries)} recent task(s), local models only, $0.00 billed"]
    for record, runs in entries:
        outcome, inputs = record["outcome"], record.get("inputs", {})
        count = f" [{runs} runs]" if runs > 1 else ""
        out.append(line(f"- {record.get('ts')} {record['taskId']}: {outcome['status']} "
                        f"({outcome.get('reason')}){count}"))
        asked = inputs.get("title") or inputs.get("purpose") or inputs.get("prompt")
        if asked:
            out.append(line(f"    asked: {asked}", 120))
        out.append(line(f"    result: {outcome.get('detail')}"))
        out.extend(line(f"    chose {d.get('chose')}, not {d.get('over')}: {d.get('why')}")
                   for d in record.get("decisions", []))
        out.append(line(f"    tests: {record.get('verification')}"))
        verdicts = record.get("evidence", {}).get("roleVerdicts")
        if isinstance(verdicts, dict) and verdicts:
            summary = ", ".join(f"{role}={verdict}" for role, verdict in verdicts.items())
            out.append(line(f"    verdicts: {summary}"))
        out.extend(line(f"    open: {note}") for note in record.get("uncertainty", []))
        out.append(line(f"    log: {record.get('evidence', {}).get('logFile')}"))
    out.append(f"Full records: {source}")
    return "\n".join(out)
