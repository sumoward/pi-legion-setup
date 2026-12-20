"""Prompt 8 Basalt vs Ollama benchmark runner and CLI."""

from __future__ import annotations

import argparse
import json
import math
import pathlib
import statistics
import sys
from datetime import datetime, timezone
from typing import Any, Callable

from benchmarks.basalt import strata
from benchmarks.basalt.client import (
    CompletionMetrics,
    check_endpoint_health,
    stream_chat_completion,
    validate_loopback_url,
)
from benchmarks.basalt.evaluators import (
    evaluate_patch,
    expand_tool_suite,
    validate_tool_call,
)
from benchmarks.basalt.gate import evaluate_gate, render_markdown_report
from benchmarks.basalt.thermal import run_thermal_soak, sample_nvidia_smi

DEFAULT_CORPUS_PATH = pathlib.Path(__file__).resolve().parent / "corpus.json"

PROFILES: dict[str, dict[str, str]] = {
    "basalt-drafter-on": {
        "backend": "basalt",
        "base_url": "http://127.0.0.1:8080/v1",
        "model": "qwen4",
        "drafter": "on",
        "api_key": "basalt",
    },
    "basalt-drafter-off": {
        "backend": "basalt",
        "base_url": "http://127.0.0.1:8080/v1",
        "model": "qwen4",
        "drafter": "off",
        "api_key": "basalt",
    },
    "ollama-9b": {
        "backend": "ollama",
        "base_url": "http://127.0.0.1:11434/v1",
        "model": "qwen3.5:9b",
        "drafter": "n/a",
        "api_key": "ollama",
    },
    "ollama-27b": {
        "backend": "ollama",
        "base_url": "http://127.0.0.1:11434/v1",
        "model": "qwen3.8:27b",
        "drafter": "n/a",
        "api_key": "ollama",
    },
}


def load_corpus(path: pathlib.Path = DEFAULT_CORPUS_PATH) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return round(ordered[0], 3)
    rank = (pct / 100.0) * (len(ordered) - 1)
    lo = math.floor(rank)
    hi = math.ceil(rank)
    if lo == hi:
        return round(ordered[lo], 3)
    frac = rank - lo
    return round(ordered[lo] + frac * (ordered[hi] - ordered[lo]), 3)


def _median(values: list[float]) -> float | None:
    if not values:
        return None
    return round(statistics.median(values), 3)


