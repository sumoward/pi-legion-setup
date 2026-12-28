#!/usr/bin/env python3
"""Answer one request from stdin: Pi Swarm lead in Herdr first, Legion Ollama second.

The first output line always names the path that handled the request.
An idle Basalt is woken first. Ollama answers only when Basalt is not running:
both engines do not fit on the GPU together. A request the lead accepted is re-run only if Basalt then fails and the lead
stopped without calling any tool. Stdlib only, no imports from this repo.
"""
import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid

HOME = Path.home()
BASALT_URL = os.environ.get("PI_BASALT_URL", "http://127.0.0.1:8080")
WORKSPACE = os.environ.get("PI_HERDR_WORKSPACE", "pi-swarm")
REPO = os.environ.get("PI_REPO", str(HOME / "code/pi-legion-setup"))
TIMEOUT = int(os.environ.get("PI_ASK_TIMEOUT", "900"))
WAKE_SEC = int(os.environ.get("PI_BASALT_WAKE_SEC", "60"))
FALLBACK = ("ollama", "qwen3.5:9b")
LOCAL_PROVIDERS = ("basalt", "ollama")
# Non-interactive SSH shells do not load the profile that adds these.
os.environ["PATH"] = f"{HOME}/.npm-global/bin:{HOME}/.local/bin:" + os.environ.get("PATH", "/usr/bin:/bin")


class Unavailable(Exception):
    """The swarm cannot take the request: fall back."""


class Failed(Exception):
    """The lead has the request but returned no answer: do not run it twice."""


def get_json(url):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=5) as response:
        return json.loads(response.read(2**20))


def wake_basalt():
    """Basalt unloads its model when idle; one tiny request loads it again."""
    deadline = time.monotonic() + WAKE_SEC
    body = json.dumps({"model": "qwen4", "messages": [{"role": "user", "content": "ping"}], "max_tokens": 1})
    request = urllib.request.Request(f"{BASALT_URL}/v1/chat/completions", body.encode(),
                                     {"Content-Type": "application/json"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=max(1, WAKE_SEC)) as response:
            response.read(2**20)
    except (OSError, ValueError):
        pass  # the health check below decides
    while True:
        try:
            if get_json(f"{BASALT_URL}/health").get("loaded") is True:
                return True
        except (OSError, ValueError, AttributeError):
            pass
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.25)


def basalt_running():
    try:
        get_json(f"{BASALT_URL}/health")
    except urllib.error.HTTPError:
        return True
    except (OSError, ValueError):
        return False
    return True


def check_basalt():
    try:
        loaded = get_json(f"{BASALT_URL}/health").get("loaded") is True or wake_basalt()
        models = [row.get("id") for row in get_json(f"{BASALT_URL}/v1/models").get("data", [])]
    except (OSError, ValueError, AttributeError) as exc:
        raise Unavailable(f"Basalt health check failed ({exc})") from exc
    if not loaded or models != ["qwen4"]:
        raise Unavailable("Basalt health check failed (qwen4 not loaded)")


def herdr(*args, timeout=30):
    binary = os.environ.get("HERDR_BIN") or shutil.which("herdr") or "herdr"
    try:
        proc = subprocess.run([binary, *args], capture_output=True, text=True, timeout=timeout)
        if proc.returncode:
            raise RuntimeError((proc.stderr or proc.stdout).strip()[:300] or f"herdr exit {proc.returncode}")
        return json.loads(proc.stdout)["result"]
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"{type(exc).__name__}: {exc}"[:300]) from exc


def swarm_panes():
    """Labelled panes of the swarm workspace."""
    spaces = [w for w in herdr("workspace", "list")["workspaces"] if w.get("label") == WORKSPACE]
    if not spaces:
        raise RuntimeError(f"no {WORKSPACE} workspace")
    space = max(spaces, key=lambda w: bool(w.get("focused")))["workspace_id"]
    return {p["label"]: p for p in herdr("pane", "list")["panes"]
            if p.get("workspace_id") == space and p.get("label")}


def find_lead():
    """Return (lead pane id, worker labels, session file) once the lead can accept a prompt."""
    try:
        panes = {label: pane["pane_id"] for label, pane in swarm_panes().items()}
        if "lead" not in panes:
            raise RuntimeError("no lead pane")
        agent = herdr("agent", "get", panes["lead"])["agent"]
        if agent.get("agent") != "pi":
            raise RuntimeError("lead pane is not running Pi")
        if agent.get("agent_status") not in ("idle", "done"):
            raise RuntimeError(f"lead is {agent.get('agent_status')}")
        session = agent.get("agent_session") or {}
        if session.get("kind") != "path":
            raise RuntimeError("lead has no Pi session file; run `herdr integration install pi` and restart it")
        try:
            provider = Path(session["value"] + ".provider").read_text().strip()
        except OSError:
            raise RuntimeError("cannot verify the lead's model; install pi-swarm-model.ts and restart the lead")
        if provider not in LOCAL_PROVIDERS:
            raise RuntimeError(f"lead is on non-local provider {provider or 'unknown'}")
    except (RuntimeError, KeyError, TypeError) as exc:
        raise Unavailable(f"swarm dispatcher check failed ({exc})") from exc
    workers = sorted(label for label in panes if label.startswith("worker"))
    return panes["lead"], workers, session["value"]


