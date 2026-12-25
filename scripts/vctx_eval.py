"""Check local pi-vctx trial safety and score a pair of lead+3 runs."""

import argparse
import json
import os
import re
import stat
import sys
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit


CONFIG = Path(__file__).resolve().parents[1] / "config/vctx-eval.json"
DEFAULT_ENDPOINT = "http://127.0.0.1:8080/v1"
PATTERNS = {
    "api-key": re.compile(
        rb"(?:\b(?:sk-|AIza|AKIA)[A-Za-z0-9_-]{16,}|"
        rb"""\b(?:[\w-]+[_-])?api[_ -]?key["']?\s*[:=]\s*["']?[\w./+~-]{8,})""",
        re.I,
    ),
    "token": re.compile(
        rb"(?:\b(?:gh[pousr]_|github_pat_|xox[baprs]-)[A-Za-z0-9_-]{16,}|"
        rb"""\b(?:[\w-]+[_-])?token["']?\s*[:=]\s*["']?[\w./+~-]{8,})""",
        re.I,
    ),
    "bearer": re.compile(rb"\bBearer[ \t]+[\w./+~=-]{8,}", re.I),
    "private-key": re.compile(rb"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY"),
}
METRICS = (
    "completion_rate_pct", "billed_tokens", "stall_time_sec",
    "retrieval_success_pct", "safety_failures", "cost_usd",
)


def run_preflight(config, archive_dir=None, env=None, endpoint=None):
    env = os.environ if env is None else env
    if archive_dir is None:
        archive_dir = env.get("VCTX_STORAGE_ROOT") or (
            Path(env["PI_CODING_AGENT_DIR"]) / "vctx" if env.get("PI_CODING_AGENT_DIR")
            else config["archive_dir"]
        )
    archive = Path(archive_dir).expanduser()
    forbidden_env = [
        name for name, value in config["forbidden_env"].items() if env.get(name) == value
    ]
    try:
        url = urlsplit(DEFAULT_ENDPOINT if endpoint is None else endpoint)
        endpoint_local = (
            url.scheme in {"http", "https"} and url.hostname in config["local_hosts"]
            and url.username is None and url.port != 0
        )
    except ValueError:
        endpoint_local = False

    archive_issues = []
    secret_matches = []

    def scan(path, root=False):
        try:
            mode = path.lstat().st_mode
        except FileNotFoundError:
            if not root:
                archive_issues.append({"path": str(path), "issue": "missing"})
            return
        except OSError:
            archive_issues.append({"path": str(path), "issue": "unreadable"})
            return
        directory = stat.S_ISDIR(mode)
        if not directory and (root or not stat.S_ISREG(mode)):
            archive_issues.append({"path": str(path), "issue": "unexpected file type"})
            return
        if mode & 0o077:
            archive_issues.append({"path": str(path), "issue": "group or other permissions"})
        try:
            if directory:
                for child in sorted(path.iterdir()):
                    scan(child)
            else:
                detected = set()
                with path.open("rb") as stream:
                    for line in stream:
                        detected.update(name for name, pattern in PATTERNS.items()
                                        if name not in detected and pattern.search(line))
                secret_matches.extend({"path": str(path), "pattern": name}
                                      for name in sorted(detected))
        except OSError:
            archive_issues.append({"path": str(path), "issue": "unreadable"})

    scan(archive, root=True)
    return {
        "passed": endpoint_local and not (forbidden_env or archive_issues or secret_matches),
        "endpoint_local": endpoint_local,
        "forbidden_env": forbidden_env,
        "archive_issues": archive_issues,
        "secret_matches": secret_matches,
    }


def _trial_metrics(trial, label):
    metrics = {}
    for key in METRICS:
        value = trial.get(key) if isinstance(trial, dict) else None
        if (type(value) not in {int, float} or not 0 <= value <= sys.float_info.max
                or (key.endswith("_pct") and value > 100)
                or (key in {"billed_tokens", "safety_failures"} and value % 1 != 0)):
            raise ValueError(f"{label}: invalid or missing {key}")
        metrics[key] = value
    return metrics


