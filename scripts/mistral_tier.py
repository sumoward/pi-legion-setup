"""Explicit, budgeted Pi Eval comparison for the opt-in cloud tiers (WSL)."""
import argparse
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import fcntl
import json
import os
from pathlib import Path
from statistics import median

from benchmarks.basalt.client import _stream_chat_completion, stream_chat_completion
from benchmarks.basalt.evaluators import evaluate_patch, expand_tool_suite, validate_tool_call
from benchmarks.basalt.harness import load_corpus


TIERS = ("tier0", "tier1", "tier2", "tier3")
MODELS = ("qwen3.5:9b", "mistral-5-nano-2612", "mistral-5-flash-2612", "kimi-k3.1-pro")
PROVIDERS = ("ollama", "mistral", "mistral", "moonshot")
ENDPOINTS = {"mistral": "https://api.mistral.ai/v1", "moonshot": "https://api.moonshot.ai/v1"}
ROOT = Path(__file__).resolve().parents[1]


def timestamp():
    return datetime.now(timezone.utc).isoformat()


def append_row(path, row):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as out:
        out.write(json.dumps(row, allow_nan=False) + "\n")


def number(value):
    try:
        result = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError("expected a nonnegative finite USD amount") from exc
    if not result.is_finite() or result < 0:
        raise ValueError("expected a nonnegative finite USD amount")
    return result


def tier_model(tier):
    index = TIERS.index(tier)
    provider = PROVIDERS[index]
    configs = json.loads((ROOT / "config/models.wsl.json").read_text(encoding="utf-8"))
    return next(m for m in configs["providers"][provider]["models"] if m["id"] == MODELS[index])


def cached_input_tokens(usage):
    return usage.get("cached_input_tokens", usage.get("cached_tokens",
                     (usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0)))


def compute_turn_cost(tier, usage):
    """Price OpenAI-compatible usage; prompt_tokens includes cache hits."""
    incoming = usage["prompt_tokens"]
    outgoing = usage["completion_tokens"]
    cached = cached_input_tokens(usage)
    if any(type(x) is not int or x < 0 for x in (incoming, outgoing, cached)) or cached > incoming:
        raise ValueError("invalid token usage")
    rates = tier_model(tier)["cost"]
    cost = ((incoming - cached) * number(rates["input"]) + cached * number(rates["cacheRead"])
            + outgoing * number(rates["output"])) / 1_000_000
    return cost


def route_tier(eligible=("tier0",), *, max_tier="tier0", current="tier0", on_block="fallback",
               budget_ok=lambda _tier: True, task_id, role, reason, log_path, cost_usd=0):
    """Select the cheapest explicitly eligible tier; never add a paid candidate."""
    if on_block not in {"fallback", "stop"}:
        raise ValueError("invalid tier block policy")
    ceiling = TIERS.index(max_tier)
    previous = TIERS.index(current)
    eligible = set(eligible)
    if not eligible <= set(TIERS):
        raise ValueError("unknown eligible tier")
    for index, tier in enumerate(TIERS):
        if tier not in eligible or index > ceiling or (index and not budget_ok(tier)):
            continue
        if index > previous:
            append_row(log_path, {"timestamp": timestamp(), "task_id": task_id, "role": role,
                                  "from_tier": current, "to_tier": tier, "reason": reason,
                                  "cost_usd": float(number(cost_usd))})
        return tier
    return "tier0" if on_block == "fallback" else None


