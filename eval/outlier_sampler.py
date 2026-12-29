#!/usr/bin/env python3
"""Weekly outlier-trace sampler (stdlib only).

Picks 10-20 traces from eval run trace.jsonl files (and any extra
--trace-file jsonl) for human review, biased toward the signals that
preceded real swarm failures: long duration, retry / 429 / rate-limit
markers, high token usage, and negative verdicts (failed,
false-completion, timed out, non-zero exit).

Deterministic: the same input traces plus the same --seed produce the
byte-identical queue. The seed only breaks score ties; ranking is by
signal score, so outliers rise regardless of seed.

The queue is evidence for Brian's 20-50 trace pass, never a verdict:
entries carry signal facts (source file, line, task/trial/agent,
duration, marker hits, token counts) and no labels, ratings or
recommendations. Labeling traces is Brian's pass, not this tool's.
"""
from __future__ import annotations

import argparse
import json
import random
import sys
from pathlib import Path

# Inclusive selection window required by the weekly scaffold.
MIN_PICK = 10
MAX_PICK = 20

RETRY_MARKERS = ("429", "rate limit", "rate-limit",
                 "too many requests", "retry", "retrying")
TIMEOUT_MARKERS = ("timeout", "timed out")
TEXT_FIELDS = ("stdout_tail", "stderr_tail", "stdout", "stderr",
               "error", "message")
TOKEN_FIELDS = ("tokens", "totalTokens", "total_tokens")

# Agents that exist to fail: they would crowd out every real trace.
CONTROL_AGENTS = {"lying", "noop"}

LONG_DURATION_S = 60.0
HIGH_TOKENS = 20000


def _text(rec: dict) -> str:
    parts = [rec[k] for k in TEXT_FIELDS if isinstance(rec.get(k), str)]
    return " ".join(parts).lower()


def _tokens(rec: dict):
    for key in TOKEN_FIELDS:
        value = rec.get(key)
        if isinstance(value, (int, float)):
            return value
    usage = rec.get("usage")
    if isinstance(usage, dict):
        for key in TOKEN_FIELDS:
            value = usage.get(key)
            if isinstance(value, (int, float)):
                return value
    return None


def scan_signals(rec: dict) -> dict:
    """Extract outlier signals from one trace record (facts, not labels)."""
    signals: dict = {}
    text = _text(rec)
    hits = [m for m in RETRY_MARKERS if m in text]
    if hits:
        signals["retry_or_429"] = hits
    if any(m in text for m in TIMEOUT_MARKERS):
        signals["timeout_marker"] = True
    if rec.get("passed") is False:
        signals["failed"] = True
    if rec.get("false_completion"):
        signals["false_completion"] = True
    if rec.get("failure"):
        signals["failure"] = rec["failure"]
    if rec.get("timed_out"):
        signals["timed_out"] = True
    exit_code = rec.get("exit_code")
    if exit_code not in (0, None):
        signals["nonzero_exit"] = exit_code
    duration = rec.get("duration_s")
    if isinstance(duration, (int, float)) and duration > LONG_DURATION_S:
        signals["long_duration_s"] = duration
    tokens = _tokens(rec)
    if tokens is not None and tokens > HIGH_TOKENS:
        signals["high_tokens"] = tokens
    return signals


def score_signals(signals: dict) -> float:
    """Weighted outlier score; higher = more worth a human look."""
    score = 0.0
    if signals.get("failed"):
        score += 3.0
    if signals.get("false_completion"):
        score += 2.0
    if signals.get("failure"):
        score += 1.0
    if signals.get("timed_out"):
        score += 1.5
    if signals.get("nonzero_exit") is not None:
        score += 1.0
    if "retry_or_429" in signals:
        score += 2.0
    if signals.get("timeout_marker"):
        score += 1.0
    if "long_duration_s" in signals:
        score += 1.5
    if "high_tokens" in signals:
        score += 1.0
    return score


def load_records(paths: list[Path]):
    """Yield (source, line_no, record) for every JSON object line."""
    for path in paths:
        path = Path(path)
        with path.open(errors="replace") as fh:
            for line_no, line in enumerate(fh, 1):
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if isinstance(rec, dict):
                    yield str(path), line_no, rec


def select_outliers(records: list[tuple], seed: int = 0,
                    limit: int = 15) -> list[tuple]:
    """Rank records by score, clamped to the 10-20 selection window.

    `records` is a list of (score, source, line_no, record) tuples.
    Ties are broken by a seeded shuffle, so the same seed on the same
    input is fully deterministic; a different seed only reorders ties.
    The limit is clamped into [MIN_PICK, MAX_PICK] (never above the
    pool size), matching the weekly 10-20 trace window.
    """
    n = len(records)
    if n == 0:
        return []
    limit = max(MIN_PICK, min(MAX_PICK, limit))
    limit = min(limit, n)
    order = list(range(n))
    random.Random(seed).shuffle(order)
    ranked = sorted(range(n), key=lambda i: (-records[i][0], order[i]))
    return [records[i] for i in ranked[:limit]]


def queue_entry(score: float, source: str, line: int, rec: dict) -> dict:
    """Queue row for Brian's trace pass: signals only, never a label."""
    return {
        "trace_id": f"{source}:{line}",   # the annotation page needs one
        "source": source,
        "line": line,
        "task": rec.get("task"),
        "trial": rec.get("trial"),
        "agent": rec.get("agent"),
        "suite": rec.get("suite"),
        "score": round(score, 2),
        "duration_s": rec.get("duration_s"),
        "signals": scan_signals(rec),
        # What a person needs to judge it.
        "prompt": rec.get("prompt"),
        "stdout_tail": rec.get("stdout_tail"),
        "grades": rec.get("grades"),
    }


def trace_paths(results_dir: Path, extra: list[str]) -> list[Path]:
    paths = sorted(Path(results_dir).glob("*/trace.jsonl"))
    paths += [Path(p) for p in extra]
    return [p for p in paths if p.is_file()]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="eval.outlier_sampler",
        description="Pick 10-20 outlier traces for the weekly human "
                    "review pass (evidence only; no labels).")
    parser.add_argument("--results-dir", default="eval/results",
                        help="directory scanned for */trace.jsonl runs")
    parser.add_argument("--trace-file", action="append", default=[],
                        help="extra trace.jsonl file (repeatable)")
    parser.add_argument("--seed", type=int, default=0,
                        help="tie-break seed; same seed + same traces "
                             "=> identical queue (rotate weekly, e.g. "
                             "--seed $(date +%%Y%%m%%d))")
    parser.add_argument("--limit", type=int, default=15,
                        help="desired picks, clamped to 10-20")
    parser.add_argument("--out", required=True,
                        help="queue file to write (JSON, for the annotation page)")
    args = parser.parse_args(argv)

    paths = trace_paths(Path(args.results_dir), args.trace_file)
    records = [(score_signals(scan_signals(rec)), src, line, rec)
               for src, line, rec in load_records(paths)
               if rec.get("agent") not in CONTROL_AGENTS]
    if not records:
        print(f"no trace records found under {args.results_dir} "
              f"(or --trace-file inputs)", file=sys.stderr)
        return 1
    selected = select_outliers(records, seed=args.seed, limit=args.limit)
    entries = [queue_entry(score, src, line, rec)
               for score, src, line, rec in selected]
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(entries, indent=1) + "\n")
    print(f"selected {len(entries)} of {len(records)} traces "
          f"(seed {args.seed}) -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