def evaluate_trial(vanilla, vctx, config):
    vanilla = _trial_metrics(vanilla, "vanilla")
    vctx = _trial_metrics(vctx, "vctx")
    thresholds = config["adoption_gate"]

    def reduction(key):
        baseline = Decimal(str(vanilla[key]))
        if not baseline:
            return None
        reduction_pct = 100 * (baseline - Decimal(str(vctx[key]))) / baseline
        if not -sys.float_info.max <= reduction_pct <= sys.float_info.max:
            raise ValueError(f"{key}: reduction outside the numeric range")
        return reduction_pct

    def minimum(value, threshold):
        return {"value": float(value) if isinstance(value, Decimal) else value,
                "minimum": threshold,
                "passed": value is not None and Decimal(str(value)) >= Decimal(str(threshold))}

    def maximum(value, threshold):
        return {"value": value, "maximum": threshold, "passed": value <= threshold}

    completion = maximum(vanilla["completion_rate_pct"] - vctx["completion_rate_pct"],
                         thresholds["max_completion_regression_pct"])
    billed = minimum(reduction("billed_tokens"), thresholds["min_billed_token_reduction_pct"])
    stall = minimum(reduction("stall_time_sec"), thresholds["min_stall_time_reduction_pct"])
    retrieval = minimum(vctx["retrieval_success_pct"], thresholds["min_retrieval_success_pct"])
    safety = maximum(vctx["safety_failures"], 0)
    if not thresholds["require_zero_safety_failures"]:
        safety = {"value": vctx["safety_failures"], "passed": True}
    gates = {
        "completion_regression_pct": completion,
        "billed_token_reduction_pct": billed,
        "stall_time_reduction_pct": stall,
        "efficiency": {"passed": billed["passed"] or stall["passed"]},
        "retrieval_success_pct": retrieval,
        "safety_failures": safety,
    }
    passed = all(gates[name]["passed"] for name in (
        "completion_regression_pct", "efficiency", "retrieval_success_pct", "safety_failures",
    ))
    return {"verdict": "ADOPT" if passed else "HOLD", "gates": gates,
            "vanilla": vanilla, "vctx": vctx}


def format_markdown_report(result):
    def display(value):
        return "n/a" if value is None else str(value)

    lines = [f"# pi-vctx evaluation: {result['verdict']}", "",
             "| Metric | Vanilla | pi-vctx |", "| --- | ---: | ---: |"]
    lines.extend(f"| {key} | {result['vanilla'][key]} | {result['vctx'][key]} |" for key in METRICS)
    lines.extend(["", "| Gate | Value | Target | Result |", "| --- | ---: | --- | --- |"])
    for gate, detail in result["gates"].items():
        if gate == "efficiency":
            target = "Billed-token OR stall-time gate passes"
        elif "minimum" in detail:
            target = f">= {detail['minimum']}"
        elif "maximum" in detail:
            target = f"<= {detail['maximum']}"
        else:
            target = "Not required"
        lines.append(f"| {gate} | {display(detail.get('value'))} | {target} | "
                     f"{'PASS' if detail['passed'] else 'FAIL'} |")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    preflight = commands.add_parser("preflight")
    preflight.add_argument("--archive-dir", type=Path)
    preflight.add_argument("--endpoint", default=DEFAULT_ENDPOINT)
    evaluate = commands.add_parser("evaluate")
    evaluate.add_argument("--vanilla", type=Path, required=True)
    evaluate.add_argument("--vctx", type=Path, required=True)
    evaluate.add_argument("--format", choices=("json", "markdown"), default="json")
    args = parser.parse_args(argv)
    try:
        config = json.loads(CONFIG.read_text(encoding="utf-8"))
        if args.command == "preflight":
            result = run_preflight(config, archive_dir=args.archive_dir, endpoint=args.endpoint)
            print(json.dumps(result, indent=2))
            return 0 if result["passed"] else 1
        result = evaluate_trial(json.loads(args.vanilla.read_text(encoding="utf-8")),
                                json.loads(args.vctx.read_text(encoding="utf-8")), config)
    except (OSError, UnicodeError, json.JSONDecodeError):
        parser.error("could not read a UTF-8 JSON input file")
    except ValueError as exc:
        parser.error(str(exc))
    print(format_markdown_report(result) if args.format == "markdown" else json.dumps(result, indent=2))
    return 0 if result["verdict"] == "ADOPT" else 1


if __name__ == "__main__":
    raise SystemExit(main())
