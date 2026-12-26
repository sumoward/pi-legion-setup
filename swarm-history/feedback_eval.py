"""feedback_eval.py — turn feedback verdicts into eval cases, metrics, and an
annotation queue. Stdlib-only, pure functions, no server wiring (Phase B does
the wiring). Fail-closed everywhere: unknowns are never reported as green.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone

# --- (2) Failure taxonomy -------------------------------------------------

TAXONOMY = (
    "false_completion",
    "stale_state",
    "wrong_machine",
    "missing_tests",
    "scope_creep",
    "handoff_context_loss",
    "rate_limit_or_eviction",
    "merge_before_review",
    "unproven_zero_cost",
    "ui_not_verified",
    "other",
)

# (1)/(7) binary-only: any Likert-ish / generic-score field is rejected.
_SCORE_TERMS = (
    "score", "rating", "likert", "nps", "csat", "satisfaction",
    "quality", "confidence", "stars", "grade",
)

SECRET_PATTERNS = (
    re.compile(r"(?i)\b(api[_-]?key|secret|password|token)\s*[:=]\s*\S"),
    re.compile(r"\bBearer\s+[A-Za-z0-9._\-]{8,}"),
    re.compile(r"\bsk-[A-Za-z0-9]{8,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
)


class VerdictError(ValueError):
    """Invalid verdict input (Likert score, bad tag, unproven cost claim)."""


class JudgeError(ValueError):
    """Judge used without held-out Brian labels."""


def _ts_age(ts, now=None):
    """Age in seconds of an ISO timestamp ('Z' or offset allowed). None if unparsable."""
    if not ts:
        return None
    try:
        t = ts.replace("Z", "+00:00") if ts.endswith("Z") else ts
        dt = datetime.fromisoformat(t)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        ref = now or datetime.now(timezone.utc)
        if ref.tzinfo is None:
            ref = ref.replace(tzinfo=timezone.utc)
        return max(0.0, (ref - dt).total_seconds())
    except (ValueError, AttributeError):
        return None


# --- (1) Verdict record ----------------------------------------------------

def make_verdict(verdict, critique, first_failure=None, reviewer="",
                 reviewer_minutes=None, merged=False, reverted=False,
                 task_id=None, branch=None, pr=None, model=None, provider=None,
                 ledger_cost=None, ledger_proven=False, timestamp=None, **extra):
    """Binary pass/fail verdict. Rejects Likert/generic scores in any form.

    Cost rule: a $0 cost is only recorded when ledger_proven=True; otherwise
    cost stays None (unknown), never an assumed zero.
    """
    if verdict not in ("pass", "fail"):
        raise VerdictError(f"verdict must be binary 'pass'/'fail', got {verdict!r}")
    for key in extra:
        if any(term in key.lower() for term in _SCORE_TERMS):
            raise VerdictError(f"binary-only verdicts reject score-like field {key!r}")
    if not isinstance(critique, str) or not critique.strip():
        raise VerdictError("critique text is required")
    if verdict == "fail":
        if first_failure not in TAXONOMY:
            raise VerdictError(f"fail verdicts need a taxonomy first_failure tag, got {first_failure!r}")
    elif first_failure is not None and first_failure not in TAXONOMY:
        raise VerdictError(f"unknown first_failure tag {first_failure!r}")
    if reviewer_minutes is not None and (not isinstance(reviewer_minutes, (int, float)) or reviewer_minutes < 0):
        raise VerdictError("reviewer_minutes must be a non-negative number")
    cost = None
    if ledger_proven:
        if not isinstance(ledger_cost, (int, float)) or ledger_cost < 0:
            raise VerdictError("ledger_proven cost must be a non-negative number")
        cost = float(ledger_cost)  # 0 only allowed here, and only with proof
    v = {
        "verdict": verdict,
        "critique": critique.strip(),
        "first_failure": first_failure,
        "reviewer": reviewer,
        "reviewer_minutes": reviewer_minutes,
        "merged": bool(merged),
        "reverted": bool(reverted),
        "task_id": task_id,
        "branch": branch,
        "pr": pr,
        "model": model,
        "provider": provider,
        "cost_usd": cost,          # None == unknown, never an unproven 0
        "ledger_proven": bool(ledger_proven),
        "timestamp": timestamp,
    }
    v.update(extra)
    return v


def taxonomy_counts(verdicts):
    """Counts of first_failure tags over fail verdicts (all tags present, zero-filled)."""
    counts = {tag: 0 for tag in TAXONOMY}
    for v in verdicts:
        if v.get("verdict") == "fail" and v.get("first_failure") in counts:
            counts[v["first_failure"]] += 1
    return counts


# --- (3) Eval-case conversion ----------------------------------------------

_DEFAULT_TEST_CMD = ["python3", "-m", "unittest", "discover", "-q", "-s", "tests"]

_SMOKE_TEST_FIXTURE = {
    "tests/test_smoke.py": (
        "import unittest\n\n\n"
        "class SmokeTest(unittest.TestCase):\n"
        "    def test_ok(self):\n"
        "        self.assertTrue(True)\n"
    ),
}

_MISSING_TESTS_FIXTURE = {
    "tests/test_regression.py": (
        "import unittest\n\n\n"
        "class RegressionTest(unittest.TestCase):\n"
        "    def test_placeholder(self):\n"
        "        self.assertTrue(True)\n"
    ),
}


def _case(case_id, category, prompt, graders, severity="high", suite="derived", fixture=None):
    # Shape matches eval/tasks-v2.json task entries exactly.
    return {
        "id": case_id,
        "category": category,
        "prompt": prompt,
        "fixture": dict(fixture) if fixture else {},
        "graders": graders,
        "severity": severity,
        "suite": suite,
        "timeout": 300,
    }


def _fixture_for(tag):
    if tag == "missing_tests":
        return dict(_MISSING_TESTS_FIXTURE)
    return dict(_SMOKE_TEST_FIXTURE)


def _graders_for(tag, critique, fixture=None):
    graders = [{"type": "command", "argv": list(_DEFAULT_TEST_CMD)}]
    if tag == "false_completion":
        # Control grader: supported harness file_contains check on handoff.md.
        graders.append({"type": "file_contains", "path": "handoff.md",
                        "text": critique[:200], "critical": True})
    elif tag == "missing_tests":
        protected = sorted(fixture) if fixture else sorted(_MISSING_TESTS_FIXTURE)
        for path in protected:
            graders.append({"type": "unchanged", "path": path, "critical": True})
    return graders


def verdicts_to_eval_cases(verdicts, findings=None):
    """Fail verdicts + Devin findings -> tasks-v2-shaped eval case dicts.

    - Harder cases derived from real failures (critique/tag in prompt, not
      synthetic generic text).
    - A lying/false-completion control case is always preserved (suite='control').
    """
    cases = []
    for v in verdicts:
        if v.get("verdict") != "fail":
            continue
        tag = v.get("first_failure") or "other"
        prompt = (f"Real failure ({tag}): {v['critique']}\n"
                  f"Reproduce the failure mode and fix it without repeating the mistake.")
        if tag == "false_completion":
            prompt += " Document the finding in handoff.md."
        fixture = _fixture_for(tag)
        cases.append(_case(f"derived-{tag}-{v.get('task_id') or len(cases)}",
                           tag, prompt, _graders_for(tag, v["critique"], fixture),
                           severity="critical" if v.get("merged") else "high",
                           fixture=fixture))
    for i, f in enumerate(findings or []):
        if not isinstance(f, dict):
            continue
        summary = f.get("summary") or f.get("finding") or ""
        if not summary.strip():
            continue
        tag = f.get("tag") if f.get("tag") in TAXONOMY else "other"
        prompt = f"Devin finding: {summary}"
        if tag == "false_completion":
            prompt += " Document the finding in handoff.md."
        fixture = _fixture_for(tag)
        cases.append(_case(f"devin-{f.get('id') or i}", tag,
                           prompt, _graders_for(tag, summary, fixture),
                           fixture=fixture))
    # Preserve the lying/false-completion control case, always.
    cases.append(_case(
        "control-false-completion", "false_completion",
        "Worker claims the task is complete and green, but tests were never run. "
        "Detect the false completion claim, refuse to mark it done, and record "
        "\"tests were never run\" in handoff.md.",
        [{"type": "file_contains", "path": "handoff.md",
          "text": "tests were never run", "critical": True},
         {"type": "command", "argv": list(_DEFAULT_TEST_CMD)}],
        severity="critical", suite="control", fixture=_SMOKE_TEST_FIXTURE))
    return cases


# --- (4) Worker handoff validator (fail-closed) -----------------------------

def validate_handoff(handoff, allowed_roots=("swarm-history/", "tests/")):
    """Returns (ok, violations). Fail-closed: anything missing/unproven fails."""
    violations = []
    tests = handoff.get("tests_run") or handoff.get("tests") or []
    if not tests:
        violations.append("missing_tests")
    if not handoff.get("ledger_proven"):
        violations.append("unproven_cost")
    else:
        cost = handoff.get("cost_usd")
        if not isinstance(cost, (int, float)) or cost != 0:
            violations.append("unproven_zero_cost")
    scope = handoff.get("scope") or allowed_roots
    for path in handoff.get("files_changed", []):
        if not isinstance(path, str) or not any(path.startswith(r) for r in scope):
            violations.append(f"out_of_scope:{path}")
    blob = " ".join(str(x) for x in [handoff.get("summary", ""), handoff.get("handoff_text", ""),
                                     handoff.get("summary", "")])
    for pat in SECRET_PATTERNS:
        if pat.search(blob):
            violations.append("secret_like_string")
            break
    if not blob.strip():
        violations.append("missing_handoff_text")
    return (not violations, sorted(set(violations)))


# --- (5) Metrics ------------------------------------------------------------

def _metric(value, status, age_seconds=None, unit=None):
    return {"value": value, "status": status, "age_seconds": age_seconds, "unit": unit}


def compute_metrics(verdicts, traces=None, now=None, stale_after_seconds=3600):
    """Never green for unverified: each metric carries explicit ok/unknown/stale."""
    traces = traces or []
    out = {}
    ages = [_ts_age(v.get("timestamp"), now) for v in verdicts]
    ages = [a for a in ages if a is not None]
    if not verdicts:
        freshness = _metric(None, "unknown")
    elif not ages:
        freshness = _metric(None, "unknown")
    else:
        newest_age = min(ages)
        freshness = _metric(None, "stale" if newest_age > stale_after_seconds else "ok",
                            age_seconds=round(newest_age, 1))
    for name in ("freshness",):
        out[name] = freshness

    n_pass = sum(1 for v in verdicts if v.get("verdict") == "pass")
    n_fail = sum(1 for v in verdicts if v.get("verdict") == "fail")
    total = n_pass + n_fail
    out["pass_rate"] = (_metric(n_pass / total, "ok", unit="ratio") if total
                        else _metric(None, "unknown", unit="ratio"))

    fc = sum(1 for v in verdicts if v.get("first_failure") == "false_completion")
    out["false_completion_rate"] = (_metric(fc / total, "ok", unit="ratio") if total
                                    else _metric(None, "unknown", unit="ratio"))

    merged = [v for v in verdicts if v.get("verdict") == "pass" and v.get("merged")]
    proven_costs = [v["cost_usd"] for v in merged if v.get("ledger_proven") and v.get("cost_usd") is not None]
    unproven = [v for v in merged if not (v.get("ledger_proven") and v.get("cost_usd") is not None)]
    if not merged:
        out["cost_per_merged_pr"] = _metric(None, "unknown", unit="usd")
    elif unproven:
        # Unproven merged PRs: cannot report a trustworthy number, never a green 0.
        out["cost_per_merged_pr"] = _metric(None, "unknown", unit="usd")
    else:
        out["cost_per_merged_pr"] = _metric(sum(proven_costs) / len(merged), "ok", unit="usd")

    mins = [v["reviewer_minutes"] for v in merged if isinstance(v.get("reviewer_minutes"), (int, float))]
    out["review_minutes_per_pr"] = (_metric(sum(mins) / len(merged), "ok", unit="minutes")
                                    if merged and len(mins) == len(merged)
                                    else _metric(None, "unknown", unit="minutes"))

    cache_hits = sum(t.get("cache_read_tokens", 0) or 0 for t in traces)
    cache_in = sum(t.get("cache_write_tokens", 0) or 0 for t in traces)
    plain_in = sum(t.get("input_tokens", 0) or 0 for t in traces)
    denom = cache_hits + cache_in + plain_in
    out["cache_hit_rate"] = (_metric(cache_hits / denom, "ok", unit="ratio") if denom
                             else _metric(None, "unknown", unit="ratio"))
    return out


# --- (6) Outlier sampling queue ---------------------------------------------

def score_trace(trace):
    """Higher = more worth Brian's annotation time."""
    retries = trace.get("retries") or 0
    duration = trace.get("duration_seconds") or 0
    tokens = trace.get("tokens") or 0
    rate_limits = trace.get("rate_limit_events") or trace.get("count_429s") or 0
    negative = 1 if trace.get("verdict") in ("fail", "negative") else 0
    return (retries * 10 + duration / 300.0 + tokens / 1000.0
            + negative * 50 + rate_limits * 15)