class SpendTracker:
    def __init__(self, task_id, cost_path=None, daily_dir=None):
        self.task_id = task_id
        self.cost_path = Path(cost_path or os.environ.get("PI_COST_LEDGER_PATH")
                              or Path.home() / "pi-logs/cost-ledger.jsonl")
        self.daily_dir = Path(daily_dir or os.environ.get("PI_DAILY_LEDGER_DIR") or self.cost_path.parent)
        self.job_cap = number(os.environ.get("PI_BUDGET_CAP_USD") or "0.50")
        self.daily_cap = number(os.environ.get("PI_DAILY_BUDGET_CAP_USD") or "1.00")

    def daily_path(self, now):
        return self.daily_dir / f"daily-spend-{now[:10]}.jsonl"

    @contextmanager
    def locked(self):
        self.daily_dir.mkdir(parents=True, exist_ok=True)
        with (self.daily_dir / ".daily-spend.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    @staticmethod
    def spend(path, task_id=None):
        try:
            with path.open(encoding="utf-8") as source:
                rows = (json.loads(line) for line in source if line.strip())
                return sum((number(row["costUsd"]) for row in rows
                            if task_id is None or row.get("taskId") == task_id), Decimal(0))
        except FileNotFoundError:
            return Decimal(0)

    def permits(self, now, upper_cost):
        if os.environ.get("PI_FREE_MODE") in {"1", "true"}:
            return False
        job = self.spend(self.cost_path, self.task_id)
        daily = self.spend(self.daily_path(now))
        upper_cost = number(upper_cost)
        return (job < self.job_cap and job + upper_cost <= self.job_cap
                and daily < self.daily_cap and daily + upper_cost <= self.daily_cap)

    def record(self, now, tier, usage, cost_usd, completed, *, estimated=False):
        incoming = usage.get("prompt_tokens", 0)
        cached = cached_input_tokens(usage)
        outgoing = usage.get("completion_tokens", 0)
        row = {"ts": now, "taskId": self.task_id, "role": "eval", "tier": tier,
               "provider": PROVIDERS[TIERS.index(tier)], "model": MODELS[TIERS.index(tier)],
               "tokensIn": incoming, "cachedTokensIn": cached, "cached_input_tokens": cached,
               "tokensOut": outgoing, "totalTokens": incoming + outgoing,
               "costUsd": float(number(cost_usd)), "completed": completed, "estimated": estimated}
        if cost_usd:
            append_row(self.daily_path(now), row)
        append_row(self.cost_path, row)
        return row


@dataclass(frozen=True, init=False)
class PaidCall:
    """One budget-checked, ledgered paid request; build it under tracker.locked()."""

    tier: str

    def __init__(self, tracker, tier, now, upper_cost):
        if type(tracker) is not SpendTracker:
            raise TypeError("a paid call requires a SpendTracker")
        if tier not in TIERS[1:]:
            raise ValueError("not a paid tier")
        if not tracker.permits(now, upper_cost):
            raise ValueError("budget check refused the paid call")
        audit = tracker.cost_path.with_name("paid-calls.jsonl")
        if audit.resolve() == tracker.cost_path.resolve():
            audit = audit.with_name("paid-calls-audit.jsonl")
        append_row(audit, {
            "ts": now, "taskId": tracker.task_id, "tier": tier, "provider": PROVIDERS[TIERS.index(tier)],
            "model": MODELS[TIERS.index(tier)], "upperCostUsd": float(number(upper_cost))})
        object.__setattr__(self, "tier", tier)
        object.__setattr__(self, "_unsent", [True])

    def send(self, messages, *, tools, max_tokens, api_key):
        if not self._unsent:
            raise ValueError("a paid call can be sent only once")
        self._unsent.pop()
        provider = PROVIDERS[TIERS.index(self.tier)]
        return _stream_chat_completion(ENDPOINTS[provider], tier_model(self.tier)["id"], messages, tools=tools,
                                       max_tokens=max_tokens, api_key=api_key,
                                       extra_body={"seed": None} if provider == "mistral" else None)


def cost_per_completed_task(records):
    total = sum((number(row["costUsd"]) for row in records), Decimal(0))
    completed = sum(row.get("completed") is True for row in records)
    return float(total / completed) if completed else None


def evaluate_mistral_gate(candidate, baseline):
    """Evaluate a single Mistral tier against the tier it would replace."""
    patches = candidate["patches"]
    baseline_patches = baseline["patches"]
    regressions = sum(passed and patches.get(key) is not True for key, passed in baseline_patches.items())
    failures = []
    if not candidate["tool_total"] or candidate["tool_valid"] * 100 < candidate["tool_total"] * 95:
        failures.append("valid tool-call rate below 95%")
    if candidate["silent_corruptions"]:
        failures.append("silent argument corruption")
    if regressions:
        failures.append("patch regression")
    if not patches or patches.keys() != baseline_patches.keys() or not all(
        row.get("complete") is True for row in (candidate, baseline)
    ):
        failures.append("incomplete comparison")
    cost, reference = (r["cost_per_completed_task_usd"] for r in (candidate, baseline))
    if cost is None or reference is None or number(cost) >= number(reference):
        failures.append("cost per successful task not strictly lower")
    return {"passed": not failures, "patch_regressions": regressions, "failures": failures}


def render_comparison(results, baselines):
    lines = ["| Tier | Valid tools | Silent corruptions | Patches passed | Completed | Median TTFT (ms) |"
             " Median end-to-end (ms) | USD / completed task | Gate |",
             "|---|---:|---:|---:|---:|---:|---:|---:|---|"]
    for tier in TIERS:
        result = results[tier]
        cost = result["cost_per_completed_task_usd"]
        gate = "reference"
        if tier in baselines:
            baseline = baselines[tier]
            verdict = evaluate_mistral_gate(result, results[baseline])
            gate = (f"PASS vs {baseline}" if verdict["passed"] else
                    f"REJECT vs {baseline}: " + "; ".join(verdict["failures"]))
        lines.append(f"| {tier} | {result['tool_valid']}/{result['tool_total']} | {result['silent_corruptions']} | "
                     f"{sum(result['patches'].values())}/{len(result['patches'])} | "
                     f"{result['completed']}/{result['trials']} | {result['ttft_ms']} | {result['total_ms']} | "
                     f"{cost if cost is not None else 'n/a'} | {gate} |")
    return "\n".join(lines)


def run_eval(tier, max_tier, evidence, tracker, *, local_url, live=False, tool_trials=100):
    """Use the Basalt corpus and evaluators without changing its loopback-only entry points."""
    provider = PROVIDERS[TIERS.index(tier)]
    model = tier_model(tier)
    key = "local"
    if tier != "tier0":
        if not live or TIERS.index(tier) > TIERS.index(max_tier):
            raise ValueError("paid Pi Eval requires --live and an explicit matching --max-tier")
        key = os.environ.get(f"{provider.upper()}_API_KEY")
        if not key:
            raise ValueError(f"{provider.upper()}_API_KEY is not in the environment")
    corpus = load_corpus()
    trials = [(f"{item['id']}/{run}", item) for item in corpus["prompts"]
              for run in range(corpus["runs_per_prompt"])]
    trials.extend((f"tool/{trial['trial_index']}", trial) for trial in expand_tool_suite(corpus, tool_trials))
    result = {"complete": True, "tool_total": 0, "tool_valid": 0, "silent_corruptions": 0,
              "patches": {}, "trials": len(trials)}
    rows = []
    ttft, duration = [], []
    current = "tier0"
    for trial_id, item in trials:
        tools = item.get("tools")
        messages = [{"role": "system", "content": item.get("system", "Call the specified tool exactly.")},
                    {"role": "user", "content": item["prompt"]}]
        max_tokens = int(item.get("max_tokens", 256))
        rates = model["cost"]
        upper = (model["contextWindow"] * number(rates["input"])
                 + max_tokens * number(rates["output"])) / 1_000_000
        with tracker.locked():
            now = timestamp()
            selected = route_tier((tier,), max_tier=max_tier, current=current, on_block="stop",
                                  budget_ok=lambda _: tracker.permits(now, upper), task_id=tracker.task_id,
                                  role="eval", reason="explicit Pi Eval", log_path=evidence / "escalations.jsonl")
            if selected is None:
                result["complete"] = False
                break
            current = selected
            if tier == "tier0":
                reply = stream_chat_completion(local_url, model["id"], messages, tools=tools, max_tokens=max_tokens)
            else:
                reply = PaidCall(tracker, tier, now, upper).send(messages, tools=tools, max_tokens=max_tokens,
                                                                 api_key=key)
            usage = reply.usage
            cost = Decimal(0)
            estimated = False
            if tier != "tier0" and (reply.ok or usage):
                try:
                    cost = compute_turn_cost(tier, usage)
                except (ValueError, KeyError, AttributeError):
                    cost, estimated, usage = upper, True, {}
            completed = reply.ok and not estimated
            if item.get("expected_tool"):
                checked = validate_tool_call(reply.tool_calls, tools[0], item["expected_tool"])
                result["tool_total"] += 1
                result["tool_valid"] += reply.ok and checked.valid
                result["silent_corruptions"] += checked.silent_arg_corruption
                completed &= checked.valid
            if item.get("patch_spec"):
                passed = reply.ok and evaluate_patch(reply.content, item["patch_spec"]).passed
                result["patches"][trial_id] = passed
                completed &= passed
            row = tracker.record(now, tier, usage, cost, completed, estimated=estimated)
            row.update(trial=trial_id, ok=reply.ok, status_code=reply.status_code,
                       ttft_ms=reply.ttft_ms, total_ms=reply.total_ms)
            append_row(evidence / f"{tier}.jsonl", row)
            rows.append(row)
            if reply.ok:
                if reply.ttft_ms is not None:
                    ttft.append(reply.ttft_ms)
                duration.append(reply.total_ms)
            if estimated or not reply.ok:
                result["complete"] = False
                break
    result.update(completed=sum(row["completed"] for row in rows),
                  ttft_ms=median(ttft) if ttft else None, total_ms=median(duration) if duration else None,
                  cost_per_completed_task_usd=cost_per_completed_task(rows))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("eval")
    run.add_argument("--tier", choices=TIERS, default="tier0")
    run.add_argument("--max-tier", choices=TIERS, default="tier0")
    run.add_argument("--live", action="store_true")
    run.add_argument("--task-id", required=True)
    run.add_argument("--evidence", type=Path, required=True)
    run.add_argument("--local-url", default="http://127.0.0.1:11434/v1")
    report = sub.add_parser("report")
    report.add_argument("--evidence", type=Path, required=True)
    report.add_argument("--nano-replaces", choices=("tier0", "tier2", "tier3"), required=True)
    report.add_argument("--flash-replaces", choices=("tier0", "tier1", "tier3"), required=True)
    args = parser.parse_args()
    try:
        if args.command == "report":
            results = {tier: json.loads((args.evidence / f"{tier}.json").read_text(encoding="utf-8"))
                       for tier in TIERS}
            print(render_comparison(results, {"tier1": args.nano_replaces, "tier2": args.flash_replaces}))
            return 0
        args.evidence.mkdir(parents=True, exist_ok=True, mode=0o700)
        with (args.evidence / f"{args.tier}.json").open("x", encoding="utf-8") as out:
            result = run_eval(args.tier, args.max_tier, args.evidence, SpendTracker(args.task_id),
                              local_url=args.local_url, live=args.live)
            print(json.dumps(result, indent=2), file=out)
        return 0 if result["complete"] else 1
    except (ValueError, KeyError, OSError) as exc:
        parser.exit(1, f"Pi Eval: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
