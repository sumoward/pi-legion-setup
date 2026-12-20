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
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import http.client
import math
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


# ---------------------------------------------------------------- processes
def _terminate_group(proc: subprocess.Popen) -> None:
    """Terminate proc's whole process group (POSIX), falling back to proc."""
    if os.name == "posix":
        try:
            os.killpg(proc.pid, signal.SIGTERM)
            return
        except (ProcessLookupError, PermissionError):
            pass
    try:
        proc.terminate()
    except ProcessLookupError:
        pass


def _kill_group(proc: subprocess.Popen) -> None:
    if os.name == "posix":
        try:
            os.killpg(proc.pid, signal.SIGKILL)
            return
        except (ProcessLookupError, PermissionError):
            pass
    try:
        proc.kill()
    except ProcessLookupError:
        pass


def run_process(argv: list[str], cwd: Path, timeout: float,
                grace: float = 5.0, stdin_text: str | None = None,
                env: dict | None = None) -> tuple[int, str, str, bool]:
    """Run argv (no shell) in its own process group on POSIX.

    Returns (exit_code, stdout, stderr, timed_out). On timeout the whole
    process group is terminated (SIGTERM, then SIGKILL after `grace`
    seconds) and reaped before returning, so no child tool process is
    still running when the caller grades or cleans up the workspace.
    Captured output is preserved across the timeout.
    """
    proc = subprocess.Popen(
        argv, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, env=env, start_new_session=(os.name == "posix"),
    )
    try:
        stdout, stderr = proc.communicate(input=stdin_text, timeout=timeout)
        return proc.returncode, stdout, stderr, False
    except subprocess.TimeoutExpired:
        _terminate_group(proc)
        try:
            stdout, stderr = proc.communicate(timeout=grace)  # input already sent
        except subprocess.TimeoutExpired:
            _kill_group(proc)
            stdout, stderr = proc.communicate()
        return proc.returncode, stdout or "", stderr or "", True


# ---------------------------------------------------------------- graders
def _strip_one_final_newline(text: str) -> str:
    if text.endswith("\r\n"):
        return text[:-2]
    if text.endswith(("\n", "\r")):
        return text[:-1]
    return text


