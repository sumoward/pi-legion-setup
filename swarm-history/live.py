"""Read-only queue and terminal snapshots for the live dashboard.

Run directly for the same view in a terminal: python3 swarm-history/live.py
"""
import argparse
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from threading import Semaphore

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import status
import voice
from redaction import redact_line
from supervisor.herdr_runner import JOB_ROLES, HerdrClient, HerdrUnavailableError

STATES = (("claimed", "running"), ("queued", "queued"),
          ("done", "done"), ("failed", "failed"),
          ("needs_review", "needs review"))
JOB_ID = re.compile(r"[a-z0-9._-]{1,40}")
PANE_ID = re.compile(r"w[0-9]+:p[0-9]+")
AGENT_LABEL = re.compile(r"[a-z][a-z0-9_-]{0,31}")
HERDR_READ_SLOTS = Semaphore(2)
ANSI = re.compile(
    r"(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]"
    r"|(?:\x1b\]|\x9d)[^\x07\x1b\x9c]*(?:\x07|\x1b\\|\x9c|\Z)"
    r"|(?:\x1b[P^_X]|[\x90\x98\x9e\x9f])[^\x1b\x9c]*(?:\x1b\\|\x9c|\Z)"
    r"|\x1b[ -/]*[@-Z\\-_]"
)
PRIVATE_KEY = re.compile(
    r"-----BEGIN [^\r\n]*PRIVATE KEY-----.*?(?:-----END [^\r\n]*PRIVATE KEY-----|\Z)",
    re.DOTALL)
PRIVATE_KEY_TAIL = re.compile(r"\A.*?-----END [^\r\n]*PRIVATE KEY-----", re.DOTALL)
ROLES = [row[0] for row in JOB_ROLES]
REPO = Path(__file__).resolve().parents[1]
PAGE = Path(__file__).with_name("live.html").read_text(encoding="utf-8")


def valid_id(value):
    return (isinstance(value, str) and JOB_ID.fullmatch(value) is not None
            and value not in {".", ".."} and status._text(value) == value)


def _dict(value):
    return value if isinstance(value, dict) else {}


