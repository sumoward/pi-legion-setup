"""Redacted Pi Swarm task-attempt capture and offline reporting."""

from __future__ import annotations

import argparse
import http.client
import json
import math
import os
from pathlib import Path
import re
import shutil
import sys
from typing import Iterable

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from benchmarks.basalt.client import validate_loopback_url

SCHEMA_VERSION = "pi-swarm.task-attempt.v1"
PHASES = ("queue_wait_ms", "readiness_ms", "launch_ms", "model_wait_ms", "first_output_ms",
          "tool_time_ms", "settle_ms", "total_ms")
TOKEN_FIELDS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")
OUTCOMES = ("success", "failed", "timeout", "cancelled", "unknown")
SOURCES = ("measured", "estimated", "unknown")
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/+-]{0,127}")
PRIVATE_IDENTIFIER = re.compile(
    r"sk-[A-Za-z0-9]{20,}|ghp_[A-Za-z0-9]{20,}|AIza[0-9A-Za-z_-]{35}|"
    r"AKIA[0-9A-Z]{16}|\b100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}\b"
)


def identifier(value):
    if (isinstance(value, str) and IDENTIFIER.fullmatch(value)
            and "://" not in value and not PRIVATE_IDENTIFIER.search(value)):
        return value
    return None


def _object(value):
    return value if isinstance(value, dict) else {}


def _count(value):
    return value if type(value) is int and value >= 0 else None


def _number(value):
    if type(value) in (float, int) and 0 <= value <= sys.float_info.max:
        return float(value)
    return None


def sanitize_event(record):
    """Project input onto the typed schema; discard all unlisted fields and payloads."""
    if record.get("schema_version", SCHEMA_VERSION) != SCHEMA_VERSION:
        raise ValueError("unsupported task-attempt schema")
    task_id = identifier(record.get("task_id"))
    attempt = _count(record.get("attempt"))
    retries = _count(record.get("retries", 0))
    if task_id is None or not attempt or retries is None:
        raise ValueError("task_id, positive attempt and nonnegative retries are required")
    source = record.get("usage_source")
    outcome = record.get("outcome")
    event = {
        "schema_version": SCHEMA_VERSION,
        "event_id": identifier(record.get("event_id")) or f"{task_id}:{attempt}",
        "task_id": task_id,
        "attempt": attempt,
        "role": identifier(record.get("role")),
        "provider": identifier(record.get("provider")),
        "model": identifier(record.get("model")),
        **{field: _number(record.get(field)) for field in PHASES},
        "tool_calls": _count(record.get("tool_calls")),
        "retries": retries,
        "usage_source": source if source in SOURCES else "unknown",
        **{field: _count(record.get(field)) for field in TOKEN_FIELDS},
        "actual_cost_usd": _number(record.get("actual_cost_usd")),
        "outcome": outcome if outcome in OUTCOMES else "unknown",
    }
    metrics = record.get("basalt_metrics")
    if isinstance(metrics, dict):
        event["basalt_metrics"] = {
            key: _number(metrics.get(key))
            for key in ("queue_wait_ms", "cache_hit_tokens", "draft_acceptance_rate")
        }
    return event


def build_attempt_event(task_id, attempt, **observations):
    return sanitize_event({**observations, "task_id": task_id, "attempt": attempt})


def deduplicate_events(events):
    """Use the latest known observations for each task/attempt; don't erase known values."""
    unique = {}
    field_sources = {}
    dropped = 0
    for raw in events:
        row = sanitize_event(raw)
        key = row["task_id"], row["attempt"]
        sources = field_sources.setdefault(key, {})
        source = SOURCES.index(row["usage_source"])
        if key in unique:
            dropped += 1
            old = unique[key]
            row = {**old, **{k: v for k, v in row.items() if v is not None and v != "unknown"}}
            if "retries" not in raw:
                row["retries"] = old["retries"]
            if "basalt_metrics" in old and "basalt_metrics" in row:
                row["basalt_metrics"] = {
                    **old["basalt_metrics"],
                    **{k: v for k, v in row["basalt_metrics"].items() if v is not None},
                }
        for field in TOKEN_FIELDS:
            if _count(raw.get(field)) is not None:
                if field in sources and sources[field] < source:
                    row[field] = unique[key][field]
                else:
                    sources[field] = source
        if sources:
            row["usage_source"] = SOURCES[min(sources.values())]
        unique[key] = row
    return list(unique.values()), dropped


def _sum_known(values):
    known = [value for value in values if value is not None]
    return sum(known) if known else None