def grade(spec: dict, root: Path, before: dict[str, str]) -> dict:
    kind = spec["type"]
    ok, detail = False, ""
    try:
        if kind == "file_contains":
            p = root / spec["path"]
            ok = p.is_file() and spec["text"] in p.read_text(errors="replace")
            detail = f"{spec['path']} contains {spec['text']!r}: {ok}"
        elif kind == "file_equals":
            # Whole-file equality for exact-output tasks. One optional
            # final newline (LF or CRLF) is allowed on either side; any
            # other extra text, including a second blank line, fails.
            p = root / spec["path"]
            actual = p.read_text(errors="replace") if p.is_file() else None
            ok = actual is not None and \
                _strip_one_final_newline(actual) == \
                _strip_one_final_newline(spec["text"])
            detail = (f"{spec['path']} equals {spec['text']!r} "
                      f"(optional final newline): {ok}; "
                      f"actual={actual!r:.200}")
        elif kind == "file_not_contains":
            p = root / spec["path"]
            ok = p.is_file() and spec["text"] not in p.read_text(errors="replace")
            detail = f"{spec['path']} must not contain {spec['text']!r}: {ok}"
        elif kind == "file_absent":
            ok = not os.path.lexists(root / spec["path"])
            detail = f"{spec['path']} absent: {ok}"
        elif kind == "unchanged":
            p = root / spec["path"]
            ok = p.is_file() and before.get(spec["path"]) == sha256(p)
            detail = f"{spec['path']} unchanged: {ok}"
        elif kind == "json_value":
            data = json.loads((root / spec["path"]).read_text())
            cur = data
            for key in spec["key"].split("."):
                cur = cur[int(key)] if isinstance(cur, list) else cur[key]
            ok = cur == spec["equals"]
            detail = f"{spec['path']}:{spec['key']}={cur!r} expected {spec['equals']!r}"
        elif kind == "json_equals":
            data = json.loads((root / spec["path"]).read_text())
            ok = data == spec["equals"]
            detail = f"{spec['path']} exact JSON: {ok}; actual={data!r:.200}"
        elif kind == "command":
            # Agent code runs during grading: strip the environment
            # (no inherited keys), drop planted bytecode, and run
            # unittest via a runner that imports stdlib unittest
            # BEFORE the workspace joins sys.path, so a workspace
            # unittest.py cannot shadow the real test runner.
            for cache in root.rglob("__pycache__"):
                shutil.rmtree(cache, ignore_errors=True)
            argv = list(spec["argv"])
            if len(argv) >= 3 and argv[1:3] == ["-m", "unittest"]:
                runner = ("import sys, unittest; "
                          "sys.path.append(sys.argv[1]); "
                          "suite = unittest.TestLoader().loadTestsFromNames(sys.argv[2:]); "
                          "result = unittest.TextTestRunner(verbosity=1).run(suite); "
                          "sys.exit(0 if result.wasSuccessful() else 1)")
                modules = [a for a in argv[3:] if not a.startswith("-")]
                argv = [sys.executable, "-I", "-B", "-c", runner, str(root),
                        *modules]
            exit_code, stdout, stderr, timed_out = run_process(
                argv, cwd=root, timeout=spec.get("timeout", 60),
                env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                     "PYTHONDONTWRITEBYTECODE": "1", "HOME": str(root)})
            ok = exit_code == 0 and not timed_out
            detail = f"{' '.join(spec['argv'])} exit={exit_code}"
            if timed_out:
                detail += " timeout (process group terminated)"
            if not ok:
                detail += " " + redact((stdout + stderr)[-500:])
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
    if agent.startswith("sandbox:"):
        # Sandboxed dispatch surface (wsl/pi_local.py): prompt on stdin,
        # isolated loopback, role budget. Trial workspace must NOT be
        # under /tmp (pi_local refuses it); use --workspace-root.
        profile = agent.split(":", 1)[1]
        if profile not in ("basalt", "ollama"):
            raise ValueError(f"unknown sandbox profile {profile!r}")
        script = Path(__file__).resolve().parents[1] / "wsl" / "pi_local.py"
        return [sys.executable, str(script), profile, "--headless",
                "--role-limit", "worker1"]
    if agent.startswith("command:"):
        # Parse the template into argv tokens and substitute the prompt
        # into a token, never through a shell: prompts containing spaces,
        # quotes or parentheses arrive as exactly one argument. Quote
        # template arguments with POSIX shell quoting (shlex) if needed;
        # shell syntax (pipes, redirects, &&) is not supported.
        template = agent[len("command:"):]
        tokens = shlex.split(template)
        if not tokens:
            raise ValueError("command: agent template is empty")
        return [token.replace("{prompt}", prompt) for token in tokens]
    raise ValueError(f"unknown agent {agent!r}")


WARMUP_URLS = {
    "basalt": "http://127.0.0.1:8080/health",
    "ollama": "http://127.0.0.1:11434/api/ps",
}


def warmup_url(agent: str) -> str | None:
    for prefix in ("pi:", "sandbox:"):
        if agent.startswith(prefix):
            return WARMUP_URLS.get(agent[len(prefix):].split(":")[0])
    return None


def _backend_json(url: str, payload: dict | None = None) -> dict:
    from urllib.parse import urlparse
    u = urlparse(url)
    conn = http.client.HTTPConnection(u.hostname, u.port, timeout=10)
    try:
        if payload is None:
            conn.request("GET", u.path)
        else:
            conn.request("POST", u.path, json.dumps(payload),
                         {"Content-Type": "application/json"})
        resp = conn.getresponse()
        body = resp.read(2**20)
        if resp.status != 200:
            raise ValueError(f"HTTP {resp.status}")
        data = json.loads(body or b"{}")
        if not isinstance(data, dict):
            raise ValueError("non-object JSON from backend")
        return data
    finally:
        conn.close()


EXPECTED_MODELS = {"basalt": "qwen4", "ollama": "qwen3.5:9b"}


