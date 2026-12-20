"""Render Legion scheduler logs, resource snapshots and local inference metrics."""
import argparse
import json
import math
from pathlib import Path
from statistics import mean, median
import sys

if __package__:
    from . import vram_scheduler as scheduler
else:
    import vram_scheduler as scheduler


def read_records(path):
    text = path.read_text(encoding="utf-8")
    if not text.strip():
        return []
    try:
        value = json.loads(text)
        rows = value if isinstance(value, list) else [value]
    except json.JSONDecodeError:
        rows = []
        for line_no, line in enumerate(text.splitlines(), 1):
            if line.strip():
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError as exc:
                    raise ValueError(f"{path}:{line_no}: {exc.msg}") from exc
    if not all(isinstance(row, dict) for row in rows):
        raise ValueError(f"{path}: expected JSON objects")
    return rows


def latest_snapshot(events):
    return next((row for row in reversed(events) if "gpu" in row), {})


def metrics(records, snapshot):
    rates = []
    passed = total = input_tokens = output_tokens = token_rows = 0
    cached_input_tokens = completed = 0
    costs = []
    cached_seen = completed_seen = False
    for row in records:
        if "corpus_runs" in row:
            runs = row["corpus_runs"]
            if not isinstance(runs, list) or not all(isinstance(run, dict) for run in runs):
                raise ValueError("corpus_runs must be a list of JSON objects")
            suite = row["tool_suite"]
            valid, trials = suite["valid"], suite["total"]
            if type(valid) is not int or type(trials) is not int or not 0 <= valid <= trials:
                raise ValueError("tool_suite must contain valid and total counts")
            passed += valid
            total += trials
        else:
            runs = [row]
        for run in runs:
            rate = run.get("tok_per_sec", run.get("effective_tok_s"))
            if rate is not None and run.get("ok") is not False:
                if type(rate) not in (int, float) or not math.isfinite(rate) or rate < 0:
                    raise ValueError("tok/s must be a nonnegative finite number")
                rates.append(rate)
            if isinstance(run.get("tool_success"), bool):
                passed += run["tool_success"]
                total += 1
            incoming = run.get("input_tokens", run.get("prompt_tokens", run.get("tokensIn")))
            outgoing = run.get("output_tokens", run.get("completion_tokens", run.get("tokensOut")))
            if incoming is not None or outgoing is not None:
                incoming = 0 if incoming is None else incoming
                outgoing = 0 if outgoing is None else outgoing
                if type(incoming) is not int or type(outgoing) is not int or min(incoming, outgoing) < 0:
                    raise ValueError("token counts must be nonnegative integers")
                token_rows += 1
                input_tokens += incoming
                output_tokens += outgoing
            cached = run.get("cached_input_tokens", run.get("cachedTokensIn"))
            if cached is not None:
                if type(cached) is not int or cached < 0:
                    raise ValueError("cached input tokens must be a nonnegative integer")
                cached_input_tokens += cached
                cached_seen = True
            cost = run.get("paid_cost_usd", run.get("costUsd"))
            if cost is not None:
                if type(cost) not in (int, float) or not math.isfinite(cost) or cost < 0:
                    raise ValueError("paid cost must be a nonnegative finite number")
                costs.append(cost)
            completion = run.get("completed")
            if isinstance(completion, bool):
                completed += completion
                completed_seen = True
    gpu = snapshot.get("gpu", {})
    report = {
        "tok_per_sec": {"median": median(rates) if rates else None,
                        "mean": mean(rates) if rates else None},
        "tool_success_rate": {"passed": passed, "total": total, "rate": passed / total if total else None},
        "vram": {name: gpu.get(name) for name in ("used_mib", "total_mib", "free_mib", "utilization_pct")},
        "thermals": {name: gpu.get(name) for name in ("temp_c", "throttle_active", "throttle_reasons")},
        "ram_free_mib": snapshot.get("ram_free_mib"),
        "cost_saved_vs_kimi_usd": ((2 * input_tokens + 10 * output_tokens) / 1_000_000
                                   - math.fsum(costs)) if token_rows else None,
    }
    if cached_seen:
        report["cached_input_tokens"] = cached_input_tokens
    if costs:
        report["paid_cost_usd"] = math.fsum(costs)
        if completed_seen:
            report["cost_per_completed_task_usd"] = math.fsum(costs) / completed if completed else None
    return report


def evaluate_alerts(events, report):
    alerts = []
    for event in events:
        kind = event.get("event")
        if kind in {"contention", "preemption", "oom_guard"}:
            code = event.get("alert", kind)
            alerts.append({"severity": "critical" if code == "oom_guard" else "warning",
                           "code": code, "evidence": event})

    vram = report["vram"]
    utilization, free = vram["utilization_pct"], vram["free_mib"]
    if (utilization is not None and utilization >= 92.0) or (free is not None and free < 700):
        alerts.append({"severity": "warning", "code": "vram_pressure", "evidence": vram})

    thermals = report["thermals"]
    temp = thermals["temp_c"]
    if (temp is not None and temp >= 85) or thermals["throttle_active"] is True:
        alerts.append({"severity": "critical", "code": "thermal_throttle", "evidence": thermals})
    elif temp is not None and temp >= 80:
        alerts.append({"severity": "warning", "code": "thermal_warning", "evidence": thermals})
    return alerts


def render(report, alerts, output_format):
    if output_format == "json":
        output = {"alerts": alerts}
        if report is not None:
            output["metrics"] = report
        return json.dumps(output, indent=2, allow_nan=False)
    markdown = output_format == "markdown"
    lines = []
    if report is not None:
        lines.extend(["# Legion VRAM dashboard", "", "| Metric | Value |", "|---|---|"]
                     if markdown else ["Legion VRAM dashboard"])
        for name, value in report.items():
            value = json.dumps(value, allow_nan=False) if value is not None else "unavailable"
            lines.append(f"| `{name}` | `{value}` |" if markdown else f"{name}: {value}")
        lines.append("")
    lines.append("## Alerts" if markdown else "Alerts")
    for alert in alerts:
        evidence = json.dumps(alert["evidence"], ensure_ascii=True, allow_nan=False)
        lines.append(f"- {alert['severity']}: {alert['code']} — {evidence}")
    if not alerts:
        lines.append("None in the supplied evidence.")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("dashboard", "alerts"):
        command = sub.add_parser(name)
        command.add_argument("--log", type=Path, help="scheduler JSONL evidence")
        command.add_argument("--records", type=Path, action="append", default=[],
                             help="local benchmark or inference JSON/JSONL (repeatable)")
        probe = command.add_mutually_exclusive_group()
        probe.add_argument("--snapshot", type=Path, help="scheduler status JSON (live or mocked)")
        probe.add_argument("--live", action="store_true", help="probe local GPU and RAM")
        command.add_argument("--format", choices=("text", "markdown", "json"), default="text")
    args = parser.parse_args()
    try:
        events = read_records(args.log) if args.log else []
        records = [row for path in args.records for row in read_records(path)]
        if args.live:
            snapshot = scheduler.SchedulerIO("events.jsonl").resources()
        elif args.snapshot:
            snapshots = read_records(args.snapshot)
            if len(snapshots) != 1 or not isinstance(snapshots[0].get("gpu"), dict):
                raise ValueError("--snapshot requires a single status object with GPU metrics")
            snapshot = snapshots[0]
        else:
            snapshot = latest_snapshot(events)
        report = metrics(records, snapshot)
        alerts = evaluate_alerts(events, report)
        print(render(report if args.command == "dashboard" else None, alerts, args.format))
    except scheduler.ERRORS as exc:
        print(f"VRAM observability: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