def _open_regular(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise OSError("not a regular file")
        return os.fdopen(fd, "rb"), info
    except BaseException:
        os.close(fd)
        raise


def _receipt(path):
    try:
        source, info = _open_regular(path)
        with source:
            if info.st_size > status.MAX_FILE_BYTES:
                return None
            raw = source.read(status.MAX_FILE_BYTES + 1)
        if len(raw) > status.MAX_FILE_BYTES:
            return None
        task = json.loads(raw)
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(task, dict):
        return None
    value = task.get("id", path.stem)
    if not isinstance(value, str):
        return None
    key = re.sub(r"[^a-z0-9._-]+", "-", value.lower()).strip("-")[:40].rstrip("-")
    if not valid_id(key):
        return None
    mtime = datetime.fromtimestamp(info.st_mtime, timezone.utc).isoformat()
    return key, task, mtime


def _receipts(queue, folder, key=None):
    directory = queue / folder
    if directory.is_symlink():
        return
    direct = None
    if key is not None:
        direct = directory / (key + ".json")
        receipt = _receipt(direct)
        if receipt and receipt[0] == key:
            yield receipt
            return
    for path in directory.glob("*.json"):
        if path == direct:
            continue
        receipt = _receipt(path)
        if receipt and (key is None or receipt[0] == key):
            yield receipt


def _log_paths(logs, key, evidence):
    pattern = re.compile(rf"sup-{re.escape(key)}-[a-zA-Z0-9_]+\.log")
    name = evidence.get("logFile")
    preferred = None
    if isinstance(name, str) and name and "\0" not in name:
        path = Path(name)
        if not path.is_absolute():
            path = logs / path
        if pattern.fullmatch(path.name) and path.parent == logs:
            preferred = path
            yield path
    candidates = []
    for path in logs.glob(f"sup-{key}-*.log"):
        if path != preferred and pattern.fullmatch(path.name):
            try:
                info = path.lstat()
            except OSError:
                continue
            if stat.S_ISREG(info.st_mode):
                candidates.append((info.st_mtime_ns, path))
    for _, path in sorted(candidates, reverse=True):
        yield path


def _has_log(logs, key, evidence):
    for path in _log_paths(logs, key, evidence):
        try:
            if stat.S_ISREG(path.lstat().st_mode):
                return True
        except OSError:
            continue
    return False


def _fields(state, task, mtime):
    claim = _dict(task.get("_claim"))
    result = _dict(task.get("result"))
    if state == "running" and claim:
        evidence = _dict(claim.get("evidence"))
        stamp = claim.get("at")
    else:
        evidence = result
        stamp = result.get("completedAt") or result.get("at")
    try:
        updated = status._ts(stamp, mtime) if isinstance(stamp, str) else mtime
    except OverflowError:
        updated = mtime
    return evidence, updated


def list_jobs(queue_dir, logs_dir, limit=50):
    """Include every active job, then up to limit recent completed jobs."""
    queue = Path(queue_dir).expanduser()
    logs = Path(logs_dir).expanduser().resolve()
    counts = {}
    active, finished = [], []
    for folder, state in STATES:
        group = []
        for key, task, mtime in _receipts(queue, folder):
            evidence, updated = _fields(state, task, mtime)
            repo = task.get("repo")
            item = {
                "id": key, "state": state, "updated_at": updated,
                "title": status._text(task.get("title"), 120),
                "repo": status._text(Path(repo).name, 80) if isinstance(repo, str) else "",
                "has_log": state != "queued" and _has_log(logs, key, evidence),
            }
            for field, source in (
                ("execution_mode", "executionMode"), ("herdr_pane", "herdrPane"),
                ("herdr_agent", "herdrAgent"), ("herdr_workspace", "herdrWorkspace"),
                ("herdr_tab", "herdrTab"), ("provider", "provider"), ("model", "model"),
                ("status", "status"), ("reason", "reason"), ("detail", "detail"),
            ):
                item[field] = status._text(evidence.get(source))
            item["step"] = _step(evidence) if state == "running" else ""
            group.append(item)
        counts[state] = len(group)
        if state in {"running", "queued"}:
            active.extend(sorted(group, key=_newest, reverse=True))
        else:
            finished.extend(group)
    recent = sorted(finished, key=_newest, reverse=True)[:max(0, limit)]
    return {"counts": counts, "jobs": active + recent, "updated_at": _now()}


def _step(evidence):
    """Which of the four job roles is working, from its Herdr label (<job>-<role>)."""
    role = str(evidence.get("herdrAgent") or "").rpartition("-")[2]
    return f"{role}, step {ROLES.index(role) + 1} of {len(ROLES)}" if role in ROLES else ""


def _when(job):
    """When a job started or finished, in local time."""
    stamp = datetime.fromisoformat(job["updated_at"].replace("Z", "+00:00")).astimezone()
    if job["state"] == "running":
        minutes, seconds = divmod(max(0, int(time.time() - stamp.timestamp())), 60)
        return f"started {stamp:%H:%M}, running {minutes}m {seconds:02}s"
    return f"{'queued' if job['state'] == 'queued' else 'finished'} {stamp:%d %b %H:%M}"


def _model():
    try:
        with urllib.request.urlopen("http://127.0.0.1:8080/health", timeout=2) as response:
            health = json.load(response)
        return f"{status._text(health.get('model'), 40)} {'ready' if health.get('loaded') is True else 'loading'}"
    except (OSError, ValueError, AttributeError):
        pass
    try:
        with urllib.request.urlopen("http://127.0.0.1:11434/api/tags", timeout=2):
            return "Ollama ready"
    except (OSError, ValueError):
        return "not running"


def _output(*argv):
    try:
        return subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""


def system(queue_dir):
    """What is running now: model, dictation, queue, wall and code version."""
    whisper = next((w for w in voice.whisper_status() if w["ok"]), None)
    control = _receipt(Path(queue_dir).expanduser() / "control.json")
    mode = status._text(control[1].get("mode"), 20) if control else "running"
    timer = _output("systemctl", "--user", "is-active", "pi-supervisor.timer") or "unknown"
    panes = _output("tmux", "list-panes", "-t", "pi:wall", "-F", "#{@pi_role}").split()
    return {
        "Model": _model(),
        "Dictation": f"{'GPU' if whisper['port'] == 8765 else 'CPU'} Whisper ready" if whisper else "not running",
        "Queue": mode if timer == "active" else f"{mode}, timer {timer}",
        "Wall": ", ".join(status._text(p, 20) for p in panes) or "not running",
        "Code": _output("git", "-C", str(REPO), "rev-parse", "--short", "HEAD") or "unknown",
    }


def _newest(item):
    return item["updated_at"], item["id"]


def _now():
    return datetime.now(timezone.utc).isoformat()


def _clean(text):
    text = ANSI.sub("", text).replace("\r\n", "\n").replace("\r", "\n")
    text = "".join(c for c in text if c in "\n\t" or c.isprintable())
    text = PRIVATE_KEY.sub("[redacted private key]", text)
    text = PRIVATE_KEY_TAIL.sub("[redacted private key]", text)
    return "\n".join(redact_line(line) for line in text.split("\n"))


def _log_text(text):
    # Headless Pi writes JSON events, including user messages and tool payloads.
    return "".join(line for line in text.splitlines(keepends=True)
                   if not line.lstrip().startswith('{"type"'))


def _tail(logs, key, evidence, max_bytes):
    for path in _log_paths(logs, key, evidence):
        try:
            source, info = _open_regular(path)
            with source:
                start = max(0, info.st_size - max_bytes)
                if start:
                    source.seek(start - 1)
                partial = start and source.read(1) != b"\n"
                raw = source.read(max_bytes)
            if partial:
                # Do not expose a partial first line that might have lost its secret label.
                raw = raw.partition(b"\n")[2]
            return raw.decode("utf-8", errors="replace"), bool(start)
        except OSError:
            continue
    return None, False


def read_job_output(job_id, queue_dir, logs_dir, max_bytes=32768, max_lines=400):
    if not valid_id(job_id):
        raise ValueError("invalid job id")
    queue = Path(queue_dir).expanduser()
    logs = Path(logs_dir).expanduser().resolve()
    for folder, state in (STATES[0], STATES[2], STATES[3], STATES[4], STATES[1]):
        receipt = next(_receipts(queue, folder, job_id), None)
        if receipt:
            break
    else:
        return None
    _, task, mtime = receipt
    evidence, _ = _fields(state, task, mtime)
    pane = evidence.get("herdrPane")
    agent = evidence.get("herdrAgent")
    pane = pane if isinstance(pane, str) and PANE_ID.fullmatch(pane) else ""
    agent = agent if isinstance(agent, str) and AGENT_LABEL.fullmatch(agent) else ""
    text, source, note, truncated = "", None, "", False
    if state == "running" and (pane or agent):
        if HERDR_READ_SLOTS.acquire(blocking=False):
            try:
                text = _clean(HerdrClient().read_agent_output(agent, pane))
            except HerdrUnavailableError:
                pass
            finally:
                HERDR_READ_SLOTS.release()
        if text.strip():
            source = "herdr"
        else:
            note = "Live pane output unavailable. Showing the job log if present."
    if source is None and state != "queued":
        raw, truncated = _tail(logs, job_id, evidence, max_bytes)
        if raw is not None:
            if evidence.get("executionMode") != "herdr":
                raw = _log_text(raw)
            text, source = _clean(raw), "log"
    if not text.strip():
        note = note or ("Waiting to run." if state == "queued" else "No terminal output yet.")
    lines = text.splitlines(keepends=True)
    if len(lines) > max_lines:
        text = "".join(lines[-max_lines:]) if max_lines else ""
        truncated = True
    raw = text.encode("utf-8")
    if len(raw) > max_bytes:
        text = raw[-max_bytes:].decode("utf-8", errors="ignore") if max_bytes else ""
        truncated = True
    return {"id": job_id, "state": state, "source": source, "text": text,
            "truncated": truncated, "herdr_pane": pane, "herdr_agent": agent,
            "updated_at": _now(), "note": note}


def screen(queue, logs, width=100, height=40):
    """One plain-text frame of the live view."""
    data = list_jobs(queue, logs, limit=5)
    lines = [f"PI SWARM  {datetime.now():%H:%M:%S}  read only, Ctrl+C to close", ""]
    lines += [f"{name:<10} {value}" for name, value in system(queue).items()]
    lines += ["", "Jobs       " + ", ".join(f"{count} {state}" for state, count in data["counts"].items())]
    for heading, active in (("ACTIVE", True), ("FINISHED", False)):
        group = [j for j in data["jobs"] if (j["state"] in {"running", "queued"}) is active]
        lines += ["", heading] + (["  none"] if not group else [])
        for job in group[:6]:
            lines.append(f"  {job['state']:<13}{_when(job):<32}{job['id']}")
            if job["step"]:
                lines.append(f"  {'':<13}{job['step']}")
        if len(group) > 6:
            lines.append(f"  and {len(group) - 6} more")
    job = next((j for j in data["jobs"] if j["state"] == "running"), None)
    if job:
        output = read_job_output(job["id"], queue, logs) or {}
        text = [line for line in (output.get("text") or output.get("note") or "").splitlines() if line.strip()]
        room = max(3, height - len(lines) - 3)
        lines += ["", f"--- {job['id']} ---", *text[-room:]]
    else:
        lines += ["", "No job is running."]
    return "\n".join(line[:width] for line in lines[:height - 1])


def main():
    parser = argparse.ArgumentParser(description="Show the live view in this terminal (read only)")
    parser.add_argument("--once", action="store_true", help="print one frame and exit")
    parser.add_argument("--queue", default="~/pi-queue")
    parser.add_argument("--logs", default="~/pi-logs")
    args = parser.parse_args()
    try:
        while True:
            size = shutil.get_terminal_size((100, 40))
            frame = screen(args.queue, args.logs, size.columns, size.lines)
            if args.once:
                print(frame)
                return 0
            print("\x1b[H\x1b[2J" + frame, flush=True)
            time.sleep(3)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