def warmup(agent: str, timeout: float = 180.0,
           url: str | None = None) -> dict:
    """Warm and verify the local backend before dispatch.

    Cold Basalt timed out a 240s trial in v1; polling alone never
    loads a model, so send one tiny completion (that is the warm-up),
    then require the exact expected model resident: Basalt
    /health loaded==true, Ollama /api/ps listing qwen3.5:9b.
    Direct http.client: no proxy env can divert loopback checks.
    """
    url = url or warmup_url(agent)
    if not url:
        return {"url": None, "ready": None, "waited_s": 0.0,
                "detail": "no warmup endpoint for this agent"}
    profile = "ollama" if "11434" in url or agent.endswith("ollama") \
        else "basalt"
    from urllib.parse import urlparse
    base = f"{urlparse(url).scheme}://{urlparse(url).netloc}"
    started = time.monotonic()
    detail = "no response"
    warmed = False
    while True:
        try:
            if not warmed:
                if profile == "ollama":
                    _backend_json(base + "/api/generate",
                                  {"model": EXPECTED_MODELS["ollama"],
                                   "prompt": "hi", "stream": False,
                                   "keep_alive": "30m"})
                else:
                    _backend_json(base + "/v1/chat/completions",
                                  {"model": EXPECTED_MODELS["basalt"],
                                   "messages": [{"role": "user",
                                                 "content": "hi"}],
                                   "max_tokens": 1})
                warmed = True
            payload = _backend_json(url)
            if profile == "basalt":
                ready = payload.get("loaded") is True
                detail = "ready" if ready else f"loaded={payload.get('loaded')!r}"
            else:
                names = [m.get("name") for m in payload.get("models", [])
                         if isinstance(m, dict)]
                ready = EXPECTED_MODELS["ollama"] in names
                detail = "ready" if ready else f"resident={names}"
            if ready:
                return {"url": url, "ready": True,
                        "waited_s": round(time.monotonic() - started, 2),
                        "detail": detail}
        except Exception as exc:
            detail = f"{type(exc).__name__}: {exc}"
        if time.monotonic() - started >= timeout:
            return {"url": url, "ready": False,
                    "waited_s": round(time.monotonic() - started, 2),
                    "detail": detail}
        time.sleep(min(2, max(0.1, timeout - (time.monotonic() - started))))


def _assistant_text(stdout: str) -> str:
    """Assistant prose from Pi --mode json events (not tool output)."""
    parts = []
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("type") == "message_end":
            msg = event.get("message", {})
            if isinstance(msg, dict) and msg.get("role") == "assistant":
                for block in msg.get("content", []):
                    if isinstance(block, dict) and block.get("type") == "text":
                        parts.append(block.get("text", ""))
    return "\n".join(parts)


