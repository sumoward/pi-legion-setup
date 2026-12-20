"""Prompt 8 gate verdict logic and Markdown results table reporter."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any


DEFAULT_THRESHOLDS = {
    "min_effective_speed_ratio": 2.0,
    "min_tool_success_rate": 0.95,
    "max_silent_arg_corruption": 0,
    "allow_patch_regression": False,
}


def _fmt_num(val: float | int | None, digits: int = 2, suffix: str = "") -> str:
    if val is None:
        return "UNVERIFIED"
    if isinstance(val, int) and digits == 0:
        return f"{val}{suffix}"
    return f"{val:.{digits}f}{suffix}"


def _pick_candidate(targets: dict[str, dict[str, Any]], candidate_id: str | None) -> str | None:
    if candidate_id is not None:
        return candidate_id if candidate_id in targets else None
    for preferred in ("basalt-drafter-on", "basalt-drafter-off"):
        if preferred in targets:
            return preferred
    for key, data in targets.items():
        if data.get("backend") == "basalt":
            return key
    return None


def _pick_baselines(
    targets: dict[str, dict[str, Any]],
    baseline_ids: list[str] | None,
) -> tuple[list[str], list[str]]:
    if baseline_ids is not None:
        present = [b for b in baseline_ids if b in targets]
        missing = [b for b in baseline_ids if b not in targets]
        return present, missing
    found = [b for b in ("ollama-9b", "ollama-27b") if b in targets]
    if found:
        return found, []
    return [k for k, v in targets.items() if v.get("backend") == "ollama"], []


def _corpus_completeness_error(profile_id: str, data: dict[str, Any]) -> str | None:
    cs = data.get("corpus_summary") or {}
    if cs.get("effective_tok_s_median") is None:
        return f"Effective speed missing for {profile_id}"
    prompt_count = cs.get("prompt_count")
    runs_per_prompt = cs.get("runs_per_prompt")
    total_runs = cs.get("total_runs")
    failed_runs = cs.get("failed_runs")
    if prompt_count is not None and int(prompt_count) < 10:
        return f"Corpus for {profile_id} has {prompt_count} prompts (< 10 required)"
    if runs_per_prompt is not None and int(runs_per_prompt) < 3:
        return f"Corpus for {profile_id} ran {runs_per_prompt} repeats/prompt (< 3 required)"
    if prompt_count is not None and runs_per_prompt is not None and total_runs is not None:
        expected_total = int(prompt_count) * int(runs_per_prompt)
        if int(total_runs) < expected_total:
            return f"Corpus for {profile_id} completed {total_runs}/{expected_total} runs"
    if failed_runs is not None and int(failed_runs) > 0:
        return f"Corpus for {profile_id} had {failed_runs} failed run(s)"
    return None


def evaluate_gate(
    targets: dict[str, dict[str, Any]],
    thresholds: dict[str, Any] | None = None,
    *,
    candidate_id: str | None = None,
    baseline_ids: list[str] | None = None,
    expected_corpus_id: str | None = None,
) -> dict[str, Any]:
    """Evaluate Prompt 8 Basalt adoption gate criteria across collected target results."""
    cfg = dict(DEFAULT_THRESHOLDS)
    if thresholds:
        cfg.update(thresholds)

    cand_key = _pick_candidate(targets, candidate_id)
    base_keys, missing_baselines = _pick_baselines(targets, baseline_ids)

    checks: list[dict[str, Any]] = []
    unverified: list[str] = []

    if cand_key is None:
        if candidate_id is not None:
            unverified.append(f"Requested candidate {candidate_id!r} not found in evidence directory")
        else:
            unverified.append("Missing Basalt candidate run (basalt-drafter-on or basalt-drafter-off)")
    if missing_baselines:
        unverified.append(f"Requested baseline(s) not found: {', '.join(missing_baselines)}")
    if not base_keys:
        unverified.append("Missing Ollama baseline run (ollama-9b and/or ollama-27b)")

    if cand_key is None or not base_keys or missing_baselines:
        return {
            "verdict": "INCOMPLETE",
            "candidate": cand_key,
            "baselines": base_keys,
            "thresholds": cfg,
            "checks": checks,
            "unverified": unverified,
        }

    # Verify corpus_id consistency across compared profiles
    compared_keys = [cand_key, *base_keys]
    corpus_ids = {k: targets[k].get("corpus_id") for k in compared_keys}
    unique_corpora = set(corpus_ids.values())
    corpus_mismatch = False
    if len(unique_corpora) > 1:
        corpus_mismatch = True
        unverified.append(f"Mismatched corpus_id across compared profiles: {corpus_ids}")
    elif expected_corpus_id and unique_corpora != {expected_corpus_id}:
        corpus_mismatch = True
        unverified.append(
            f"Evidence corpus_id {corpus_ids} does not match expected {expected_corpus_id!r}"
        )

    cand = targets[cand_key]
    cand_speed = (cand.get("corpus_summary") or {}).get("effective_tok_s_median")
    cand_corpus_err = _corpus_completeness_error(cand_key, cand)
    if cand_corpus_err:
        unverified.append(cand_corpus_err)

    # 1. Effective speed >= 2x vs each present Ollama baseline (compare unrounded ratio)
    speed_ratios: dict[str, float | None] = {}
    speed_statuses: list[str] = []
    for bkey in base_keys:
        base_data = targets[bkey]
        base_speed = (base_data.get("corpus_summary") or {}).get("effective_tok_s_median")
        base_corpus_err = _corpus_completeness_error(bkey, base_data)
        if base_corpus_err:
            unverified.append(base_corpus_err)
        if cand_speed is None or base_speed is None or base_speed <= 0:
            speed_ratios[bkey] = None
            speed_statuses.append("UNVERIFIED")
        else:
            raw_ratio = cand_speed / base_speed
            speed_ratios[bkey] = round(raw_ratio, 3)
            if cand_corpus_err or base_corpus_err or corpus_mismatch:
                speed_statuses.append("UNVERIFIED")
            else:
                speed_statuses.append("PASS" if raw_ratio >= cfg["min_effective_speed_ratio"] else "FAIL")

    if "FAIL" in speed_statuses:
        speed_status = "FAIL"
    elif "UNVERIFIED" in speed_statuses or not speed_statuses:
        speed_status = "UNVERIFIED"
    else:
        speed_status = "PASS"

    checks.append(
        {
            "criterion": "effective_speed_ratio",
            "threshold": f">={cfg['min_effective_speed_ratio']:.2f}x",
            "measured": speed_ratios,
            "status": speed_status,
        }
    )

    # 2. Tool-call success >= 95% (requires >= 100 trials for PASS)
    tool_suite = cand.get("tool_suite") or {}
    tool_total = int(tool_suite.get("total") or 0)
    tool_valid = int(tool_suite.get("valid") or 0)
    if tool_total <= 0:
        tool_status = "UNVERIFIED"
        tool_rate = None
        unverified.append(f"Tool suite not run for {cand_key}")
    else:
        raw_tool_rate = tool_valid / tool_total
        tool_rate = round(raw_tool_rate, 4)
        if raw_tool_rate < cfg["min_tool_success_rate"]:
            tool_status = "FAIL"
        elif tool_total < 100:
            tool_status = "UNVERIFIED"
            unverified.append(f"Tool suite ran {tool_total} trials (< 100 required for formal gate)")
        elif corpus_mismatch:
            tool_status = "UNVERIFIED"
        else:
            tool_status = "PASS"

    checks.append(
        {
            "criterion": "tool_call_success_rate",
            "threshold": f">={cfg['min_tool_success_rate'] * 100:.0f}% (/100)",
            "measured": f"{tool_valid}/{tool_total} ({tool_rate * 100:.1f}%)" if tool_rate is not None else "UNVERIFIED",
            "status": tool_status,
        }
    )

    # 3. Zero silent argument corruption (across tool suite AND corpus tool prompts)
    corpus_corrupt = int((cand.get("corpus_summary") or {}).get("silent_arg_corruption") or 0)
    suite_corrupt = int(tool_suite.get("silent_arg_corruption") or 0) if tool_total > 0 else None
    if suite_corrupt is None:
        corrupt_status = "UNVERIFIED"
        total_corrupt = None
        unverified.append(f"Silent argument corruption check incomplete for {cand_key}")
    else:
        total_corrupt = suite_corrupt + corpus_corrupt
        corrupt_status = "PASS" if total_corrupt <= cfg["max_silent_arg_corruption"] else "FAIL"

    checks.append(
        {
            "criterion": "zero_silent_arg_corruption",
            "threshold": f"=={cfg['max_silent_arg_corruption']}",
            "measured": total_corrupt if total_corrupt is not None else "UNVERIFIED",
            "status": corrupt_status,
        }
    )

    # 4. No patch regression vs each present baseline
    cand_patch = cand.get("patch_suite") or {}
    cand_patch_total = int(cand_patch.get("total") or 0)
    cand_patch_passed = int(cand_patch.get("passed") or 0)
    cand_per_prompt = cand_patch.get("per_prompt") or {}

    patch_statuses: list[str] = []
    patch_details: dict[str, Any] = {}
    if cand_patch_total <= 0:
        patch_statuses.append("UNVERIFIED")
        unverified.append(f"Patch suite not run for {cand_key}")
    else:
        cand_rate = cand_patch_passed / cand_patch_total
        for bkey in base_keys:
            base_patch = targets[bkey].get("patch_suite") or {}
            base_total = int(base_patch.get("total") or 0)
            base_passed = int(base_patch.get("passed") or 0)
            base_per_prompt = base_patch.get("per_prompt") or {}
            if base_total <= 0:
                patch_statuses.append("UNVERIFIED")
                patch_details[bkey] = "baseline_unverified"
                unverified.append(f"Patch suite not run for {bkey}")
                continue
            base_rate = base_passed / base_total
            regressed_tasks = [
                pid
                for pid, b_ok in base_per_prompt.items()
                if b_ok and not cand_per_prompt.get(pid, False)
            ]
            regressed = (cand_rate < base_rate) or (bool(regressed_tasks) and not cfg["allow_patch_regression"])
            patch_details[bkey] = {
                "candidate": f"{cand_patch_passed}/{cand_patch_total}",
                "baseline": f"{base_passed}/{base_total}",
                "regressed_tasks": regressed_tasks,
            }
            patch_statuses.append("FAIL" if regressed else "PASS")

    if "FAIL" in patch_statuses:
        patch_status = "FAIL"
    elif "UNVERIFIED" in patch_statuses or not patch_statuses:
        patch_status = "UNVERIFIED"
    else:
        patch_status = "PASS"

    checks.append(
        {
            "criterion": "no_patch_regression",
            "threshold": "0 regressions & pass_rate >= baseline",
            "measured": patch_details if patch_details else "UNVERIFIED",
            "status": patch_status,
        }
    )

    # Record non-gate observational gaps (context sweep / thermal soak / missing drafter-off or 27B)
    for key, data in targets.items():
        ctx = data.get("context_sweep") or {}
        if ctx.get("status") != "completed":
            unverified.append(f"Context sweep (8/32/64/128K) not completed for {key}")
        th = data.get("thermal_soak") or {}
        if th.get("status") != "completed":
            unverified.append(f"15-minute thermal log not completed for {key}")
        elif float(th.get("target_duration_sec") or 0) < 900:
            unverified.append(f"Thermal soak for {key} ran {th.get('target_duration_sec')}s (< 900s formal target)")

    statuses = [c["status"] for c in checks]
    if "FAIL" in statuses:
        verdict = "REJECT"
    elif "UNVERIFIED" in statuses:
        verdict = "INCOMPLETE"
    else:
        verdict = "ADOPT"

    return {
        "verdict": verdict,
        "candidate": cand_key,
        "baselines": base_keys,
        "thresholds": cfg,
        "checks": checks,
        "unverified": unverified,
    }


def render_markdown_report(
    targets: dict[str, dict[str, Any]],
    gate_result: dict[str, Any],
    *,
    machine_label: str = "UNSPECIFIED",
    mode_label: str = "live",
) -> str:
    """Render the Prompt 8 benchmark results table and gate verdict in Markdown."""
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")
    lines: list[str] = [
        ("# Prompt 10 — Pinned Strata Trial Report" if gate_result.get("trial") == "strata"
         else "# Prompt 8 — Basalt Benchmark Gate Report"),
        "",
        f"- **Generated (UTC):** {now_str}",
        f"- **Machine:** {machine_label}",
        f"- **Run mode:** {mode_label}",
        f"- **Candidate:** `{gate_result.get('candidate') or 'NONE'}`",
        f"- **Baselines:** {', '.join(f'`{b}`' for b in gate_result.get('baselines') or []) or 'NONE'}",
        f"- **Gate Verdict:** **{gate_result['verdict']}**",
        "",
        "## 1. Engine Comparison (10-prompt corpus x3 @ temp 0)",
        "",
        "| Profile | Model | Drafter | TTFT med / p95 (ms) | Prefill (tok/s) | Decode (tok/s) | Effective (tok/s) | Tool /100 | Silent Corrupt | Patch |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]

    ordered_keys = sorted(targets.keys())
    for key in ordered_keys:
        t = targets[key]
        cs = t.get("corpus_summary") or {}
        ts = t.get("tool_suite") or {}
        ps = t.get("patch_suite") or {}

        ttft_cell = (
            f"{_fmt_num(cs.get('ttft_ms_median'), 1)} / {_fmt_num(cs.get('ttft_ms_p95'), 1)}"
            if cs.get("ttft_ms_median") is not None
            else "UNVERIFIED"
        )
        tool_total = int(ts.get("total") or 0)
        tool_valid = int(ts.get("valid") or 0)
        tool_cell = f"{tool_valid}/{tool_total} ({(tool_valid / tool_total) * 100:.1f}%)" if tool_total > 0 else "UNVERIFIED"
        corrupt_cell = (
            str(int(ts.get("silent_arg_corruption") or 0) + int(cs.get("silent_arg_corruption") or 0))
            if tool_total > 0
            else "UNVERIFIED"
        )
        patch_total = int(ps.get("total") or 0)
        patch_passed = int(ps.get("passed") or 0)
        patch_cell = f"{patch_passed}/{patch_total}" if patch_total > 0 else "UNVERIFIED"

        lines.append(
            f"| `{key}` | `{t.get('model', 'unknown')}` | {t.get('drafter', 'n/a')} | {ttft_cell} "
            f"| {_fmt_num(cs.get('prefill_tok_s_median'), 1)} | {_fmt_num(cs.get('decode_tok_s_median'), 1)} "
            f"| {_fmt_num(cs.get('effective_tok_s_median'), 1)} | {tool_cell} | {corrupt_cell} | {patch_cell} |"
        )

    lines.extend(
        [
            "",
            "## 2. Context Scaling (8K / 32K / 64K / 128K)",
            "",
            "| Profile | Target Tokens | Prompt Tokens | Status | Needle | TTFT (ms) | Prefill (tok/s) | Decode (tok/s) | VRAM Peak (MiB) |",
            "|---|---|---|---|---|---|---|---|---|",
        ]
    )
    any_ctx = False
    for key in ordered_keys:
        ctx = targets[key].get("context_sweep") or {}
        for row in ctx.get("results") or []:
            any_ctx = True
            tokens_met = row.get("tokens_met", True)
            if not row.get("ok"):
                status_cell = "FAIL"
            elif not tokens_met:
                status_cell = "FAIL (short context)"
            else:
                status_cell = "OK"
            lines.append(
                f"| `{key}` | {row.get('target_tokens')} | {_fmt_num(row.get('prompt_tokens'), 0)} | {status_cell} "
                f"| {'PASS' if row.get('needle_found') else 'FAIL'} | {_fmt_num(row.get('ttft_ms'), 1)} "
                f"| {_fmt_num(row.get('prefill_tok_s'), 1)} | {_fmt_num(row.get('decode_tok_s'), 1)} "
                f"| {_fmt_num(row.get('vram_used_mib'), 0)} |"
            )
    if not any_ctx:
        lines.append("| — | 8K–128K | — | UNVERIFIED | — | — | — | — | — |")

    lines.extend(
        [
            "",
            "## 3. 15-Minute Thermal & VRAM Soak",
            "",
            "| Profile | Status | Duration (s) | Temp min/max/final (C) | VRAM Peak (MiB) | Throttle Events | Decode Drift (%) |",
            "|---|---|---|---|---|---|---|",
        ]
    )
    for key in ordered_keys:
        th = targets[key].get("thermal_soak") or {}
        if th.get("status") != "completed":
            lines.append(f"| `{key}` | UNVERIFIED | — | — | — | — | — |")
        else:
            temp_cell = (
                f"{_fmt_num(th.get('temp_min_c'), 0)}/{_fmt_num(th.get('temp_max_c'), 0)}/{_fmt_num(th.get('temp_final_c'), 0)}"
                if th.get("temp_max_c") is not None
                else "no GPU"
            )
            lines.append(
                f"| `{key}` | completed | {_fmt_num(th.get('actual_duration_sec'), 1)} | {temp_cell} "
                f"| {_fmt_num(th.get('vram_peak_mib'), 0)} | {th.get('throttle_events', 0)} "
                f"| {_fmt_num(th.get('throughput_drift_pct'), 2, '%')} |"
            )

    lines.extend(
        [
            "",
            "## 4. Gate Verdict",
            "",
            "| Criterion | Gate Threshold | Measured | Status |",
            "|---|---|---|---|",
        ]
    )
    for chk in gate_result.get("checks") or []:
        lines.append(
            f"| `{chk['criterion']}` | {chk['threshold']} | `{chk['measured']}` | **{chk['status']}** |"
        )

    if gate_result.get("trial") == "strata":
        lines.extend(["", "ELIGIBLE is not adoption: review RAM, disk, thermals and single-pane cost before deciding."])

    if gate_result.get("unverified"):
        lines.extend(["", "## 5. Unverified / Incomplete Items", ""])
        for item in gate_result["unverified"]:
            lines.append(f"- {item}")

    lines.append("")
    return "\n".join(lines)