def build_context_prompt(target_tokens: int, needle: str, chars_per_token: int = 4) -> str:
    """Build deterministic haystack prompt of ~target_tokens with an embedded needle."""
    filler_line = "LOG_ENTRY service=pi-swarm status=ok queue=local-only check=loopback\n"
    target_chars = max(256, target_tokens * chars_per_token)
    needle_block = f"\nNEEDLE_MARKER: The benchmark verification code for {target_tokens} is {needle}.\n"
    budget = max(0, target_chars - len(needle_block) - 160)
    repeats = max(1, budget // len(filler_line))
    half = repeats // 2
    haystack = (filler_line * half) + needle_block + (filler_line * (repeats - half))
    return (
        f"Read the log below and reply with ONLY the exact verification code after "
        f"'verification code for {target_tokens} is'.\n\n{haystack}"
    )


def run_corpus_benchmark(
    corpus: dict[str, Any],
    *,
    base_url: str,
    model: str,
    api_key: str,
    runs_per_prompt: int | None = None,
    timeout_sec: float = 180.0,
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    """Run fixed 10-prompt corpus x3 at temperature 0, capturing timings and patch correctness."""
    runs = runs_per_prompt if runs_per_prompt is not None else int(corpus.get("runs_per_prompt", 3))
    temperature = float(corpus.get("temperature", 0.0))

    raw_runs: list[dict[str, Any]] = []
    ttfts: list[float] = []
    prefills: list[float] = []
    decodes: list[float] = []
    effectives: list[float] = []
    silent_corruptions = 0
    corpus_tool_total = 0
    corpus_tool_valid = 0

    patch_per_prompt: dict[str, bool] = {}
    patch_details: list[dict[str, Any]] = []

    for item in corpus["prompts"]:
        pid = item["id"]
        messages = [
            {"role": "system", "content": item["system"]},
            {"role": "user", "content": item["prompt"]},
        ]
        tools = item.get("tools")
        prompt_patch_passes = 0
        prompt_patch_runs = 0

        for run_idx in range(1, runs + 1):
            metrics: CompletionMetrics = stream_chat_completion(
                base_url,
                model,
                messages,
                temperature=temperature,
                max_tokens=int(item.get("max_tokens", 256)),
                tools=tools,
                api_key=api_key,
                timeout_sec=timeout_sec,
            )
            record: dict[str, Any] = {
                "prompt_id": pid,
                "category": item["category"],
                "run_index": run_idx,
                "ok": metrics.ok,
                "status_code": metrics.status_code,
                "ttft_ms": metrics.ttft_ms,
                "total_ms": metrics.total_ms,
                "prompt_tokens": metrics.prompt_tokens,
                "completion_tokens": metrics.completion_tokens,
                "prefill_tok_s": metrics.prefill_tok_s,
                "decode_tok_s": metrics.decode_tok_s,
                "effective_tok_s": metrics.effective_tok_s,
                "usage_estimated": metrics.usage_estimated,
                "error": metrics.error,
            }

            if metrics.ok:
                if metrics.ttft_ms is not None:
                    ttfts.append(metrics.ttft_ms)
                if metrics.prefill_tok_s is not None:
                    prefills.append(metrics.prefill_tok_s)
                if metrics.decode_tok_s is not None:
                    decodes.append(metrics.decode_tok_s)
                if metrics.effective_tok_s is not None:
                    effectives.append(metrics.effective_tok_s)

            if item.get("expected_tool") and tools:
                corpus_tool_total += 1
                t_eval = validate_tool_call(metrics.tool_calls, tools[0], item["expected_tool"])
                record["tool_eval"] = {
                    "valid": t_eval.valid,
                    "schema_valid": t_eval.schema_valid,
                    "silent_arg_corruption": t_eval.silent_arg_corruption,
                    "reason": t_eval.reason,
                }
                if t_eval.valid:
                    corpus_tool_valid += 1
                if t_eval.silent_arg_corruption:
                    silent_corruptions += 1

            if item.get("patch_spec"):
                prompt_patch_runs += 1
                p_eval = (
                    evaluate_patch(metrics.content, item["patch_spec"])
                    if metrics.ok
                    else None
                )
                passed = bool(p_eval and p_eval.passed)
                if passed:
                    prompt_patch_passes += 1
                record["patch_eval"] = (
                    {
                        "passed": p_eval.passed,
                        "applied": p_eval.applied,
                        "mode": p_eval.mode,
                        "error": p_eval.error,
                    }
                    if p_eval
                    else {"passed": False, "applied": False, "mode": "error", "error": metrics.error}
                )

            raw_runs.append(record)

        if item.get("patch_spec"):
            # Require all runs at temp 0 to pass for the prompt to be considered reliably passing.
            all_passed = prompt_patch_runs > 0 and prompt_patch_passes == prompt_patch_runs
            patch_per_prompt[pid] = all_passed
            patch_details.append(
                {
                    "prompt_id": pid,
                    "runs_passed": prompt_patch_passes,
                    "runs_total": prompt_patch_runs,
                    "passed": all_passed,
                }
            )

    summary = {
        "prompt_count": len(corpus["prompts"]),
        "runs_per_prompt": runs,
        "total_runs": len(raw_runs),
        "ok_runs": sum(1 for r in raw_runs if r["ok"]),
        "failed_runs": sum(1 for r in raw_runs if not r["ok"]),
        "ttft_ms_median": _median(ttfts),
        "ttft_ms_p95": _percentile(ttfts, 95),
        "prefill_tok_s_median": _median(prefills),
        "decode_tok_s_median": _median(decodes),
        "effective_tok_s_median": _median(effectives),
        "corpus_tool_valid": corpus_tool_valid,
        "corpus_tool_total": corpus_tool_total,
        "silent_arg_corruption": silent_corruptions,
    }
    patch_total = len(patch_per_prompt)
    patch_passed = sum(1 for ok in patch_per_prompt.values() if ok)
    patch_suite = {
        "total": patch_total,
        "passed": patch_passed,
        "pass_rate": round(patch_passed / patch_total, 4) if patch_total > 0 else None,
        "per_prompt": patch_per_prompt,
        "details": patch_details,
    }
    return summary, raw_runs, patch_suite


def run_tool_suite(
    corpus: dict[str, Any],
    *,
    base_url: str,
    model: str,
    api_key: str,
    total_trials: int = 100,
    timeout_sec: float = 120.0,
) -> dict[str, Any]:
    """Run 100 deterministic tool-call trials checking schema validity and silent corruption."""
    trials = expand_tool_suite(corpus, total_trials=total_trials)
    valid = 0
    schema_invalid = 0
    silent_arg_corruption = 0
    request_errors = 0
    failures: list[dict[str, Any]] = []

    system_msg = (
        "You are a coding agent. Always invoke the requested tool with the exact arguments specified."
    )
    for trial in trials:
        messages = [
            {"role": "system", "content": system_msg},
            {"role": "user", "content": trial["prompt"]},
        ]
        metrics = stream_chat_completion(
            base_url,
            model,
            messages,
            temperature=0.0,
            max_tokens=192,
            tools=trial["tools"],
            api_key=api_key,
            timeout_sec=timeout_sec,
        )
        if not metrics.ok:
            request_errors += 1
            failures.append(
                {
                    "trial_index": trial["trial_index"],
                    "template_id": trial["template_id"],
                    "reason": f"request failed: {metrics.error}",
                }
            )
            continue

        res = validate_tool_call(metrics.tool_calls, trial["tools"][0], trial["expected_tool"])
        if res.valid:
            valid += 1
        else:
            if res.silent_arg_corruption:
                silent_arg_corruption += 1
            else:
                schema_invalid += 1
            failures.append(
                {
                    "trial_index": trial["trial_index"],
                    "template_id": trial["template_id"],
                    "silent_arg_corruption": res.silent_arg_corruption,
                    "reason": res.reason,
                }
            )

    total = len(trials)
    return {
        "total": total,
        "valid": valid,
        "success_rate": round(valid / total, 4) if total > 0 else None,
        "schema_invalid": schema_invalid,
        "silent_arg_corruption": silent_arg_corruption,
        "request_errors": request_errors,
        "failures": failures[:25],
    }


def run_context_sweep(
    context_lengths: list[int],
    *,
    base_url: str,
    model: str,
    api_key: str,
    chars_per_token: int = 4,
    timeout_sec: float = 300.0,
    gpu_sampler: Callable[[], dict[str, Any]] = sample_nvidia_smi,
) -> dict[str, Any]:
    """Run 8K / 32K / 64K / 128K context-length sweep with needle recall and VRAM check."""
    results: list[dict[str, Any]] = []
    for ctx_len in context_lengths:
        needle = f"BASALT-CTX-{ctx_len}-OK"
        prompt = build_context_prompt(ctx_len, needle, chars_per_token=chars_per_token)
        metrics = stream_chat_completion(
            base_url,
            model,
            [
                {"role": "system", "content": "Return only the exact verification code requested."},
                {"role": "user", "content": prompt},
            ],
            temperature=0.0,
            max_tokens=64,
            api_key=api_key,
            timeout_sec=timeout_sec,
        )
        gpu = gpu_sampler()
        min_expected_tokens = int(ctx_len * 0.9)
        tokens_met = metrics.ok and (metrics.prompt_tokens >= min_expected_tokens)
        results.append(
            {
                "target_tokens": ctx_len,
                "ok": metrics.ok,
                "tokens_met": tokens_met,
                "status_code": metrics.status_code,
                "needle_expected": needle,
                "needle_found": metrics.ok and tokens_met and (needle in metrics.content),
                "prompt_tokens": metrics.prompt_tokens,
                "ttft_ms": metrics.ttft_ms,
                "prefill_tok_s": metrics.prefill_tok_s,
                "decode_tok_s": metrics.decode_tok_s,
                "vram_used_mib": gpu.get("vram_used_mib") if gpu.get("ok") else None,
                "error": metrics.error,
            }
        )
    return {"status": "completed", "results": results}


def run_profile_benchmark(
    profile_id: str,
    *,
    out_dir: pathlib.Path,
    corpus_path: pathlib.Path = DEFAULT_CORPUS_PATH,
    base_url: str | None = None,
    model: str | None = None,
    backend: str | None = None,
    drafter: str | None = None,
    api_key: str | None = None,
    runs_per_prompt: int | None = None,
    tool_trials: int = 100,
    context_lengths: list[int] | None = None,
    context_chars_per_token: int = 4,
    skip_context: bool = False,
    thermal_minutes: float = 15.0,
    thermal_interval_sec: float = 5.0,
    skip_thermal: bool = False,
    machine_label: str = "Lenovo Legion",
    gpu_sampler: Callable[[], dict[str, Any]] = sample_nvidia_smi,
    strata_trial: bool = False,
) -> dict[str, Any]:
    """Execute the full benchmark suite for a single engine profile and write evidence JSON."""
    if strata_trial and corpus_path != DEFAULT_CORPUS_PATH:
        raise ValueError("Strata trial uses the fixed Prompt 8 corpus")
    if profile_id == strata.PROFILE:
        if not strata_trial or any(value is not None for value in (base_url, model, backend, drafter, api_key)):
            raise ValueError("pinned Strata requires --strata-trial and does not allow target overrides")
        pin = strata.pin()
        base_url, model, backend, drafter = "http://127.0.0.1:8081/v1", pin["model"], "strata", "off"
    elif backend == "strata" or (strata_trial and (profile_id not in PROFILES or
                                  any(value is not None for value in (base_url, model, backend, drafter, api_key)))):
        raise ValueError("Strata trial comparisons require the fixed benchmark profiles")
    defaults = PROFILES.get(profile_id, {})
    eff_base_url = base_url or defaults.get("base_url")
    eff_model = model or defaults.get("model")
    eff_backend = backend or defaults.get("backend", "basalt")
    eff_drafter = drafter or defaults.get("drafter", "n/a")
    eff_api_key = api_key or defaults.get("api_key", "local")

    if not eff_base_url or not eff_model:
        raise ValueError(f"Unknown profile {profile_id!r}; pass --base-url and --model")
    validate_loopback_url(eff_base_url)

    corpus = load_corpus(corpus_path)
    out_dir.mkdir(parents=True, exist_ok=True)

    health = (check_endpoint_health(eff_base_url, eff_backend, expected_model=eff_model)
              if eff_backend == "strata" else check_endpoint_health(eff_base_url, eff_backend))
    if strata_trial and not health["ok"]:
        raise ValueError(f"{profile_id} health probe failed: {health['url']}")
    corpus_summary, corpus_runs, patch_suite = run_corpus_benchmark(
        corpus,
        base_url=eff_base_url,
        model=eff_model,
        api_key=eff_api_key,
        runs_per_prompt=runs_per_prompt,
    )
    tool_suite = run_tool_suite(
        corpus,
        base_url=eff_base_url,
        model=eff_model,
        api_key=eff_api_key,
        total_trials=tool_trials,
    )

    if skip_context:
        context_sweep: dict[str, Any] = {"status": "skipped", "results": []}
    else:
        lengths = context_lengths if context_lengths is not None else list(corpus.get("context_lengths") or [8192, 32768, 65536, 131072])
        context_sweep = run_context_sweep(
            lengths,
            base_url=eff_base_url,
            model=eff_model,
            api_key=eff_api_key,
            chars_per_token=context_chars_per_token,
            gpu_sampler=gpu_sampler,
        )

    if skip_thermal:
        thermal_soak: dict[str, Any] = {"status": "skipped"}
    else:
        soak_prompts = [p for p in corpus["prompts"] if p["category"] in ("reasoning", "coding")]
        if not soak_prompts:
            soak_prompts = corpus["prompts"][:1]

        def _soak_step(iteration: int) -> dict[str, Any]:
            p = soak_prompts[iteration % len(soak_prompts)]
            m = stream_chat_completion(
                eff_base_url,
                eff_model,
                [
                    {"role": "system", "content": p["system"]},
                    {"role": "user", "content": p["prompt"]},
                ],
                temperature=0.0,
                max_tokens=int(p.get("max_tokens", 256)),
                api_key=eff_api_key,
            )
            return {"ok": m.ok, "decode_tok_s": m.decode_tok_s, "error": m.error}

        thermal_csv = out_dir / f"thermal-{profile_id}.csv"
        thermal_soak = run_thermal_soak(
            _soak_step,
            thermal_csv,
            duration_sec=max(0.0, thermal_minutes * 60.0),
            sample_interval_sec=thermal_interval_sec,
            gpu_sampler=gpu_sampler,
        )

    result = {
        "schema_version": 1,
        "profile_id": profile_id,
        "backend": eff_backend,
        "base_url": eff_base_url,
        "model": eff_model,
        "drafter": eff_drafter,
        "machine": machine_label,
        "corpus_id": corpus.get("corpus_id"),
        "recorded_at_utc": datetime.now(timezone.utc).isoformat(),
        "health": health,
        "corpus_summary": corpus_summary,
        "tool_suite": tool_suite,
        "patch_suite": patch_suite,
        "context_sweep": context_sweep,
        "thermal_soak": thermal_soak,
        "corpus_runs": corpus_runs,
    }
    if strata_trial and profile_id in (strata.PROFILE, strata.BASELINE):
        result["hard_tasks"] = strata.run_hard_tasks(eff_base_url, eff_model, eff_api_key)
    if profile_id == strata.PROFILE:
        result["strata_pin"] = pin

    target_file = out_dir / f"{profile_id}.json"
    target_file.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return result


def generate_report_from_dir(
    evidence_dir: pathlib.Path,
    *,
    corpus_path: pathlib.Path = DEFAULT_CORPUS_PATH,
    candidate_id: str | None = None,
    baseline_ids: list[str] | None = None,
    machine_label: str = "Lenovo Legion",
    mode_label: str = "live",
    strata_trial: bool = False,
) -> tuple[dict[str, Any], str]:
    """Load saved per-profile JSON files, evaluate Prompt 8 gate, and write report.md + verdict.json."""
    if strata_trial:
        if candidate_id is not None or baseline_ids is not None or corpus_path != DEFAULT_CORPUS_PATH:
            raise ValueError("Strata trial uses the fixed Prompt 8 corpus, candidate and comparisons")
        candidate_id, baseline_ids = strata.PROFILE, strata.OLLAMA
    elif candidate_id == strata.PROFILE:
        raise ValueError("the pinned Strata candidate requires --strata-trial")
    corpus = load_corpus(corpus_path)
    targets: dict[str, dict[str, Any]] = {}
    for path in sorted(evidence_dir.glob("*.json")):
        if path.name == "verdict.json":
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and "profile_id" in data and "corpus_summary" in data:
            targets[str(data["profile_id"])] = data

    gate_result = evaluate_gate(
        targets,
        corpus.get("gate_thresholds"),
        candidate_id=candidate_id,
        baseline_ids=baseline_ids,
        expected_corpus_id=corpus.get("corpus_id"),
    )
    if strata_trial:
        strata.trial_gate(targets, gate_result)
    report_md = render_markdown_report(
        targets,
        gate_result,
        machine_label=machine_label,
        mode_label=mode_label,
    )
    (evidence_dir / "verdict.json").write_text(json.dumps(gate_result, indent=2) + "\n", encoding="utf-8")
    (evidence_dir / "report.md").write_text(report_md, encoding="utf-8")
    return gate_result, report_md


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m benchmarks.basalt",
        description="Prompt 8 Basalt vs Ollama 9B/27B benchmark harness (loopback-only).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    run_p = sub.add_parser("run", help="Benchmark a single engine profile and save evidence JSON.")
    run_p.add_argument(
        "--profile",
        required=True,
        help=f"Profile name ({', '.join(PROFILES.keys())}) or custom ID with --base-url and --model.",
    )
    run_p.add_argument("--out-dir", required=True, type=pathlib.Path, help="Evidence output directory.")
    run_p.add_argument("--corpus", default=DEFAULT_CORPUS_PATH, type=pathlib.Path)
    run_p.add_argument("--base-url", default=None, help="Override loopback OpenAI-compatible base URL.")
    run_p.add_argument("--model", default=None, help="Override model ID.")
    run_p.add_argument("--backend", choices=["basalt", "ollama"], default=None)
    run_p.add_argument("--drafter", choices=["on", "off", "n/a"], default=None)
    run_p.add_argument("--runs-per-prompt", type=int, default=None, help="Default from corpus (3).")
    run_p.add_argument("--tool-trials", type=int, default=100, help="Tool-call trials (default 100).")
    run_p.add_argument(
        "--context-lengths",
        default=None,
        help="Comma-separated context token targets (default: 8192,32768,65536,131072).",
    )
    run_p.add_argument("--skip-context", action="store_true", help="Skip 8/32/64/128K context sweep.")
    run_p.add_argument("--thermal-minutes", type=float, default=15.0, help="Thermal soak duration (default 15).")
    run_p.add_argument("--thermal-interval", type=float, default=5.0, help="GPU sample interval seconds.")
    run_p.add_argument("--skip-thermal", action="store_true", help="Skip 15-minute thermal soak.")
    run_p.add_argument("--machine-label", default="Lenovo Legion", help="Machine label recorded in evidence.")
    run_p.add_argument("--strata-trial", action="store_true", help="Run the opt-in pinned Strata comparison.")

    rep_p = sub.add_parser("report", help="Compute Prompt 8 gate verdict and results table from evidence dir.")
    rep_p.add_argument("--evidence-dir", required=True, type=pathlib.Path, help="Directory with profile JSONs.")
    rep_p.add_argument("--corpus", default=DEFAULT_CORPUS_PATH, type=pathlib.Path)
    rep_p.add_argument("--candidate", default=None, help="Basalt profile ID (default: basalt-drafter-on).")
    rep_p.add_argument("--baselines", default=None, help="Comma-separated Ollama baseline profile IDs.")
    rep_p.add_argument("--machine-label", default="Lenovo Legion")
    rep_p.add_argument("--mode-label", default="live")
    rep_p.add_argument("--strata-trial", action="store_true", help="Apply the Prompt 10 evidence gate.")
    rep_p.add_argument("--no-fail-exit", action="store_true", help="Exit 0 even if verdict is REJECT/INCOMPLETE.")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "run":
        ctx_lengths = (
            [int(x.strip()) for x in args.context_lengths.split(",") if x.strip()]
            if args.context_lengths
            else None
        )
        res = run_profile_benchmark(
            args.profile,
            out_dir=args.out_dir,
            corpus_path=args.corpus,
            base_url=args.base_url,
            model=args.model,
            backend=args.backend,
            drafter=args.drafter,
            runs_per_prompt=args.runs_per_prompt,
            tool_trials=args.tool_trials,
            context_lengths=ctx_lengths,
            skip_context=args.skip_context,
            thermal_minutes=args.thermal_minutes,
            thermal_interval_sec=args.thermal_interval,
            skip_thermal=args.skip_thermal,
            machine_label=args.machine_label,
            strata_trial=args.strata_trial,
        )
        cs = res["corpus_summary"]
        ts = res["tool_suite"]
        ps = res["patch_suite"]
        print(
            f"[DONE] {args.profile}: effective={cs['effective_tok_s_median']} tok/s, "
            f"decode={cs['decode_tok_s_median']} tok/s, ttft={cs['ttft_ms_median']} ms, "
            f"tools={ts['valid']}/{ts['total']} (corrupt={ts['silent_arg_corruption']}), "
            f"patches={ps['passed']}/{ps['total']} -> {args.out_dir / (args.profile + '.json')}"
        )
        return 0 if cs["failed_runs"] == 0 else 1

    if args.command == "report":
        baselines = (
            [x.strip() for x in args.baselines.split(",") if x.strip()]
            if args.baselines
            else None
        )
        verdict, report_md = generate_report_from_dir(
            args.evidence_dir,
            corpus_path=args.corpus,
            candidate_id=args.candidate,
            baseline_ids=baselines,
            machine_label=args.machine_label,
            mode_label=args.mode_label,
            strata_trial=args.strata_trial,
        )
        print(report_md)
        if args.no_fail_exit:
            return 0
        if verdict["verdict"] in ("ADOPT", "ELIGIBLE"):
            return 0
        if verdict["verdict"] == "REJECT":
            return 1
        return 2

    return 2


if __name__ == "__main__":
    sys.exit(main())
