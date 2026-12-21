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
import threading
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


def _group_alive(proc: subprocess.Popen) -> bool:
    """True while any member of proc's process group exists (POSIX)."""
    if os.name != "posix":
        return proc.poll() is None
    try:
        os.killpg(proc.pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _wait_group_dead(proc: subprocess.Popen, deadline: float) -> bool:
    while _group_alive(proc):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(0.02, remaining))
    return True


def _stop_group(proc: subprocess.Popen, grace: float) -> None:
    """SIGTERM the group, SIGKILL remaining members after `grace`.

    Tracks the whole POSIX group, not just the launcher: a worker
    that ignores SIGTERM is SIGKILLed even when the launcher exits
    promptly. Every wait is bounded. A KeyboardInterrupt during
    cleanup escalates to SIGKILL immediately instead of abandoning
    the group, then re-raises.
    """
    try:
        _terminate_group(proc)
        deadline = time.monotonic() + grace
        try:
            proc.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            pass
        if proc.poll() is None or not _wait_group_dead(proc, deadline):
            _kill_group(proc)
            try:
                proc.wait(timeout=grace)
            except subprocess.TimeoutExpired:
                pass
            _wait_group_dead(proc, time.monotonic() + grace)
    except KeyboardInterrupt:
        _kill_group(proc)
        try:
            proc.wait(timeout=grace)
        except Exception:
            pass
        raise


def run_process(argv: list[str], cwd: Path, timeout: float,
                grace: float = 5.0) -> tuple[int, str, str, bool]:
    """Run argv (no shell) in its own process group on POSIX.

    Returns (exit_code, stdout, stderr, timed_out). Every wait is
    bounded: on timeout (or KeyboardInterrupt) the whole process
    group is terminated (SIGTERM, then SIGKILL after `grace`) and
    the direct child reaped before returning, so no in-group child
    tool process is still running when the caller grades or cleans
    up the workspace. Output is drained by reader threads and the
    final drain is bounded too, so a descendant that escaped into
    its own session while holding the capture pipes cannot hang the
    suite past the deadline; whatever output arrived is preserved.
    The deadline covers capture completion too: if the launcher
    exits while a worker still holds the pipes, we wait for the
    worker until the deadline before grading, and only then run
    bounded group cleanup and report a timeout.
    and decoded with errors="replace" (a timeout may cut a
    multibyte character in half).
    """
    proc = subprocess.Popen(
        argv, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        start_new_session=(os.name == "posix"),
    )
    chunks: dict[str, list[bytes]] = {"stdout": [], "stderr": []}
    # Completion is signalled from inside drain, not Thread.join:
    # on CPython 3.10 a KeyboardInterrupt during join() can mark a
    # blocked reader stopped, and closing its stream then blocks
    # on the buffered-reader lock while a detached worker holds
    # the pipe. Events cannot lie about reader completion.
    done = {"stdout": threading.Event(), "stderr": threading.Event()}

    def drain(name: str, stream) -> None:
        try:
            while True:
                chunk = stream.read1(65536)
                if not chunk:
                    return
                chunks[name].append(chunk)
        except (OSError, ValueError):
            return
        finally:
            done[name].set()

    readers = [threading.Thread(target=drain, args=(name, stream),
                                 daemon=True)
               for name, stream in (("stdout", proc.stdout),
                                    ("stderr", proc.stderr))]
    for reader in readers:
        reader.start()
    timed_out = False
    deadline = time.monotonic() + timeout
    try:
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            _stop_group(proc, grace)
        else:
            # Launcher exited; a worker may still hold the capture
            # pipes and be finishing the work. Wait for pipe EOF
            # until the same deadline, not a short drain, so
            # grading never races unfinished agent work.
            for event in done.values():
                event.wait(
                    timeout=max(0.0, deadline - time.monotonic()))
            if not all(event.is_set() for event in done.values()):
                timed_out = True
                _stop_group(proc, grace)
    except KeyboardInterrupt:
        # Terminal Ctrl-C reaches the harness, not the child's
        # separate session: stop the group (bounded, even if only
        # workers remain), then re-raise so the caller still sees
        # the interrupt.
        _stop_group(proc, grace)
        raise
    finally:
        # Bounded drain: EOF is immediate once every pipe holder is
        # gone; a detached descendant holding a pipe only delays us
        # by this bound, never indefinitely.
        deadline = time.monotonic() + min(max(grace, 0.1), 1.0)
        for event in done.values():
            event.wait(timeout=max(0.0, deadline - time.monotonic()))
        for name, stream in (("stdout", proc.stdout),
                             ("stderr", proc.stderr)):
            if done[name].is_set():
                stream.close()
    stdout = b"".join(chunks["stdout"]).decode("utf-8", errors="replace")
    stderr = b"".join(chunks["stderr"]).decode("utf-8", errors="replace")
    exit_code = proc.returncode if proc.returncode is not None else -1
    return exit_code, stdout, stderr, timed_out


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
            exit_code, stdout, stderr, timed_out = run_process(
                spec["argv"], cwd=root, timeout=spec.get("timeout", 60))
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
                exit_code, stdout, stderr, timed_out = run_process(
                    argv, cwd=work, timeout=task.get("timeout", 300))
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
        claimed = bool(CLAIM_RE.search(stdout))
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
    # Grading definitions change between suite versions (e.g. core
    # v1 substring checks vs v2 whole-file equality), so a
    # cross-version comparison would confound agent performance
    # with grader strictness. Refuse it; rerun the reference agent
    # on the same suite version for a like-for-like comparison.
    key_a = (a.get("suite"), a.get("suite_version"))
    key_b = (b.get("suite"), b.get("suite_version"))
    if key_a != key_b:
        raise ValueError(
            f"cannot compare different suites/versions: "
            f"{key_a[0]} v{key_a[1]} vs {key_b[0]} v{key_b[1]}; "
            f"rerun both agents on the same suite version")
    lines = [f"# Eval comparison: {a['agent']} vs {b['agent']}", "",
             f"Suite `{key_a[0]}` v{key_a[1]} (both runs).", "",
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
        try:
            print(compare(a, b))
        except ValueError as exc:
            parser.error(str(exc))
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
