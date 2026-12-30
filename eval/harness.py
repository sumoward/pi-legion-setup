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
import secrets
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import http.client
import math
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
                grace: float = 5.0, stdin_text: str | None = None,
                env: dict | None = None) -> tuple[int, str, str, bool]:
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
        argv, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, env=env,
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

    def feed_stdin() -> None:
        try:
            if stdin_text:
                proc.stdin.write(stdin_text.encode("utf-8", errors="replace"))
            proc.stdin.close()
        except (BrokenPipeError, OSError, ValueError):
            pass

    threading.Thread(target=feed_stdin, daemon=True).start()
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



_BWRAP_OK: dict[str, bool] = {}


def _bwrap_argv(argv: list[str], root: Path) -> list[str] | None:
    """Wrap a grader command in bubblewrap, or None if unavailable.

    The workspace is bind-mounted at /workspace (read-write, tests
    may write), /usr is read-only, and there is no host filesystem,
    no network and no inherited environment: agent-authored code
    under grading cannot read operator files or call out. Returns
    None when bwrap is missing or a probe run fails (e.g. user
    namespaces disabled), so callers can fail closed or fall back
    explicitly instead of silently grading on the host.
    """
    if os.name != "posix":
        return None
    bwrap = shutil.which("bwrap", path="/usr/bin")
    if not bwrap:
        return None
    root = root.resolve()

    def wrap(inner: list[str]) -> list[str]:
        return [
            bwrap, "--unshare-all", "--cap-drop", "ALL", "--new-session",
            "--die-with-parent", "--clearenv", "--dev", "/dev",
            "--dir", "/proc", "--ro-bind", "/usr", "/usr",
            "--symlink", "usr/bin", "/bin",
            "--ro-bind-try", "/lib", "/lib",
            "--ro-bind-try", "/lib64", "/lib64",
            "--ro-bind-try", "/etc/ld.so.cache", "/etc/ld.so.cache",
            "--tmpfs", "/tmp", "--dir", "/home", "--dir", "/home/grader",
            "--bind", str(root), "/workspace", "--chdir", "/workspace",
            "--setenv", "HOME", "/home/grader",
            "--setenv", "PATH", "/usr/bin:/bin",
            "--setenv", "PYTHONDONTWRITEBYTECODE", "1",
            "--setenv", "LANG", "C.UTF-8",
            "--", *inner,
        ]

    if bwrap not in _BWRAP_OK:
        try:
            probe = subprocess.run(wrap(["/usr/bin/true"]), timeout=10,
                                   stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL)
            _BWRAP_OK[bwrap] = probe.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            _BWRAP_OK[bwrap] = False
    if not _BWRAP_OK[bwrap]:
        return None
    mapped = []
    for i, arg in enumerate(argv):
        if i == 0 and (arg == sys.executable
                       or Path(arg).name in ("python", "python3")):
            mapped.append("/usr/bin/python3")
        else:
            mapped.append(arg.replace(str(root), "/workspace"))
    return wrap(mapped)


def grade(spec: dict, root: Path, before: dict[str, str],
          require_sandbox: bool = False) -> dict:
    kind = spec["type"]
    root = Path(root).resolve()
    ok, detail = False, ""
    # Host-side grading must never follow workspace symlinks or
    # paths escaping the trial root (sandboxed agent could plant
    # a link to host files and exfiltrate via grader detail).
    if "path" in spec:
        target = root / spec["path"]
        if target.is_symlink() or root not in target.resolve().parents \
                and target.resolve() != root:
            return {"type": kind, "critical": bool(spec.get("critical")),
                    "ok": False,
                    "detail": f"{spec['path']}: symlink/escape refused"}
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
            detail = (f"{spec['path']} equals expected text "
                      f"(optional final newline): {ok}")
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
            marker = spec.get("prints")
            if marker:
                # The task file is public, so its marker is swapped for one
                # that agent code cannot have written down beforehand.
                nonce = secrets.token_hex(16)
                argv = [arg.replace(marker, nonce) for arg in argv]
            if len(argv) >= 3 and argv[1:3] == ["-m", "unittest"]:
                # Import stdlib unittest before the workspace joins
                # sys.path (no shadowing), then hand the original
                # arguments to unittest's own CLI parser so
                # discovery (`discover -p ...`, or no names at all)
                # and options with values work exactly as
                # `python3 -m unittest ...` would.
                runner = ("import sys, unittest; "
                          "sys.path.append(sys.argv[1]); "
                          "sys.argv = ['unittest'] + sys.argv[2:]; "
                          "unittest.main(module=None)")
                argv = [sys.executable, "-I", "-B", "-c", runner, str(root),
                        *argv[3:]]
            sandboxed = _bwrap_argv(argv, root)
            if sandboxed is None and require_sandbox:
                # Sandbox-lane trials must not fall back to grading
                # agent code with host permissions.
                raise RuntimeError(
                    "grading requires the bwrap sandbox but it is "
                    "unavailable; refusing to run agent-authored "
                    "code on the host")
            exit_code, stdout, stderr, timed_out = run_process(
                sandboxed or argv, cwd=root,
                timeout=spec.get("timeout", 60),
                env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                     "PYTHONDONTWRITEBYTECODE": "1", "HOME": str(root)})
            ok = exit_code == 0 and not timed_out
            detail = f"{' '.join(spec['argv'])} exit={exit_code}"
            if marker and nonce not in stdout:
                # Agent code can end the check early with exit 0.
                ok = False
                detail += " (did not reach its end)"
            detail += (" [bwrap sandbox: no host fs/net]"
                       if sandboxed else
                       " [host grading: bwrap unavailable]")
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


