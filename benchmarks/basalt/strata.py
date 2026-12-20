"""Deterministic lead/reviewer tasks and the additional Prompt 10 evidence gate."""
import json
from pathlib import Path

from benchmarks.basalt.client import stream_chat_completion


PIN_PATH = Path(__file__).resolve().parents[2] / "config/strata-trial.json"
PROFILE = "strata-iq3-xxs"
BASELINE = "basalt-drafter-on"
OLLAMA = ["ollama-9b", "ollama-27b"]
HARD_SUITE = "pi-swarm-strata-hard-v1"
HARD_TASKS = {
    "critical_path": (
        "Jobs: A (2 minutes, no dependencies), B (5, A), C (4, A), D (3, B and C), "
        "E (2, C), F (1, D and E). With unlimited workers, schedule ASAP. Now repeat if C takes 8 "
        "minutes instead. Return keys original_minutes, original_path, delayed_minutes, delayed_path. "
        "Paths are arrays of job IDs on the longest dependency chain.",
        {"original_minutes": 11, "original_path": ["A", "B", "D", "F"],
         "delayed_minutes": 14, "delayed_path": ["A", "C", "D", "F"]},
    ),
    "retry_review": (
        "A queue starts empty. A dedupe key is marked seen only after a successful commit. "
        "Process this ordered sequence of (key, worker outcome) pairs, skipping seen keys without "
        "calling the worker: (a,fail),(b,ok),(a,ok),(b,fail),(c,fail),(c,fail),(a,fail),(c,ok). "
        "Return attempted and committed arrays of keys in order, and skipped as an array of "
        "one-based positions in the input sequence.",
        {"attempted": ["a", "b", "a", "c", "c", "c"], "committed": ["b", "a", "c"],
         "skipped": [4, 7]},
    ),
    "release_triage": (
        "Release rules: deploy only if all checks passed on the current SHA, the reviewer approved "
        "that SHA, and the target is not frozen. A missing check or stale approval requires retry; "
        "a failed current check or a freeze requires hold regardless of other facts. "
        "Targets: A all green current, current approval, frozen; B all green previous, current "
        "approval, not frozen; C all green current, current approval, not frozen; D current failure, "
        "stale approval, not frozen; E all green current, stale approval, not frozen; F one current "
        "check missing, current approval, not frozen. Return deploy, retry and hold arrays, sorted.",
        {"deploy": ["C"], "retry": ["B", "E", "F"], "hold": ["A", "D"]},
    ),
    "rollback_review": (
        "Initial reservations are {'a': 3, 'b': 4} with capacity 10. Process these transactions "
        "in order; a transaction containing a missing key on release or exceeding capacity at "
        "any step rolls back in full. T1: release a, reserve c=7. T2: reserve d=3, release b. "
        "T3: release b, reserve e=5, release x. T4: release a, reserve f=6. "
        "Return committed (ordered transaction IDs), reservations (object), and free (integer).",
        {"committed": ["T2", "T4"], "reservations": {"d": 3, "f": 6}, "free": 1},
    ),
}


def pin():
    return json.loads(PIN_PATH.read_text(encoding="utf-8"))


def run_hard_tasks(base_url, model, api_key):
    per_task = {}
    for task, (prompt, expected) in HARD_TASKS.items():
        runs = []
        for _ in range(3):
            response = stream_chat_completion(base_url, model, [
                {"role": "system", "content": "Return only the requested JSON object without Markdown."},
                {"role": "user", "content": prompt},
            ], temperature=0, max_tokens=1024, api_key=api_key)
            try:
                correct = json.dumps(json.loads(response.content), sort_keys=True) == json.dumps(expected, sort_keys=True)
            except ValueError:
                correct = False
            runs.append({"ok": response.ok, "correct": response.ok and correct, "total_ms": response.total_ms})
        per_task[task] = runs
    return {"suite": HARD_SUITE, "per_task": per_task}


def hard_score(evidence):
    suite = evidence.get("hard_tasks") or {}
    tasks = suite.get("per_task") or {}
    if suite.get("suite") != HARD_SUITE or set(tasks) != set(HARD_TASKS):
        return None
    if any(len(runs) != 3 or not all(run.get("ok") is True for run in runs) for runs in tasks.values()):
        return None
    return sum(all(run.get("correct") is True for run in runs) for runs in tasks.values())


def trial_gate(targets, verdict):
    candidate = targets.get(PROFILE, {})
    basalt = targets.get(BASELINE, {})
    identity = pin()
    comparable = (
        candidate.get("strata_pin") == identity and candidate.get("backend") == "strata"
        and candidate.get("model") == identity["model"] and candidate.get("base_url") == "http://127.0.0.1:8081/v1"
        and (candidate.get("health") or {}).get("ok") is True
        and basalt.get("backend") == "basalt" and basalt.get("model") == "qwen4" and basalt.get("drafter") == "on"
        and candidate.get("machine") and candidate.get("machine") == basalt.get("machine")
        and candidate.get("corpus_id") and candidate.get("corpus_id") == basalt.get("corpus_id")
    )
    cand_score, basalt_score = hard_score(candidate), hard_score(basalt)
    status = "UNVERIFIED"
    if comparable and cand_score is not None and basalt_score is not None:
        status = "PASS" if cand_score > basalt_score else "FAIL"
    verdict["checks"].append({
        "criterion": "hard_tasks_vs_basalt_qwen4", "threshold": "more tasks correct across all three runs",
        "measured": {key: score for key, score in ((PROFILE, cand_score), (BASELINE, basalt_score))},
        "status": status,
    })
    if status == "UNVERIFIED":
        verdict["unverified"].append("Need complete comparable pinned Strata and Basalt Qwen4 hard-task results")

    for key in (PROFILE, BASELINE, "basalt-drafter-off", *OLLAMA):
        run = targets.get(key, {})
        ctx = run.get("context_sweep") or {}
        thermal = run.get("thermal_soak") or {}
        if (ctx.get("status") != "completed" or
                {row.get("target_tokens") for row in ctx.get("results", [])} != {8192, 32768, 65536, 131072}
                or thermal.get("status") != "completed" or (thermal.get("actual_duration_sec") or 0) < 900
                or not thermal.get("requests_completed") or thermal.get("temp_max_c") is None):
            verdict["unverified"].append(f"{key}: need all four context measurements and a 15-minute measured thermal soak")
            if verdict["verdict"] != "REJECT":
                verdict["verdict"] = "INCOMPLETE"

    verdict["trial"] = "strata"
    if status == "FAIL":
        verdict["verdict"] = "REJECT"
    elif verdict["verdict"] == "ADOPT":
        verdict["verdict"] = "ELIGIBLE" if status == "PASS" else "INCOMPLETE"
    return verdict
