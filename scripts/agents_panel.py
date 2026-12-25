"""Render local subscription usage without calling any provider."""

import argparse
import json
import math
import re
import sys
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config/agents-panel.json"
COLLECTORS = ROOT / "collectors/out"
OUTPUT = "agents_panel.json"
FIELDS = ("usage", "limit", "remaining", "utilization_pct", "reset_at", "credits", "status", "source")


def _object(path):
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("expected a JSON object")
    return payload


def _optional_object(path):
    try:
        return _object(path)
    except (OSError, ValueError):
        return {}


def _nonnegative(value):
    return value if type(value) in {int, float} and 0 <= value <= sys.float_info.max else None


def _reset_at(value):
    if isinstance(value, str):
        if value.endswith(("Z", "z")):
            value = value[:-1] + "+00:00"
        try:
            timestamp = datetime.fromisoformat(value)
        except ValueError:
            return None
        if timestamp.tzinfo is not None:
            return timestamp.isoformat()
    return None


def _quotas(record):
    if not isinstance(record, dict):
        return {}
    fields = {key: _nonnegative(record.get(key)) for key in ("usage", "limit", "credits")}
    fields["reset_at"] = _reset_at(record.get("reset_at"))
    return {key: value for key, value in fields.items() if value is not None}


def build_panel(config, collectors_dir=COLLECTORS, snapshot=None):
    agent_ids = config.get("agents")
    warning = _nonnegative(config.get("warning_pct"))
    critical = _nonnegative(config.get("critical_pct"))
    if (not isinstance(agent_ids, list) or not agent_ids
            or any(not isinstance(agent, str) or not re.fullmatch(r"[a-z][a-z0-9_-]*", agent)
                   for agent in agent_ids)
            or len(set(agent_ids)) != len(agent_ids)
            or warning is None or critical is None or not 0 <= warning < critical <= 100):
        raise ValueError("invalid agents list or usage thresholds in panel config")
    warning, critical = Decimal(str(warning)), Decimal(str(critical))

    collectors_dir = Path(collectors_dir)
    snapshot = Path(snapshot) if snapshot is not None else collectors_dir / "subscriptions.json"
    records = {}

    def add(agents, source):
        if isinstance(agents, dict):
            for agent in agent_ids:
                quota = _quotas(agents.get(agent))
                if quota:
                    records.setdefault(agent, (quota, source))

    add(_optional_object(snapshot).get("agents"), f"snapshot:{snapshot.name}")
    for path in sorted(collectors_dir.glob("*.json")):
        if path.name in {OUTPUT, "subscriptions.json"} or path == snapshot:
            continue
        collector = _optional_object(path)
        data = collector.get("data")
        if collector.get("collector") != path.stem or collector.get("error") is not None:
            continue
        if isinstance(data, dict):
            add(data.get("agents"), f"collector:{path.stem}")
            add({path.stem: data}, f"collector:{path.stem}")

    rows = {}
    for agent in agent_ids:
        quota, source = records.get(agent, ({}, None))
        usage, limit = quota.get("usage"), quota.get("limit")
        remaining = max(limit - usage, 0) if usage is not None and limit is not None else None
        utilization = None
        status = "unknown"
        if usage is not None and limit:
            percent = 100 * Decimal(str(usage)) / Decimal(str(limit))
            status = "critical" if percent >= critical else "warning" if percent >= warning else "ok"
            utilization = float(percent)
        rows[agent] = {
            "usage": usage,
            "limit": limit,
            "remaining": remaining,
            "utilization_pct": utilization if utilization is not None and math.isfinite(utilization) else None,
            "reset_at": quota.get("reset_at"),
            "credits": quota.get("credits"),
            "status": status,
            "source": source,
        }
    return {"agents": rows}


def _render(panel, output_format):
    if output_format == "json":
        return json.dumps(panel, indent=2)
    headings = ("agent",) + FIELDS
    rows = [headings]
    for agent, usage in panel["agents"].items():
        rows.append((agent,) + tuple(
            "-" if usage[field] is None else str(usage[field]) for field in FIELDS
        ))
    if output_format == "markdown":
        def line(row):
            return "| " + " | ".join(
                cell.replace("|", "\\|").replace("\n", " ").replace("\r", " ") for cell in row
            ) + " |"

        return "\n".join([line(headings), line(["---"] * len(headings)), *map(line, rows[1:])])
    widths = [max(map(len, column)) for column in zip(*rows)]
    return "\n".join("  ".join(cell.ljust(width) for cell, width in zip(row, widths)).rstrip()
                     for row in rows)


def _write_collector(panel, collectors_dir):
    payload = {
        "collector": "agents_panel",
        "model": None,
        "endpoint": None,
        "collected_at": datetime.now(timezone.utc).isoformat(),
        "data": panel,
        "error": None,
    }
    collectors_dir.mkdir(parents=True, exist_ok=True)
    (collectors_dir / OUTPUT).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--format", choices=("table", "json", "markdown"), default="table")
    parser.add_argument("--collectors-dir", type=Path, default=COLLECTORS)
    parser.add_argument("--snapshot", type=Path)
    parser.add_argument("--config", type=Path, default=CONFIG)
    parser.add_argument("--write-collector", action="store_true")
    args = parser.parse_args(argv)
    try:
        config = _object(args.config)
    except (OSError, ValueError):
        parser.error("could not read a UTF-8 JSON panel config object")
    try:
        panel = build_panel(config, args.collectors_dir, args.snapshot)
    except ValueError as exc:
        parser.error(str(exc))
    if args.write_collector:
        try:
            _write_collector(panel, args.collectors_dir)
        except OSError:
            parser.error("could not write agents_panel.json in the collectors directory")
    print(_render(panel, args.format))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