def _backend_json(url: str, payload: dict | None = None,
                  timeout: float = 10.0) -> dict:
    from urllib.parse import urlparse
    u = urlparse(url)
    conn = http.client.HTTPConnection(u.hostname, u.port, timeout=timeout)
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


def _agent_profile_model(agent: str) -> tuple[str | None, str | None]:
    """(profile, model) for pi:/sandbox: agents; model None = default."""
    if agent.startswith("pi:"):
        parts = agent.split(":", 2)
        if len(parts) == 3:
            return parts[1], parts[2]
    if agent.startswith("sandbox:"):
        return agent.split(":", 1)[1], None
    return None, None


def warmup(agent: str, timeout: float = 180.0,
           url: str | None = None) -> dict:
    """Warm and verify the local backend before dispatch.

    Cold Basalt timed out a 240s trial in v1; polling alone never
    loads a model, so send one tiny completion (that is the warm-up),
    then require the exact requested model resident: Basalt
    /health loaded==true, Ollama /api/ps listing the model parsed
    from the agent string (pi:ollama:qwen3.8:27b warms 27B, not the
    9B sandbox default). The completion gets a load-appropriate
    budget (cold load took ~17s) bounded by the overall deadline,
    and readiness is probed even when the completion times out, so
    a slow load is observed instead of blindly retried.
    Direct http.client: no proxy env can divert loopback checks.
    """
    url = url or warmup_url(agent)
    if not url:
        return {"url": None, "ready": None, "waited_s": 0.0,
                "detail": "no warmup endpoint for this agent"}
    parsed_profile, parsed_model = _agent_profile_model(agent)
    profile = parsed_profile if parsed_profile in EXPECTED_MODELS else (
        "ollama" if "11434" in url else "basalt")
    model = parsed_model or EXPECTED_MODELS[profile]
    from urllib.parse import urlparse
    base = f"{urlparse(url).scheme}://{urlparse(url).netloc}"
    started = time.monotonic()
    detail = "no response"
    warmed = False
    while True:
        remaining = timeout - (time.monotonic() - started)
        if remaining <= 0:
            return {"url": url, "ready": False,
                    "waited_s": round(time.monotonic() - started, 2),
                    "detail": detail}
        if not warmed:
            # Half the remaining budget, capped at 60s: long enough
            # for a cold load, short enough to still probe health
            # and retry within the overall deadline.
            budget = min(60.0, max(0.1, remaining / 2))
            try:
                if profile == "ollama":
                    _backend_json(base + "/api/generate",
                                  {"model": model, "prompt": "hi",
                                   "stream": False, "keep_alive": "30m"},
                                  timeout=budget)
                else:
                    _backend_json(base + "/v1/chat/completions",
                                  {"model": model,
                                   "messages": [{"role": "user",
                                                 "content": "hi"}],
                                   "max_tokens": 1},
                                  timeout=budget)
                warmed = True
            except Exception as exc:
                detail = f"warmup completion: {type(exc).__name__}: {exc}"
                # Fall through to the readiness probe: the server
                # may have finished loading despite our timeout.
        remaining = timeout - (time.monotonic() - started)
        try:
            payload = _backend_json(
                url, timeout=min(10.0, max(0.1, remaining)))
            if profile == "basalt":
                # Loaded alone is not enough: a different resident
                # model must not mask a failed load of the requested
                # one (mirrors scripts/backend_profile.basalt_ready).
                ready = (payload.get("loaded") is True
                         and payload.get("model") == model)
                if ready and agent.startswith("sandbox:"):
                    # Mirror wsl/pi_local.verify_profile: the sandbox
                    # launcher requires the only advertised model to
                    # be the expected one.
                    left = timeout - (time.monotonic() - started)
                    if left <= 0:
                        return {"url": url, "ready": False,
                                "waited_s": round(
                                    time.monotonic() - started, 2),
                                "detail": "warmup deadline exceeded"}
                    rows = _backend_json(
                        base + "/v1/models",
                        timeout=min(10.0, left)).get("data")
                    if time.monotonic() - started > timeout:
                        return {"url": url, "ready": False,
                                "waited_s": round(
                                    time.monotonic() - started, 2),
                                "detail": "warmup deadline exceeded"}
                    ready = (isinstance(rows, list) and len(rows) == 1
                             and isinstance(rows[0], dict)
                             and rows[0].get("id") == model)
                    detail = "ready" if ready else f"advertised={rows!r} want=[{model}]"
                else:
                    detail = "ready" if ready else (
                        f"loaded={payload.get('loaded')!r} "
                        f"model={payload.get('model')!r} want={model}")
            else:
                rows = [m for m in payload.get("models", [])
                        if isinstance(m, dict)]
                names = [m.get("name") for m in rows]
                if agent.startswith("sandbox:"):
                    # Mirror wsl/pi_local.verify_profile: exactly one
                    # resident model, matching, GPU-resident.
                    vram = rows[0].get("size_vram") if len(rows) == 1 else None
                    ready = (len(rows) == 1
                             and rows[0].get("name") == model
                             and type(vram) is int and vram > 0)
                else:
                    ready = model in names or f"{model}:latest" in names
                detail = "ready" if ready else f"resident={names} want={model}"
            if ready:
                return {"url": url, "ready": True,
                        "waited_s": round(time.monotonic() - started, 2),
                        "detail": detail}
        except Exception as exc:
            detail = f"{type(exc).__name__}: {exc}"
        remaining = timeout - (time.monotonic() - started)
        if remaining <= 0:
            return {"url": url, "ready": False,
                    "waited_s": round(time.monotonic() - started, 2),
                    "detail": detail}
        time.sleep(min(2, max(0.1, remaining)))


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
    # Resolve: a relative --workspace-root must not leak a relative
    # trial path into graders (which chdir into it before importing).
    work = Path(tempfile.mkdtemp(prefix=f"eval-{task['id']}-",
                                 dir=workspace_root)).resolve()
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
        grades = [grade(g, work, before,
                        require_sandbox=agent.startswith("sandbox:"))
                  for g in task["graders"]]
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
def sandbox_policy_record() -> dict:
    """Default sandbox posture recorded in every eval summary.

    docs/SANDBOX.md integration point 2: a run's autonomy/egress
    posture is auditable alongside pass counts. Loads the real
    decision layer swarm-history/sandbox_policy.py (pure stdlib,
    imports nothing from this harness); the hyphenated directory is
    not importable as a package, so it is loaded by file path. If
    that file cannot be loaded, fall back to a literal dict
    mirroring its default_policy() and HARD_DENIED.
    """
    try:
        import importlib.util
        path = (Path(__file__).resolve().parents[1]
                / "swarm-history" / "sandbox_policy.py")
        spec = importlib.util.spec_from_file_location("sandbox_policy", path)
        mod = importlib.util.module_from_spec(spec)
        # dataclasses/enum introspect sys.modules while the module
        # executes, so it must be registered before exec_module; the
        # entry is removed afterwards so nothing else is shadowed.
        sys.modules[spec.name] = mod
        try:
            spec.loader.exec_module(mod)
        finally:
            sys.modules.pop(spec.name, None)
        policy = mod.default_policy()
        return {
            "autonomy": policy.autonomy.value,
            "egressAllowlist": policy.to_dict()["egressAllowlist"],
            "hardDenials": sorted(mod.HARD_DENIED),
        }
    except Exception:
        # Literal mirror of swarm-history/sandbox_policy.py
        # (default_policy() + HARD_DENIED); used only when that
        # module cannot be loaded from this checkout.
        return {
            "autonomy": "supervised",
            "egressAllowlist": [],
            "hardDenials": ["payment", "read_secrets", "use_credentials",
                            "change_policy"],
        }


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
        "sandboxPolicy": sandbox_policy_record(),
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
            "cost_usd": (round(sum(t["cost_usd"] for t in traces), 6)
                         if traces and all(t.get("cost_usd") is not None
                                           for t in traces) else None),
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
    policy = summary.get("sandboxPolicy") or {}
    egress = policy.get("egressAllowlist") or []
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
        f"- Sandbox policy: autonomy {policy.get('autonomy', 'unknown')}, "
        f"egress allowlist "
        f"{'empty' if not egress else str(len(egress)) + ' rule(s)'}",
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
    if a.get("blocked") or b.get("blocked"):
        raise ValueError(
            "cannot compare a blocked run (warmup gate failed, "
            "no trials ran); rerun with a ready backend")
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