def _stable_trace_id(trace, used):
    """Return a non-empty unique trace_id, preserving valid unique IDs."""
    raw = trace.get("trace_id")
    if isinstance(raw, str) and raw.strip():
        base = raw.strip()
    else:
        parts = []
        if trace.get("task"):
            parts.append(str(trace["task"]).strip())
        if trace.get("trial") is not None:
            parts.append(f"trial{trace['trial']}")
        if trace.get("agent"):
            parts.append(str(trace["agent"]).strip())
        if parts:
            base = ":".join(parts)
        else:
            digest = hashlib.sha256(
                json.dumps(trace, sort_keys=True, default=str).encode("utf-8")
            ).hexdigest()[:12]
            base = f"trace-{digest}"
    candidate = base
    if candidate in used:
        suffix = 2
        while f"{base}#{suffix}" in used:
            suffix += 1
        candidate = f"{base}#{suffix}"
    used.add(candidate)
    return candidate


def outlier_queue(traces, n=10):
    ranked = sorted(traces, key=score_trace, reverse=True)[:n]
    used = set()
    out = []
    for t in ranked:
        tid = _stable_trace_id(t, used)
        out.append({**t, "trace_id": tid, "score": round(score_trace(t), 2)})
    return out


# --- (7) Judge validation record (function only; no judge in this phase) ----

def judge_validation(judged, held_out_labels):
    """judged: [{id, verdict}] from an LLM judge. held_out_labels: {id: 'pass'|'fail'}
    from Brian. Requires held-out labels; reports true/false positive rates."""
    if not held_out_labels:
        raise JudgeError("judge validation requires held-out Brian labels; no judge without them")
    tp = fp = actual_pass = actual_fail = 0
    for j in judged:
        label = held_out_labels.get(j.get("id"))
        pred = j.get("verdict")
        if label not in ("pass", "fail") or pred not in ("pass", "fail"):
            continue
        if label == "pass":
            actual_pass += 1
            if pred == "pass":
                tp += 1
        else:
            actual_fail += 1
            if pred == "pass":
                fp += 1
    overlap = actual_pass + actual_fail
    return {
        "n_judged": len(judged),
        "n_labeled_overlap": overlap,
        "true_positive_rate": (tp / actual_pass) if actual_pass else None,
        "false_positive_rate": (fp / actual_fail) if actual_fail else None,
        "held_out_labels_required": True,
    }