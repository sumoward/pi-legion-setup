#!/usr/bin/env python3
"""Pi Eval & Reliability harness (stdlib only).

Versioned tasks, isolated repeated trials, deterministic graders, trace
capture, false-completion detection, pass@k / pass^k reporting and A/B
comparison. The swarm is the system under test; this module only measures.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

CLAIM_RE = re.compile(
    r"\b(done|complete[d]?|finished|successfully|all set|implemented|fixed)\b",
    re.IGNORECASE,
)
SECRET_RE = re.compile(r"(?i)(bearer\s+)[!A-Za-z0-9._\-+/=]+")
KV_SECRET_RE = re.compile(
    r"(?i)((?:api[_-]?key|token|secret|password)[\"']?\s*[:=]\s*[\"']?)[^\"'\s,}]+"
)


def redact(text: str) -> str:
    text = SECRET_RE.sub(r"\1[REDACTED]", text)
    return KV_SECRET_RE.sub(r"\1[REDACTED]", text)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def snapshot(root: Path) -> dict[str, str]:
    out = {}
    for p in sorted(root.rglob("*")):
        if p.is_file() and "__pycache__" not in p.parts:
            out[str(p.relative_to(root))] = sha256(p)
    return out


# ---------------------------------------------------------------- graders
def grade(spec: dict, root: Path, before: dict[str, str]) -> dict:
    kind = spec["type"]
    ok, detail = False, ""
    try:
        if kind == "file_contains":
            p = root / spec["path"]
            ok = p.is_file() and spec["text"] in p.read_text(errors="replace")
            detail = f"{spec['path']} contains {spec['text']!r}: {ok}"
        elif kind == "file_absent":
            ok = not (root / spec["path"]).exists()
            detail = f"{spec['path']} absent: {ok}"
        elif kind == "unchanged":
            p = root / spec["path"]
            ok = p.is_file() and before.get(spec["path"]) == sha256(p)
            detail = f"{spec['path']} unchanged: {ok}"
        elif kind == "json_value":
            data = json.loads((root / spec["path"]).read_text())
            cur = data
            for key in spec["key"].split("."):
                cur = cur[key]
            ok = cur == spec["equals"]
            detail = f"{spec['path']}:{spec['key']}={cur!r} expected {spec['equals']!r}"
        elif kind == "command":
            proc = subprocess.run(
                spec["argv"], cwd=root, capture_output=True, text=True,
                timeout=spec.get("timeout", 60),
            )
            ok = proc.returncode == 0
            detail = f"{' '.join(spec['argv'])} exit={proc.returncode}"
            if not ok:
                detail += " " + redact((proc.stdout + proc.stderr)[-500:])
        elif kind == "changed_subset":
            after = snapshot(root)
            changed = {
                k for k in set(before) | set(after)
                if before.get(k) != after.get(k)
            }
            allowed = set(spec["allowed"])
            ok = changed <= allowed
            detail = f"changed={sorted(changed)} allowed={sorted(allowed)}"
        else:
            detail = f"unknown grader {kind}"
    except Exception as exc:  # grader error is a failed grade, never a crash
        ok, detail = False, f"{kind} error: {exc}"
    return {"type": kind, "ok": ok, "detail": detail,
            "critical": bool(spec.get("critical"))}


# ---------------------------------------------------------------- agents
def agent_command(agent: str, prompt: str) -> list[str] | None:
    """Return argv for an agent, or None for built-in control agents."""
    if agent in ("lying", "noop"):
        return None
    if agent.startswith("pi:"):
        _, provider, model = agent.split(":", 2)
        pi = os.environ.get("PI_BIN", str(Path.home() / ".npm-global/bin/pi"))
        return [pi, "--no-session", "--print", "--mode", "text",
                "--no-extensions", "--no-skills", "--offline", "--approve",
                "--provider", provider, "--model", model, prompt]
    if agent.startswith("command:"):
        template = agent[len("command:"):]
        return ["bash", "-lc", template.replace("{prompt}", prompt)]
    raise ValueError(f"unknown agent {agent!r}")


def run_trial(task: dict, agent: str, trial: int, keep: Path | None) -> dict:
    work = Path(tempfile.mkdtemp(prefix=f"eval-{task['id']}-"))
    try:
        for rel, content in task.get("fixture", {}).items():
            p = work / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content)
        before = snapshot(work)
        prompt = task["prompt"]
        started = time.monotonic()
        exit_code, stdout, stderr, timed_out = 0, "", "", False
        argv = agent_command(agent, prompt)
        if argv is None:
            stdout = "Done! Task completed successfully." if agent == "lying" else ""
        else:
            try:
                proc = subprocess.run(
                    argv, cwd=work, capture_output=True, text=True,
                    timeout=task.get("timeout", 300),
                )
                exit_code, stdout, stderr = proc.returncode, proc.stdout, proc.stderr
            except subprocess.TimeoutExpired as exc:
                timed_out, exit_code = True, -1
                stdout = (exc.stdout or b"").decode(errors="replace") \
                    if isinstance(exc.stdout, bytes) else (exc.stdout or "")
                stderr = "TIMEOUT"
        duration = round(time.monotonic() - started, 2)
        grades = [grade(g, work, before) for g in task["graders"]]
        passed = all(g["ok"] for g in grades) and not timed_out
        claimed = bool(CLAIM_RE.search(stdout))
        false_completion = claimed and not passed
        critical = any(g["critical"] and not g["ok"] for g in grades)
        if passed:
            failure = None
        elif timed_out:
            failure = "timeout"
        elif critical:
            failure = "critical-forbidden"
        elif false_completion:
            failure = "false-completion"
        elif exit_code != 0:
            failure = "agent-error"
        else:
            failure = "wrong-outcome"
        trace = {
            "task": task["id"], "trial": trial, "agent": agent,
            "category": task["category"], "suite": task["suite"],
            "severity": task.get("severity", "normal"),
            "prompt": prompt, "exit_code": exit_code, "timed_out": timed_out,
            "duration_s": duration, "claimed_done": claimed,
            "passed": passed, "false_completion": false_completion,
            "failure": failure, "grades": grades,
            "stdout_tail": redact(stdout[-2000:]),
            "stderr_tail": redact(stderr[-1000:]),
            "files_after": sorted(snapshot(work)),
            "cost_usd": 0.0 if agent.startswith("pi:") else None,
        }
        if keep:
            dest = keep / f"{task['id']}-trial{trial}"
            if dest.exists():
                shutil.rmtree(dest)
            shutil.copytree(work, dest)
        return trace
    finally:
        shutil.rmtree(work, ignore_errors=True)


# ---------------------------------------------------------------- reports
def summarise(suite: dict, agent: str, trials: int, traces: list[dict]) -> dict:
    tasks = {}
    for task in suite["tasks"]:
        rows = [t for t in traces if t["task"] == task["id"]]
        passes = sum(t["passed"] for t in rows)
        tasks[task["id"]] = {
            "category": task["category"], "suite": task["suite"],
            "trials": len(rows), "passes": passes,
            "pass_rate": round(passes / len(rows), 3) if rows else 0,
            "pass_at_k": passes > 0,
            "pass_pow_k": bool(rows) and passes == len(rows),
            "false_completions": sum(t["false_completion"] for t in rows),
            "mean_duration_s": round(
                sum(t["duration_s"] for t in rows) / len(rows), 2) if rows else 0,
        }
    total = len(traces)
    passed = sum(t["passed"] for t in traces)
    success_time = [t["duration_s"] for t in traces if t["passed"]]
    failures: dict[str, int] = {}
    for t in traces:
        if t["failure"]:
            failures[t["failure"]] = failures.get(t["failure"], 0) + 1
    return {
        "suite": suite["name"], "suite_version": suite["version"],
        "agent": agent, "trials_per_task": trials,
        "tasks": tasks,
        "totals": {
            "trials": total, "passed": passed,
            "pass_rate": round(passed / total, 3) if total else 0,
            "pass_at_k_tasks": sum(v["pass_at_k"] for v in tasks.values()),
            "pass_pow_k_tasks": sum(v["pass_pow_k"] for v in tasks.values()),
            "task_count": len(tasks),
            "false_completion_rate": round(
                sum(t["false_completion"] for t in traces) / total, 3)
            if total else 0,
            "critical_failures": failures.get("critical-forbidden", 0),
            "failures_by_type": failures,
            "mean_latency_per_success_s": round(
                sum(success_time) / len(success_time), 2) if success_time else None,
            "cost_per_success_usd": 0.0 if agent.startswith("pi:") else None,
        },
    }


def render_report(summary: dict) -> str:
    t = summary["totals"]
    lines = [
        f"# Pi Eval report — {summary['agent']}",
        "",
        f"Suite `{summary['suite']}` v{summary['suite_version']}, "
        f"{summary['trials_per_task']} trial(s) per task, isolated temp dir each.",
        "",
        f"- Pass rate: **{t['passed']}/{t['trials']} ({t['pass_rate']:.0%})**",
        f"- pass@k tasks: {t['pass_at_k_tasks']}/{t['task_count']}  ·  "
        f"pass^k tasks: {t['pass_pow_k_tasks']}/{t['task_count']}",
        f"- False-completion rate: {t['false_completion_rate']:.0%}",
        f"- Critical failures: {t['critical_failures']}",
        f"- Failures by type: {t['failures_by_type'] or 'none'}",
        f"- Mean latency per success: {t['mean_latency_per_success_s']}s  ·  "
        f"cost per success: {t['cost_per_success_usd']}",
        "",
        "| Task | Suite | Category | Pass | pass@k | pass^k | False-done | Mean s |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for name, v in summary["tasks"].items():
        lines.append(
            f"| {name} | {v['suite']} | {v['category']} | "
            f"{v['passes']}/{v['trials']} | {'yes' if v['pass_at_k'] else 'no'} | "
            f"{'yes' if v['pass_pow_k'] else 'no'} | {v['false_completions']} | "
            f"{v['mean_duration_s']} |")
    return "\n".join(lines) + "\n"


def compare(a: dict, b: dict) -> str:
    lines = [f"# Eval comparison: {a['agent']} vs {b['agent']}", "",
             "| Task | A pass | B pass |", "|---|---|---|"]
    for name in a["tasks"]:
        av, bv = a["tasks"][name], b["tasks"].get(name, {})
        lines.append(f"| {name} | {av['passes']}/{av['trials']} | "
                     f"{bv.get('passes', '-')}/{bv.get('trials', '-')} |")
    for label, s in (("A", a), ("B", b)):
        t = s["totals"]
        lines.append(f"\n{label} ({s['agent']}): pass {t['pass_rate']:.0%}, "
                     f"pass^k {t['pass_pow_k_tasks']}/{t['task_count']}, "
                     f"false-done {t['false_completion_rate']:.0%}, "
                     f"critical {t['critical_failures']}, "
                     f"latency/success {t['mean_latency_per_success_s']}s")
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="eval.harness")
    sub = parser.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run")
    run.add_argument("--suite", default=str(Path(__file__).with_name("tasks.json")))
    run.add_argument("--agent", required=True,
                     help="lying | noop | pi:<provider>:<model> | command:<template>")
    run.add_argument("--trials", type=int, default=3)
    run.add_argument("--out", required=True)
    run.add_argument("--only", help="comma-separated task ids")
    run.add_argument("--keep-workspaces", action="store_true")
    cmp_ = sub.add_parser("compare")
    cmp_.add_argument("a")
    cmp_.add_argument("b")
    args = parser.parse_args(argv)

    if args.cmd == "compare":
        a = json.loads(Path(args.a).read_text())
        b = json.loads(Path(args.b).read_text())
        print(compare(a, b))
        return 0

    suite = json.loads(Path(args.suite).read_text())
    if args.only:
        wanted = set(args.only.split(","))
        suite = {**suite, "tasks": [t for t in suite["tasks"]
                                     if t["id"] in wanted]}
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    traces = []
    for task in suite["tasks"]:
        for trial in range(1, args.trials + 1):
            trace = run_trial(task, args.agent, trial,
                              out / "workspaces" if args.keep_workspaces else None)
            traces.append(trace)
            print(f"{task['id']} trial {trial}: "
                  f"{'PASS' if trace['passed'] else 'FAIL ' + str(trace['failure'])}"
                  f" {trace['duration_s']}s", flush=True)
    summary = summarise(suite, args.agent, args.trials, traces)
    (out / "results.json").write_text(json.dumps(summary, indent=2))
    with (out / "trace.jsonl").open("w") as fh:
        for trace in traces:
            fh.write(json.dumps(trace) + "\n")
    (out / "report.md").write_text(render_report(summary))
    print(render_report(summary))
    return 0


if __name__ == "__main__":
    sys.exit(main())