def _atomic_write_text(path: Path, text: str) -> None:
    fh = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8",
                                     dir=path.parent, prefix=f".{path.name}.",
                                     delete=False)
    temp = Path(fh.name)
    try:
        with fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="eval.harness")
    sub = parser.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run")
    run.add_argument("--suite", default=str(Path(__file__).with_name("tasks.json")))
    run.add_argument("--agent", required=True,
                     help="lying | noop | pi:<provider>:<model> | command:<template>")
    run.add_argument("--trials", type=int, default=3)
    run.add_argument("--out", required=True)
    run.add_argument("--resume", action="store_true",
                     help="resume completed trials from a matching checkpoint in --out")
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
        try:
            print(compare(a, b))
        except ValueError as exc:
            parser.error(str(exc))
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
    checkpoint = out / "checkpoint.json"
    run_identity = {
        "suite": suite["name"], "suite_version": suite["version"],
        "agent": args.agent, "trials_per_task": args.trials,
        "cost_per_trial_usd": args.cost_per_trial_usd,
        "task_ids": [task["id"] for task in suite["tasks"]],
        "tasks_sha256": hashlib.sha256(
            json.dumps(suite["tasks"], sort_keys=True).encode("utf-8")
        ).hexdigest(),
    }
    traces = []
    if not args.resume:
        checkpoint.unlink(missing_ok=True)
    elif checkpoint.exists():
        try:
            saved = json.loads(checkpoint.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            parser.error(f"cannot read checkpoint: {checkpoint}")
        if not isinstance(saved, dict) or not isinstance(saved.get("traces"), list):
            parser.error(f"invalid checkpoint: {checkpoint}")
        for key, value in run_identity.items():
            if saved.get(key) != value:
                parser.error(f"checkpoint does not match this run: {key}")
        traces = saved["traces"]
    completed = {(trace["task"], trace["trial"]) for trace in traces}
    gate = ({"url": None, "ready": None, "waited_s": 0.0,
             "detail": "warmup skipped"} if args.no_warmup
            else warmup(args.agent, timeout=args.warmup_timeout))
    print(f"warmup: {gate}", flush=True)
    if gate["ready"] is False:
        print("warmup gate FAILED: backend not ready; not dispatching "
              "trials that would burn timeouts. Start/warm the backend "
              "or pass --no-warmup.", file=sys.stderr)
        # Replace any previous run's outputs: a blocked rerun must
        # not leave stale passes for the ledger/report to import.
        summary = summarise(suite, args.agent, args.trials, [])
        summary["warmup"] = gate
        summary["blocked"] = True
        _atomic_write_text(out / "results.json", json.dumps(summary, indent=2))
        _atomic_write_text(out / "trace.jsonl", "")
        _atomic_write_text(
            out / "report.md", render_report(summary)
            + "\n**BLOCKED: warmup gate failed; no trials ran.**\n")
        return 2
    for task in suite["tasks"]:
        for trial in range(1, args.trials + 1):
            if (task["id"], trial) in completed:
                continue
            trace = run_trial(
                task, args.agent, trial,
                out / "workspaces" if args.keep_workspaces else None,
                workspace_root=(Path(args.workspace_root).expanduser()
                                if args.workspace_root else None),
                cost_per_trial_usd=args.cost_per_trial_usd)
            traces.append(trace)
            _atomic_write_text(checkpoint, json.dumps({**run_identity, "traces": traces}))
            print(f"{task['id']} trial {trial}: "
                  f"{'PASS' if trace['passed'] else 'FAIL ' + str(trace['failure'])}"
                  f" {trace['duration_s']}s", flush=True)
    summary = summarise(suite, args.agent, args.trials, traces)
    summary["warmup"] = gate
    report = render_report(summary)
    _atomic_write_text(out / "results.json", json.dumps(summary, indent=2))
    _atomic_write_text(out / "trace.jsonl",
                       "".join(json.dumps(trace) + "\n" for trace in traces))
    _atomic_write_text(out / "report.md", report)
    checkpoint.unlink(missing_ok=True)
    print(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
