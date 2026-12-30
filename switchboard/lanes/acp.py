"""ACP lane: one adapter for any Agent Client Protocol agent (SB-14).

Claude, Gemini, Copilot, OpenCode, Codex and Grok all speak the Agent
Client Protocol (ACP) over standard input and output.  This lane runs
the command from the lane file as a subprocess, talks newline-delimited
JSON-RPC 2.0 to it with a reader thread, and presents it to the
switchboard as one ordinary :class:`~switchboard.lanes.base.Lane`.

Wire subset (framing: one JSON message per line; the scripted fake in
``tests/fixtures/fake_acp_agent.py`` agrees):

- client -> agent requests: ``initialize``, ``session/new``,
  ``session/prompt``; client -> agent notification: ``session/cancel``.
- agent -> client: ``session/update`` notifications (text chunks are
  streamed as they arrive) and ``session/request_permission`` requests.

No ACP spec document exists in the repo, so the framing is the
simplest one a line reader can share: newline-delimited JSON.  All six
acp lanes in the shipped lane file are ``enabled: false``, so real
agent compatibility is checked at a later gate, not in tests.

Safety rules (switchboard/CONTRACT.md):

- Text from the agent is data.  A chunk that says "approved" is just
  text; it is streamed and never becomes an approval, a command or a
  route.
- A permission request is answered ``reject`` unless the lane file
  lists that tool kind in ``allowed_permissions`` (operator policy set
  in config, never by agent text).  A ``question`` event is raised
  either way, so the person knows it was asked and what was decided.
- The adapter never merges, publishes, sends, buys, deletes or signs
  in; it only forwards text and reports what happened.
- Anything summarised or stored (permission titles, error text) is
  passed through ``swarm-history/redaction.py`` and truncated.  The
  agent's stderr is discarded, so no token can be logged or stored.

A crashed agent is reported (a live conversation raises, dispatched
tasks get a failure event, health says so) and restarted at most
``max_restarts`` times (default 1), on the next use; after that the
lane says the agent is unavailable instead of retrying forever.
"""

from __future__ import annotations

import importlib.util
import json
import hashlib
import os
import queue
import shlex
import shutil
import subprocess
import threading
import time
from collections import deque
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

from .base import (
    Health, Lane, LaneError, LaneEvent, lane_environment, task_client_id,
    task_field)

_REPO_ROOT = Path(__file__).resolve().parents[2]

# Registry/config keys this lane accepts and ignores, so a lane-file
# entry can be handed over whole.  Anything else unknown is an error.
_IGNORED_CONFIG_KEYS = {"adapter", "enabled", "voice", "url"}

_CHUNK_UPDATE = "agent_message_chunk"
_POLL_INTERVAL = 0.05  # generator wake-up; interrupt latency stays low
_MAX_EVENTS = 200

_INITIALIZE_PARAMS = {
    "protocolVersion": 1,
    "clientCapabilities": {"fs": {"readTextFile": False}, "terminal": False},
}

_redact_line = None