def text_of(message):
    content = message.get("content")
    if isinstance(content, str):
        return content
    return "\n".join(part.get("text", "") for part in content or [] if part.get("type") == "text").strip()


def entries(session):
    try:
        lines = Path(session).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            yield entry


def lead_turn(session, marker):
    """(lead received the marked prompt, its last reply, it called a tool)."""
    accepted, ours, reply, used_tools = False, False, None, False
    for entry in entries(session):
        message = entry.get("message") or {}
        if message.get("role") == "user":
            ours = marker in text_of(message)
            accepted = accepted or ours
        elif message.get("role") == "assistant" and ours:
            reply = message
            used_tools = used_tools or any(
                part.get("type") == "toolCall" for part in message.get("content") or []
                if isinstance(part, dict))
    return accepted, reply, used_tools


def ask_swarm(request):
    check_basalt()
    with (HOME / ".pi-ask.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise Unavailable("swarm dispatcher is busy with another request") from exc
        pane, workers, session = find_lead()
        marker = f"[swarm-request {uuid.uuid4().hex[:8]}]"
        delegate = (f" You may delegate to {', '.join(workers)} with "
                    f"`herdr agent prompt <pane-id> \"<subtask>\" --wait` (ids: `herdr pane list`)."
                    if workers else "")
        prompt = (f"{marker} Request from Brian's Dell. You are the swarm lead.{delegate} "
                  f"End your turn with the final answer for Brian.\n\n{request}")
        error = None
        try:
            herdr("agent", "prompt", pane, prompt, "--wait", "--timeout", str(TIMEOUT * 1000),
                  timeout=TIMEOUT + 30)
        except RuntimeError as exc:
            error = str(exc)
        try:
            agent = herdr("agent", "get", pane)["agent"]
            session, status = agent["agent_session"]["value"], agent.get("agent_status")
        except (RuntimeError, KeyError, TypeError):
            status = None
        accepted, reply, used_tools = lead_turn(session, marker)
    if reply and reply.get("stopReason") == "stop" and text_of(reply):
        return f"{reply.get('provider')}/{reply.get('model')}", text_of(reply)
    timed_out = bool(error) and "timeout" in error.lower()
    if not accepted and not timed_out:
        check_basalt()
        if error:
            raise Unavailable(f"swarm dispatcher did not start the request ({error}); check the lead pane")
    elif accepted and not used_tools and status in ("idle", "done"):
        check_basalt()
    if timed_out:
        raise Failed(f"no answer after {TIMEOUT}s; the lead may still be working")
    if status == "blocked":
        raise Failed("the lead is waiting for an approval or answer")
    detail = (reply or {}).get("errorMessage") or (reply or {}).get("stopReason") or "no reply in its session"
    raise Failed(f"the lead returned no answer ({detail})")


def work_dir():
    """The lead's checkout, so relative paths mean the same on both paths.

    A resumed session keeps its own directory, whatever the pane's is.
    """
    session_dir = pane_dir = None
    try:
        pane = swarm_panes()["lead"]
        pane_dir = pane.get("foreground_cwd") or pane.get("cwd")
        session = herdr("agent", "get", pane["pane_id"])["agent"]["agent_session"]["value"]
        session_dir = next((e.get("cwd") for e in entries(session) if e.get("type") == "session"), None)
    except (RuntimeError, KeyError, TypeError):
        pass
    return next((d for d in (session_dir, pane_dir, REPO) if d and os.path.isdir(d)), HOME)


def ask_ollama(request):
    provider, model = FALLBACK
    try:
        proc = subprocess.run(
            [os.environ.get("PI_BIN", "pi"), "--print", "--no-session",
             # Unlike the queue, this Pi is not sandboxed: it may look but not act.
             "--tools", "read,grep,find,ls", "--provider", provider, "--model", model],
            input=request, capture_output=True, text=True, timeout=TIMEOUT, cwd=work_dir())
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Failed(f"{type(exc).__name__}: {exc}"[:300]) from exc
    if proc.returncode or not proc.stdout.strip():
        raise Failed((proc.stderr.strip() or "empty reply")[-300:])
    return proc.stdout.strip()


def main():
    request = sys.stdin.read().strip()
    if not request:
        print("[not handled: empty request]")
        return 2
    try:
        model, answer = ask_swarm(request)
        print(f"[handled by: Pi Swarm lead in Herdr, {model}]\n{answer}")
        return 0
    except Failed as exc:
        print(f"[handled by: Pi Swarm lead in Herdr, NO ANSWER: {exc}. Not re-run on Ollama; "
              "look at the lead pane.]")
        return 1
    except Unavailable as exc:
        reason = str(exc)
    if basalt_running():
        print(f"[not handled: {reason}. Basalt is running, so Ollama was not loaded beside it; try again shortly]")
        return 1
    name = "/".join(FALLBACK)
    try:
        answer = ask_ollama(request)
    except Failed as exc:
        print(f"[not handled: {reason}; fallback {name} also failed: {exc}]")
        return 1
    print(f"[handled by: FALLBACK Legion Ollama {name}, not the swarm: {reason}]\n{answer}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