def summarize_attempts(events):
    """Use nearest rank (ceil(p * n)), omitting unknown phase samples."""
    rows, dropped = deduplicate_events(events)
    phases = {}
    for phase in PHASES:
        values = sorted(row[phase] for row in rows if row[phase] is not None)
        phases[phase] = {
            f"p{p}": values[math.ceil(p * len(values) / 100) - 1] if values else None
            for p in (50, 95)
        }
    successes = len({row["task_id"] for row in rows if row["outcome"] == "success"})
    cost = _sum_known(row["actual_cost_usd"] for row in rows)
    kimi = _sum_known(
        2 * (row["input_tokens"] + (row["cache_read_tokens"] or 0) + (row["cache_write_tokens"] or 0))
        + 10 * row["output_tokens"]
        for row in rows if row["input_tokens"] is not None and row["output_tokens"] is not None
    )
    return {
        "total_attempts": len(rows),
        "duplicates_dropped": dropped,
        "successful_tasks": successes,
        "failed_attempts": sum(row["outcome"] in ("failed", "timeout") for row in rows),
        "retried_attempts": sum(row["attempt"] > 1 or row["retries"] > 0 for row in rows),
        **{f"{source}_usage_attempts": sum(row["usage_source"] == source for row in rows) for source in SOURCES},
        "phase_times": phases,
        "actual_cost_usd": cost,
        "attempts_with_known_cost": sum(row["actual_cost_usd"] is not None for row in rows),
        "cost_per_successful_task_usd": cost / successes if successes and cost is not None else None,
        "uncached_kimi_counterfactual_usd": kimi / 1_000_000 if kimi is not None else None,
    }


def check_nvidia_smi_preflight(path_env=None, which_fn=shutil.which):
    path = os.environ.get("PATH", os.defpath) if path_env is None else path_env
    wsl_lib = "/usr/lib/wsl/lib"
    suggested = (path if wsl_lib in path.split(os.pathsep)
                 else os.pathsep.join(filter(None, (wsl_lib, path))))
    resolved = which_fn("nvidia-smi", path=path)
    needed = False
    if not resolved and wsl_lib not in path.split(os.pathsep):
        resolved = which_fn("nvidia-smi", path=wsl_lib)
        needed = bool(resolved)
    return {
        "ok": bool(resolved),
        "resolved_path": resolved,
        "wsl_lib_needed": needed,
        "suggested_path": path if resolved and not needed else suggested,
        "diagnostic": ("Prepend /usr/lib/wsl/lib to PATH before collecting WSL GPU status." if needed
                       else "nvidia-smi found on PATH." if resolved
                       else "nvidia-smi not found on PATH or in /usr/lib/wsl/lib; verify the Windows NVIDIA driver and WSL GPU support."),
    }


_SAMPLE = re.compile(r'^([\w:]+)(?:\{(?:[^"{}]|"(?:[^"\\]|\\.)*")*\})?\s+(\S+)(?:\s|$)')


def parse_basalt_prometheus_metrics(text):
    """Summarize same-name series; a histogram yields a count-weighted mean."""
    samples = {}
    for line in text.splitlines():
        match = _SAMPLE.match(line.strip())
        if not match:
            continue
        name, raw = match.groups()
        try:
            value = _number(float(raw))
        except ValueError:
            continue
        if value is not None:
            samples.setdefault(name, []).append(value)

    return _summarize_basalt_samples(samples)


def _summarize_basalt_samples(samples):
    def counter(*names):
        for name in names:
            for key in (name, f"{name}_total"):
                if key in samples:
                    return _number(sum(samples[key]))
        return None

    count = counter("basalt_queue_wait_seconds_count")
    total = counter("basalt_queue_wait_seconds_sum")
    gauges = samples.get("basalt_queue_wait_seconds", [])
    queue = total / count if total is not None and count else (
        sum(gauges) / len(gauges) if gauges else None
    )
    accepted = counter("basalt_draft_accepted_tokens", "basalt_draft_tokens_accepted",
                       "basalt_spec_accepted_tokens", "basalt_speculative_accepted_tokens")
    proposed = counter("basalt_draft_proposed_tokens", "basalt_draft_tokens_proposed",
                       "basalt_spec_proposed_tokens", "basalt_speculative_proposed_tokens")
    acceptance = None
    if accepted is None or proposed is None:
        for name in ("basalt_draft_acceptance_rate", "basalt_spec_acceptance_rate"):
            if values := samples.get(name):
                acceptance = _number(sum(values) / len(values))
                break
    elif proposed > 0:
        acceptance = _number(accepted / proposed)
    return {
        "queue_wait_ms": _number(queue * 1000) if queue is not None else None,
        "cached_prompt_tokens": counter(
            "basalt_prompt_cache_hit_tokens", "basalt_cached_prompt_tokens",
            "basalt_prefix_cache_hit_tokens", "basalt_prefix_cache_hits_tokens", "basalt_cache_hit_tokens",
        ),
        "prompt_tokens": counter("basalt_prompt_tokens"),
        "draft_accepted_tokens": accepted,
        "draft_proposed_tokens": proposed,
        "draft_acceptance_rate": acceptance,
    }