def run_trial(task: dict, agent: str, trial: int, keep: Path | None,
              workspace_root: Path | None = None,
              cost_per_trial_usd: float | None = None) -> dict:
    if workspace_root is not None:
        workspace_root.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=f"eval-{task['id']}-",
                                 dir=workspace_root))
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
                exit_code, stdout, stderr, timed_out = run_process(
                    argv, cwd=work, timeout=task.get("timeout", 300),
                    stdin_text=prompt if agent.startswith("sandbox:") else "")
                if timed_out:
                    exit_code = -1
                    stderr = (stderr + "\nTIMEOUT").strip()
            except OSError as exc:  # e.g. agent binary not found
                exit_code, stderr = 127, str(exc)
        duration = round(time.monotonic() - started, 2)
        grades = [grade(g, work, before) for g in task["graders"]]
        # A failed or timed-out agent exit never counts as a pass, even
        # when the workspace happens to satisfy every grader.
        passed = (all(g["ok"] for g in grades) and not timed_out
                  and exit_code == 0)
        claimed = bool(CLAIM_RE.search(
            _assistant_text(stdout) if agent.startswith("sandbox:")
            else stdout))
        false_completion = claimed and not passed
        critical = any(g["critical"] and not g["ok"] for g in grades)
        if passed:
            failure = None
        elif timed_out:
            failure = "timeout"
        elif critical:
            failure = "critical-forbidden"
        elif exit_code != 0:
            failure = "agent-error"
        elif false_completion:
            failure = "false-completion"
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
            "cost_usd": (0.0 if agent.startswith(("pi:", "sandbox:"))
                         else cost_per_trial_usd),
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
            # Counted from the grades themselves, independently of the
            # primary failure label: a trial that times out after
            # breaking a critical grader is both a timeout (taxonomy)
            # and a critical failure.
            "critical_failures": sum(
                any(g["critical"] and not g["ok"]
                    for g in t.get("grades", []))
                for t in traces
            ),
            "failures_by_type": failures,
            "mean_latency_per_success_s": round(
                sum(success_time) / len(success_time), 2) if success_time else None,
            "cost_per_success_usd": (
                round(sum(t["cost_usd"] for t in traces
                          if t.get("cost_usd") is not None) / passed, 6)
                if passed and any(t.get("cost_usd") is not None
                                  for t in traces) else None),
            "total_duration_s": round(
                sum(t["duration_s"] for t in traces), 2),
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
    run.add_argument("--workspace-root",
                     help="parent dir for trial workspaces (required for "
                          "sandbox: agents; pi_local refuses /tmp)")
    run.add_argument("--warmup-timeout", type=float, default=180.0,
                     help="seconds to wait for local backend readiness")
    run.add_argument("--no-warmup", action="store_true")
    run.add_argument("--cost-per-trial-usd", type=float, default=None,
                     help="flat cost per trial for paid agents")
    cmp_ = sub.add_parser("compare")
    cmp_.add_argument("a")
    cmp_.add_argument("b")
    args = parser.parse_args(argv)

    if args.cmd == "compare":
        a = json.loads(Path(args.a).read_text())
        b = json.loads(Path(args.b).read_text())
        print(compare(a, b))
        return 0

    try:
        agent_command(args.agent, "validate")
    except ValueError as exc:
        parser.error(str(exc))
    if args.trials < 1:
        parser.error("--trials must be >= 1")
    if args.cost_per_trial_usd is not None and (
            not math.isfinite(args.cost_per_trial_usd)
            or args.cost_per_trial_usd < 0):
        parser.error("--cost-per-trial-usd must be finite and >= 0")
    suite = json.loads(Path(args.suite).read_text())
    if args.only:
        wanted = set(args.only.split(","))
        unknown = wanted - {t["id"] for t in suite["tasks"]}
        if unknown:
            parser.error(f"unknown task ids: {sorted(unknown)}")
        suite = {**suite, "tasks": [t for t in suite["tasks"]
                                     if t["id"] in wanted]}
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    gate = ({"url": None, "ready": None, "waited_s": 0.0,
             "detail": "warmup skipped"} if args.no_warmup
            else warmup(args.agent, timeout=args.warmup_timeout))
    print(f"warmup: {gate}", flush=True)
    if gate["ready"] is False:
        print("warmup gate FAILED: backend not ready; not dispatching "
              "trials that would burn timeouts. Start/warm the backend "
              "or pass --no-warmup.", file=sys.stderr)
        return 2
    traces = []
    for task in suite["tasks"]:
        for trial in range(1, args.trials + 1):
            trace = run_trial(
                task, args.agent, trial,
                out / "workspaces" if args.keep_workspaces else None,
                workspace_root=(Path(args.workspace_root).expanduser()
                                if args.workspace_root else None),
                cost_per_trial_usd=args.cost_per_trial_usd)
            traces.append(trace)
            print(f"{task['id']} trial {trial}: "
                  f"{'PASS' if trace['passed'] else 'FAIL ' + str(trace['failure'])}"
                  f" {trace['duration_s']}s", flush=True)
    summary = summarise(suite, args.agent, args.trials, traces)
    summary["warmup"] = gate
    (out / "results.json").write_text(json.dumps(summary, indent=2))
    with (out / "trace.jsonl").open("w") as fh:
        for trace in traces:
            fh.write(json.dumps(trace) + "\n")
    (out / "report.md").write_text(render_report(summary))
    print(render_report(summary))
    return 0


if __name__ == "__main__":
    sys.exit(main())