def _clean(text: Any, limit: int = 160) -> str:
    """One plain line of agent text, redacted, safe to speak/store.

    Agent text is data; before it is summarised into an event or an
    error it is collapsed, truncated and passed through
    ``swarm-history/redaction.py``.  If the redaction rules cannot be
    loaded the text is dropped rather than shown raw.
    """
    global _redact_line
    text = " ".join(str(text or "").split())
    if not text:
        return ""
    if _redact_line is None:
        path = _REPO_ROOT / "swarm-history" / "redaction.py"
        try:
            spec = importlib.util.spec_from_file_location(
                "switchboard_acp_redaction", path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            _redact_line = module.redact_line
        except Exception:
            return ""
    return _redact_line(text)[:limit].rstrip()


def _session_key(session: Any) -> Any:
    """Dict key for a session, hashable or not."""
    try:
        hash(session)
    except TypeError:
        return ("id", id(session))
    return ("value", session)


def _text_field(task: Any, *names: str) -> str:
    for name in names:
        value = task_field(task, name)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


class _Turn:
    """One ``session/prompt`` in flight, with its own chunk queue."""

    __slots__ = ("queue",)

    def __init__(self) -> None:
        self.queue: "queue.Queue[tuple[str, Any]]" = queue.Queue()


class _Session:
    """One ACP session: its id, the turn in flight, the cancel flag."""

    __slots__ = ("session_id", "turn", "cancel")

    def __init__(self, session_id: str | None) -> None:
        self.session_id = session_id
        self.turn: _Turn | None = None
        self.cancel = threading.Event()


class _Task:
    """A dispatched task and the events reported for it."""

    __slots__ = ("external_id", "session", "title", "state", "events")

    def __init__(self, external_id: str, session: _Session, title: str) -> None:
        self.external_id = external_id
        self.session = session
        self.title = title
        self.state = "running"
        self.events: deque[LaneEvent] = deque(maxlen=_MAX_EVENTS)


class AcpLane(Lane):
    """Live lane for any agent that speaks ACP over stdin/stdout.

    ``command`` is the argv list from the lane file (a string is split
    shell-style).  ``allowed_permissions`` lists tool kinds the lane
    file allows; every other permission request is rejected and a
    question event is raised either way.  ``max_restarts`` caps the
    automatic restarts of a crashed agent (default 1: restarted once).
    ``request_timeout`` bounds initialize/session-new waits; ``env``
    is merged over the process environment (a ``None`` value removes
    the variable).
    """

    def __init__(
        self,
        id: str = "acp",
        name: str | None = None,
        *,
        command: str | list[str] | tuple[str, ...] | None = None,
        allowed_permissions: Any = (),
        max_restarts: int = 1,
        request_timeout: float = 30.0,
        env: Mapping[str, str | None] | None = None,
        live: bool = True,
        cost_class: str = "included",
        private_ok: bool = False,
        allow_paid: bool = False,
        **extra_config: Any,
    ) -> None:
        unknown = set(extra_config) - _IGNORED_CONFIG_KEYS
        if unknown:
            raise TypeError(
                f"AcpLane got unexpected config keys: {sorted(unknown)}")
        super().__init__(
            id, name or id, live=live, cost_class=cost_class,
            private_ok=private_ok, allow_paid=allow_paid)
        if command is None:
            self._argv: list[str] | None = None
        else:
            argv = shlex.split(command) if isinstance(command, str) \
                else list(command)
            if not argv or not all(isinstance(arg, str) and arg for arg in argv):
                raise ValueError("command must be a non-empty argv list or string")
            self._argv = argv
        self.allowed_permissions = frozenset(
            str(kind) for kind in (allowed_permissions or ()))
        self.max_restarts = max(0, int(max_restarts))
        self.request_timeout = float(request_timeout)
        self._env_overrides = dict(env) if env else {}

        self._lock = threading.RLock()
        self._proc: subprocess.Popen[bytes] | None = None
        self._proc_reader: threading.Thread | None = None
        self._initialized = False
        self._crashed = False
        self._crash_detail = ""
        self._restarts_used = 0
        self._dead_ids: set[int] = set()
        self._dead_procs: list[tuple[subprocess.Popen[bytes],
                                     threading.Thread | None]] = []
        self._stdin_lock = threading.Lock()
        self._next_request_id = 0
        self._pending: dict[Any, dict[str, Any]] = {}
        self._sessions: dict[Any, _Session] = {}
        self._sessions_by_id: dict[str, _Session] = {}
        self._tasks: dict[str, _Task] = {}
        self._by_client_id: dict[str, str] = {}

    def close(self) -> None:
        """Stop the agent process (tests and shutdown; not the contract)."""
        with self._lock:
            procs: list[tuple[subprocess.Popen[bytes],
                              threading.Thread | None]] = []
            if self._proc is not None:
                procs.append((self._proc, self._proc_reader))
                self._proc = None
                self._initialized = False
            procs.extend(self._dead_procs)
            self._dead_procs.clear()
            for proc, _reader in procs:
                self._dead_ids.add(id(proc))
        for proc, reader in procs:
            if proc.poll() is None:
                try:
                    proc.kill()
                except OSError:
                    pass
            try:
                proc.wait(timeout=5)
            except Exception:
                pass
            if reader is not None:
                try:
                    reader.join(timeout=2)
                except RuntimeError:
                    pass
            for stream in (proc.stdin, proc.stdout):
                try:
                    if stream is not None:
                        stream.close()
                except OSError:
                    pass

    # -- health -------------------------------------------------------------

    def _check_health(self) -> Health:
        if self._argv is None:
            return Health(False, f"{self.name} has no agent command "
                                 "in its lane file entry")
        executable = self._argv[0]
        if shutil.which(executable) is None:
            return Health(False, f"{self.name} agent command not found: "
                                 f"{executable}")
        with self._lock:
            if self._crashed:
                return Health(False, self._crash_detail
                              or f"{self.name} agent crashed")
            proc = self._proc
            running = proc is not None and proc.poll() is None
            initialized = self._initialized
        if running and initialized:
            return Health(True, f"{self.name} agent is running")
        return Health(True, f"{self.name} agent is not started yet")

    # -- process plumbing -----------------------------------------------------

    def _merged_env(self) -> dict[str, str]:
        return lane_environment(self._env_overrides)

    def _spawn_locked(self) -> None:
        """Start the agent process and its reader thread.  Holds the lock."""
        assert self._argv is not None
        try:
            proc = subprocess.Popen(
                self._argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                # Discarded, never read: raw agent output is never
                # logged or stored (contract rule 5).
                stderr=subprocess.DEVNULL,
                env=self._merged_env())
        except OSError as exc:
            raise LaneError(f"{self.name} agent could not start: {exc}") from exc
        self._proc = proc
        self._initialized = False
        reader = threading.Thread(
            target=self._read_loop, args=(proc,),
            name=f"acp-{self.id}", daemon=True)
        self._proc_reader = reader
        reader.start()

    def _ensure_ready(self) -> None:
        """Start (or restart once) the agent and complete initialize."""
        restart = False
        with self._lock:
            if self._argv is None:
                raise LaneError(f"{self.name} has no agent command "
                                "in its lane file entry")
            proc = self._proc
            if proc is not None and proc.poll() is not None:
                # A death the reader thread has not reported yet.
                self._report_death(proc, "the agent exited")
            if self._crashed:
                if self._restarts_used >= self.max_restarts:
                    raise LaneError(
                        f"{self.name} agent is unavailable: "
                        f"{self._crash_detail or 'the agent crashed'}")
                restart = True
                self._restarts_used += 1  # the one restart, spent here
            if self._proc is None:
                self._spawn_locked()
            ready = self._initialized
        if not ready:
            # Outside the lock: the reader thread needs it.
            self._request("initialize", dict(_INITIALIZE_PARAMS))
            with self._lock:
                self._initialized = True
                if restart:
                    self._crashed = False
                    self._crash_detail = ""

    def _send_line(self, message: dict) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None:
            raise LaneError(f"{self.name} agent is not running")
        payload = (json.dumps(message) + "\n").encode("utf-8")
        try:
            with self._stdin_lock:
                proc.stdin.write(payload)
                proc.stdin.flush()
        except OSError as exc:
            self._report_death(proc, f"the agent stopped reading: {exc}")
            raise LaneError(f"{self.name} agent is gone") from exc

    def _new_request_id(self) -> int:
        with self._lock:
            self._next_request_id += 1
            return self._next_request_id

    def _request(self, method: str, params: dict,
                 timeout: float | None = None) -> dict:
        """Send a request and wait for its result; raises LaneError."""
        request_id = self._new_request_id()
        slot: queue.Queue = queue.Queue()
        with self._lock:
            self._pending[request_id] = {"queue": slot}
        try:
            self._send_line({"jsonrpc": "2.0", "id": request_id,
                             "method": method, "params": params})
        except LaneError:
            with self._lock:
                self._pending.pop(request_id, None)
            raise
        deadline = time.monotonic() + (
            timeout if timeout is not None else self.request_timeout)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                with self._lock:
                    self._pending.pop(request_id, None)
                raise LaneError(
                    f"{self.name} agent did not answer {method} in time")
            try:
                message = slot.get(timeout=min(remaining, _POLL_INTERVAL))
            except queue.Empty:
                continue
            with self._lock:
                self._pending.pop(request_id, None)
            if message is None:
                raise LaneError(f"{self.name} agent died while handling "
                                f"{method}")
            if "error" in message:
                error = message["error"]
                detail = _clean(error.get("message")
                                if isinstance(error, dict) else error)
                raise LaneError(f"{self.name} refused {method}: "
                                f"{detail or 'unknown reason'}")
            result = message.get("result")
            return result if isinstance(result, dict) else {}

    def _notify(self, method: str, params: dict) -> None:
        self._send_line({"jsonrpc": "2.0", "method": method, "params": params})

    # -- reader thread ----------------------------------------------------------

    def _read_loop(self, proc: subprocess.Popen[bytes]) -> None:
        try:
            while True:
                raw = proc.stdout.readline()
                if not raw:
                    break
                line = raw.decode("utf-8", "replace").strip()
                if not line:
                    continue
                try:
                    message = json.loads(line)
                except ValueError:
                    continue
                if isinstance(message, dict):
                    self._handle_message(message, proc)
        finally:
            self._report_death(proc, "the process ended")

    def _handle_message(self, message: dict, proc) -> None:
        with self._lock:
            if self._proc is not proc:
                return  # a message from an old process; ignore
            has_id = "id" in message
            has_method = "method" in message
        if has_id and has_method:
            self._handle_agent_request(message)
        elif has_id:
            self._handle_response(message)
        elif has_method:
            self._handle_notification(message)

    def _handle_response(self, message: dict) -> None:
        with self._lock:
            entry = self._pending.pop(message.get("id"), None)
        if entry is None:
            return
        slot = entry.get("queue")
        turn = entry.get("turn")
        if turn is None:
            if slot is not None:
                slot.put(message)
            return
        task = entry.get("task")
        result = message.get("result")
        result = result if isinstance(result, dict) else {}
        error = message.get("error")
        stop = str(result.get("stopReason") or "")
        if task is not None:
            self._finish_task(task, stop, error)
        if error is not None:
            detail = _clean(error.get("message")
                            if isinstance(error, dict) else error)
            turn.queue.put(("error", f"{self.name} reported: "
                                     f"{detail or 'an error'}"))
        else:
            turn.queue.put(("stop", stop))

    def _finish_task(self, task: _Task, stop: str, error: Any) -> None:
        with self._lock:
            if task.state != "running":
                return
            title = _clean(task.title, 80) or task.external_id
            if error is not None:
                task.state = "failed"
                detail = _clean(error.get("message")
                                if isinstance(error, dict) else error)
                task.events.append(LaneEvent(
                    key=f"{task.external_id}:failed", kind="failure",
                    summary=f"{self.name} failed {title}: "
                            f"{detail or 'the agent reported an error'}"))
            elif stop == "end_turn":
                task.state = "done"
                task.events.append(LaneEvent(
                    key=f"{task.external_id}:completion",
                    kind="completion",
                    summary=f"{self.name} finished {title}"))
            elif stop == "cancelled":
                task.state = "cancelled"
                task.events.append(LaneEvent(
                    key=f"{task.external_id}:cancelled", kind="cancelled",
                    summary=f"{self.name} cancelled {title}"))
            elif stop == "refusal":
                task.state = "failed"
                task.events.append(LaneEvent(
                    key=f"{task.external_id}:refused", kind="failure",
                    summary=f"{self.name} refused {title}"))
            else:
                # An unknown stop reason is not success (contract).
                task.state = "unknown"
                task.events.append(LaneEvent(
                    key=f"{task.external_id}:unknown-stop", kind="unknown",
                    summary=f"{self.name} cannot confirm the outcome of "
                            f"{title}"))

    def _handle_notification(self, message: dict) -> None:
        if message.get("method") != "session/update":
            return
        params = message.get("params")
        if not isinstance(params, dict):
            return
        update = params.get("update")
        if not isinstance(update, dict) \
                or update.get("sessionUpdate") != _CHUNK_UPDATE:
            return
        content = update.get("content")
        text = content.get("text") if isinstance(content, dict) else None
        if not isinstance(text, str) or not text:
            return
        with self._lock:
            session = self._sessions_by_id.get(params.get("sessionId"))
            turn = session.turn if session is not None else None
        if turn is not None:
            turn.queue.put(("chunk", text))

    def _handle_agent_request(self, message: dict) -> None:
        method = message.get("method")
        params = message.get("params")
        params = params if isinstance(params, dict) else {}
        if method != "session/request_permission":
            self._respond(message.get("id"),
                          error={"code": -32601,
                                 "message": f"unknown method {method}"})
            return
        session_id = params.get("sessionId")
        tool_call = params.get("toolCall")
        tool_call = tool_call if isinstance(tool_call, dict) else {}
        kind = str(tool_call.get("kind") or "unknown")
        title = _clean(tool_call.get("title"), 120)
        options = params.get("options")
        options = options if isinstance(options, list) else []
        # Policy: the lane file (operator config) decides; agent text
        # never does.  Not listed means reject.
        allowed = kind in self.allowed_permissions
        wanted = "allow" if allowed else "reject"
        option_id = None
        for option in options:
            if not isinstance(option, dict):
                continue
            # The protocol's kinds: allow_once, allow_always, reject_once,
            # reject_always. "Always" would outlive the lane file: never.
            if str(option.get("kind") or "") in (wanted, f"{wanted}_once"):
                option_id = option.get("optionId")
                break
        result = {"outcome": (
            {"outcome": "selected", "optionId": option_id}
            if option_id is not None else {"outcome": "cancelled"})}
        try:
            self._respond(message["id"], result=result)
        except LaneError:
            return  # the agent is gone; the death path reports it
        # A question event either way, so the person knows it was asked.
        ask = f"{self.name} needs permission for {kind}"
        if title:
            ask = f"{ask}: {title}"
        decision = ("the lane file allows this kind, so the switchboard "
                    "allowed it" if allowed else "the switchboard rejected it")
        summary = f"{ask}. {decision}."
        with self._lock:
            for task in self._tasks.values():
                if task.session.session_id != session_id \
                        or task.state != "running":
                    continue
                count = sum(1 for event in task.events
                            if event.kind == "question")
                task.events.append(LaneEvent(
                    key=f"{task.external_id}:permission:{count}",
                    kind="question", summary=summary))

    def _respond(self, request_id: Any, *,
                 result: dict | None = None,
                 error: dict | None = None) -> None:
        message: dict[str, Any] = {"jsonrpc": "2.0", "id": request_id}
        if error is not None:
            message["error"] = error
        else:
            message["result"] = result if result is not None else {}
        self._send_line(message)

    # -- crash reporting and the one restart ------------------------------------

    def _report_death(self, proc, reason: str) -> None:
        """Report a dead agent once: wake waiters, fail turns and tasks."""
        with self._lock:
            if id(proc) in self._dead_ids:
                return
            self._dead_ids.add(id(proc))
            if self._proc is proc:
                self._dead_procs.append((proc, self._proc_reader))
                self._proc = None
                self._initialized = False
            code = proc.poll()
            detail = f"{self.name} agent crashed: {reason}"
            if code is not None:
                detail = f"{detail} (exit {code})"
            self._crashed = True
            self._crash_detail = detail
            for slot in list(self._pending.values()):
                slot_queue = slot.get("queue")
                if slot_queue is not None:
                    slot_queue.put(None)
            self._pending.clear()
            for session in list(self._sessions.values()):
                if session.turn is not None:
                    session.turn.queue.put(("crash", detail))
                # A restarted agent does not know the old session.
                session.session_id = None
            self._sessions_by_id.clear()
            for task in self._tasks.values():
                if task.state != "running":
                    continue
                task.state = "failed"
                task.events.append(LaneEvent(
                    key=f"{task.external_id}:crashed", kind="failure",
                    summary=f"{self.name} agent crashed: "
                            f"{_clean(reason, 80) or 'the process ended'}"))

    # -- conversation (live lanes) ------------------------------------------------

    def _converse(self, session: Any, text: str) -> Iterator[str]:
        key = _session_key(session)
        self._wait_for_last_turn(key)
        self._ensure_ready()
        with self._lock:
            proc = self._proc
            ctx = self._sessions.get(key)
            if ctx is None:
                ctx = _Session(None)
                self._sessions[key] = ctx
            need_session = ctx.session_id is None
            turn = _Turn()
            ctx.turn = turn
            ctx.cancel = threading.Event()
        if need_session:
            result = self._request("session/new", {
                "cwd": os.getcwd(), "mcpServers": []})
            session_id = result.get("sessionId")
            if not isinstance(session_id, str) or not session_id:
                raise LaneError(f"{self.name} did not open a session")
            with self._lock:
                if self._proc is not proc:
                    raise LaneError(f"{self.name} agent died opening a session")
                ctx.session_id = session_id
                self._sessions_by_id[session_id] = ctx
        request_id = self._new_request_id()
        with self._lock:
            self._pending[request_id] = {"turn": turn, "session": ctx}
        try:
            self._send_line({"jsonrpc": "2.0", "id": request_id,
                             "method": "session/prompt",
                             "params": {
                                 "sessionId": ctx.session_id,
                                 "prompt": [{"type": "text", "text": text}],
                             }})
        except LaneError:
            with self._lock:
                self._pending.pop(request_id, None)
            raise
        return self._stream(ctx, turn)

    def _wait_for_last_turn(self, key: Any) -> None:
        """Let an interrupted turn end first; its late text has no turn to reach."""
        deadline = time.monotonic() + self.request_timeout
        while True:
            with self._lock:
                ctx = self._sessions.get(key)
                if ctx is None or not any(entry.get("session") is ctx
                                          for entry in self._pending.values()):
                    return
                ctx.turn = None
            if time.monotonic() > deadline:
                raise LaneError(f"{self.name} has not stopped its last answer")
            time.sleep(0.01)

    def _stream(self, ctx: _Session, turn: _Turn) -> Iterator[str]:
        cancel = ctx.cancel
        try:
            while True:
                if cancel.is_set():
                    return
                try:
                    kind, payload = turn.queue.get(timeout=_POLL_INTERVAL)
                except queue.Empty:
                    continue
                if kind == "chunk":
                    yield payload
                elif kind in ("crash", "error"):
                    raise LaneError(payload)
                else:  # "stop"
                    return
        finally:
            with self._lock:
                if ctx.turn is turn:
                    ctx.turn = None

    def _interrupt(self, session: Any) -> None:
        key = _session_key(session)
        with self._lock:
            ctx = self._sessions.get(key)
            if ctx is None:
                return
            ctx.cancel.set()
            session_id = ctx.session_id
            proc = self._proc
        if session_id is not None and proc is not None \
                and proc.poll() is None:
            try:
                self._notify("session/cancel", {"sessionId": session_id})
            except LaneError:
                pass  # the death path reports a gone agent

    # -- dispatched work -----------------------------------------------------------

    def _dispatch(self, task: Any) -> str:
        client_id = task_client_id(task)
        with self._lock:
            known = self._by_client_id.get(client_id)
            if known is not None:
                return known
        self._ensure_ready()
        title = _text_field(task, "title")
        prompt = _text_field(task, "prompt") or title
        if not prompt:
            raise LaneError(f"{self.name} dispatch needs a title or prompt")
        result = self._request("session/new", {
                "cwd": os.getcwd(), "mcpServers": []})
        session_id = result.get("sessionId")
        if not isinstance(session_id, str) or not session_id:
            raise LaneError(f"{self.name} did not open a session")
        with self._lock:
            session = _Session(session_id)
            self._sessions_by_id[session_id] = session
            # From the client id, not a counter: after a restart an old
            # id must never name somebody else's new task.
            digest = hashlib.sha256(client_id.encode("utf-8")).hexdigest()
            external_id = f"{self.id}-{digest[:12]}"
            record = _Task(external_id, session, title or prompt)
            self._tasks[external_id] = record
            self._by_client_id[client_id] = external_id
            turn = _Turn()
            session.turn = turn
            request_id = self._new_request_id()
            self._pending[request_id] = {"turn": turn, "task": record}
            record.events.append(LaneEvent(
                key=f"{external_id}:progress", kind="progress",
                summary=f"{self.name} is working on "
                        f"{_clean(title or prompt, 80) or 'a task'}"))
        try:
            self._send_line({"jsonrpc": "2.0", "id": request_id,
                             "method": "session/prompt",
                             "params": {
                                 "sessionId": session_id,
                                 "prompt": [{"type": "text", "text": prompt}],
                             }})
        except LaneError:
            with self._lock:
                self._pending.pop(request_id, None)
                if record.state == "running":
                    record.state = "failed"
                    record.events.append(LaneEvent(
                        key=f"{external_id}:failed", kind="failure",
                        summary=f"{self.name} could not start the task: "
                                "the agent is gone"))
            raise
        return external_id

    def _poll(self, external_id: str) -> list[LaneEvent]:
        external_id = str(external_id)
        with self._lock:
            record = self._tasks.get(external_id)
            if record is None:
                return [self.unknown_event(external_id,
                                           "no such task on this lane")]
            return list(record.events)

    def _cancel(self, external_id: str) -> bool:
        external_id = str(external_id)
        with self._lock:
            record = self._tasks.get(external_id)
            if record is None or record.state != "running":
                return False
            record.state = "cancelled"
            session_id = record.session.session_id
            title = _clean(record.title, 80) or external_id
            record.events.append(LaneEvent(
                key=f"{external_id}:cancelled", kind="cancelled",
                summary=f"{self.name} cancelled {title}"))
        if session_id is not None:
            try:
                self._notify("session/cancel", {"sessionId": session_id})
            except LaneError:
                pass  # the agent is gone; the death path reported it
        return True


__all__ = ["AcpLane"]