def _parse_basalt_json_metrics(body):
    metrics = json.loads(body)
    if not isinstance(metrics, dict):
        raise ValueError("expected a Basalt metrics JSON object")
    result = _summarize_basalt_samples({
        name: [value] for name, raw in metrics.items() if (value := _number(raw)) is not None
    })
    for key in result:
        if (value := _number(metrics.get(key))) is not None:
            result[key] = value
    accepted = result["draft_accepted_tokens"]
    proposed = result["draft_proposed_tokens"]
    if _number(metrics.get("draft_acceptance_rate")) is None and accepted is not None and proposed is not None:
        result["draft_acceptance_rate"] = _number(accepted / proposed) if proposed > 0 else None
    return result


def fetch_basalt_metrics(base_url, timeout_sec=5.0):
    parsed = validate_loopback_url(base_url)
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("credentials are not accepted in metrics URLs")
    connection = http.client.HTTPSConnection if parsed.scheme == "https" else http.client.HTTPConnection
    host = "127.0.0.1" if parsed.hostname == "localhost" else parsed.hostname
    conn = connection(host, parsed.port, timeout=timeout_sec)
    try:
        conn.request("GET", "/metrics", headers={"Accept": "text/plain; version=0.0.4, text/plain; q=0.9"})
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError(f"Basalt metrics returned HTTP {response.status}")
        content_type = (response.getheader("Content-Type") or "").partition(";")[0].strip().lower()
        body = response.read().decode("utf-8")
        if content_type == "application/json" or body.lstrip().startswith("{"):
            return _parse_basalt_json_metrics(body)
        return parse_basalt_prometheus_metrics(body)
    finally:
        conn.close()


def _duration(start, end):
    return _number(end - start) if start is not None and end is not None else None


def _timestamp(row):
    return _number(row.get("timestamp_ms", row.get("timestamp")))


def _json_lines(lines_or_text: Iterable[str] | str):
    lines = lines_or_text.splitlines() if isinstance(lines_or_text, str) else lines_or_text
    for num, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except (ValueError, RecursionError):
            raise ValueError(f"invalid JSON at line {num}") from None
        if not isinstance(row, dict):
            raise ValueError(f"expected JSON object at line {num}")
        yield row


_USAGE_ALIASES = dict(zip(TOKEN_FIELDS, ("input", "output", "cacheRead", "cacheWrite")))


def _usage(row, message):
    usage = _object(message.get("usage", row.get("usage")))
    tokens = {k: _count(usage.get(k, usage.get(alias))) for k, alias in _USAGE_ALIASES.items()}
    source = usage.get("usage_source")
    if usage.get("estimated") is True or source == "estimated":
        source = "estimated"
    elif source != "unknown" and any(v is not None for v in tokens.values()):
        source = "measured"
    else:
        source = "unknown"
    cost = _number(usage.get("actual_cost_usd"))
    return {**tokens, "usage_source": source, "actual_cost_usd": cost}


def parse_pi_json_events(lines_or_text):
    """Parse one attempt's stream; only explicit millisecond event times are used.

    Pi can echo the assistant message on both message_end and turn_end.
    Retain one usage observation per model turn, not both copies.
    """
    launch = agent_end = first_turn = last_turn_end = first_message = first_update = last_end = None
    provider = model = None
    usages = {}
    tools = {}
    tool_times = []
    tool_calls = 0
    turn = 0
    complete = saw_update = False
    for row in _json_lines(lines_or_text):
        kind, now = row.get("type"), _timestamp(row)
        message = _object(row.get("message"))
        assistant = message.get("role") in (None, "assistant")
        if kind in ("session", "agent_start") and launch is None:
            launch = now
        elif kind == "turn_start":
            if turn == 0:
                first_turn = now
            turn += 1
        elif kind == "message_start" and assistant and turn <= 1 and first_message is None:
            first_message = now
        elif kind == "message_update" and assistant and turn <= 1 and not saw_update:
            update = _object(row.get("assistantMessageEvent"))
            if update.get("type") not in ("start", "thinking_start", "text_start", "toolcall_start",
                                          "text_end", "thinking_end", "toolcall_end", "done", "error"):
                first_update = now
                saw_update = True
        elif kind == "tool_execution_start":
            tool_calls += 1
            call_id = row.get("toolCallId")
            if isinstance(call_id, str):
                tools[call_id] = now
        elif kind == "tool_execution_end":
            call_id = row.get("toolCallId")
            start = tools.pop(call_id, None) if isinstance(call_id, str) else None
            tool_times.append(_duration(start, now))
            last_end = now
        if kind in ("message_end", "turn_end") and assistant:
            provider = identifier(message.get("provider")) or provider
            model = identifier(message.get("model")) or model
            current = _usage(row, message)
            prior = usages.setdefault(turn, dict.fromkeys((*TOKEN_FIELDS, "actual_cost_usd", "usage_source")))
            prior.update({k: v for k, v in current.items() if v is not None and v != "unknown"})
        if kind == "message_end":
            last_end = now
        elif kind == "turn_end":
            last_turn_end = now
            complete = True
        elif kind == "agent_end":
            agent_end = now
            complete = True

    end = agent_end if agent_end is not None else last_turn_end
    usage_sources = {usage["usage_source"] for usage in usages.values()}
    source = ("estimated" if "estimated" in usage_sources else
              "measured" if usage_sources == {"measured"} else "unknown")
    fields = {}
    for field in (*TOKEN_FIELDS, "actual_cost_usd"):
        values = [usage[field] for usage in usages.values()]
        fields[field] = sum(values) if values and all(v is not None for v in values) else None
    return {
        "launch_ms": _duration(launch, first_turn),
        "model_wait_ms": _duration(first_message, first_update),
        "first_output_ms": _duration(first_turn if first_turn is not None else first_message, first_update),
        "tool_time_ms": (sum(tool_times) if len(tool_times) == tool_calls and
                         (tool_calls or complete) and None not in tool_times else None),
        "tool_calls": tool_calls if tool_calls or complete else None,
        "settle_ms": _duration(last_end, end),
        "total_ms": _duration(launch if launch is not None else first_turn, end),
        "provider": provider,
        "model": model,
        "usage_source": source,
        **fields,
    }


def _emit(record):
    print(json.dumps(record, separators=(",", ":"), allow_nan=False))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    report = commands.add_parser("report")
    report.add_argument("--events", required=True)
    report.add_argument("--format", choices=("json", "markdown", "text"), default="text")
    commands.add_parser("preflight")
    metrics = commands.add_parser("basalt-metrics")
    metrics.add_argument("--base-url", required=True)
    capture = commands.add_parser("attempt", help="join one Pi JSON stream from stdin with queue observations")
    capture.add_argument("--task-id", required=True)
    capture.add_argument("--attempt", type=int, default=1)
    capture.add_argument("--retries", type=int, default=0)
    capture.add_argument("--role")
    capture.add_argument("--provider")
    capture.add_argument("--model")
    capture.add_argument("--outcome", choices=OUTCOMES, default="unknown")
    capture.add_argument("--queue-wait-ms", type=float)
    capture.add_argument("--readiness-ms", type=float)
    capture.add_argument("--basalt-metrics-file", type=Path,
                         help="attach parsed Basalt process metrics as a separate snapshot")
    args = parser.parse_args(argv)
    try:
        if args.command == "preflight":
            result = check_nvidia_smi_preflight()
            _emit(result)
            return 0 if result["ok"] else 1
        if args.command == "basalt-metrics":
            _emit(fetch_basalt_metrics(args.base_url))
        elif args.command == "attempt":
            result = parse_pi_json_events(sys.stdin)
            result.update(queue_wait_ms=args.queue_wait_ms, readiness_ms=args.readiness_ms,
                          role=args.role, retries=args.retries, outcome=args.outcome)
            result["provider"] = args.provider or result["provider"]
            result["model"] = args.model or result["model"]
            if args.basalt_metrics_file:
                snapshot = _object(json.loads(args.basalt_metrics_file.read_text(encoding="utf-8")))
                result["basalt_metrics"] = {
                    "queue_wait_ms": snapshot.get("queue_wait_ms"),
                    "cache_hit_tokens": snapshot.get("cached_prompt_tokens"),
                    "draft_acceptance_rate": snapshot.get("draft_acceptance_rate"),
                }
            _emit(build_attempt_event(args.task_id, args.attempt, **result))
        else:
            with open(args.events, encoding="utf-8") as stream:
                result = summarize_attempts(_json_lines(stream))
            if args.format == "json":
                _emit(result)
            else:
                phases = result.pop("phase_times")
                if args.format == "markdown":
                    print("## Task attempt report\n\n| Phase | p50 (ms) | p95 (ms) |\n| --- | ---: | ---: |")
                for phase, values in phases.items():
                    p50, p95 = ("unknown" if v is None else str(v) for v in values.values())
                    print(f"| {phase} | {p50} | {p95} |" if args.format == "markdown"
                          else f"{phase}: p50={p50} p95={p95}")
                print()
                for field, value in result.items():
                    print(f"{field}: {'unknown' if value is None else value}")
    except (ValueError, OSError, http.client.HTTPException) as exc:
        parser.exit(1, f"Timing capture failed: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
