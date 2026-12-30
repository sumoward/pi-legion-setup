#!/usr/bin/env python3
"""Scripted fake ACP agent for tests (SB-14).

A standalone subprocess, standard library only, no network: it speaks
the same newline-delimited JSON-RPC subset as switchboard/lanes/acp.py
over stdin/stdout, so tests can drive the adapter without any real
agent, sign-in or API key.

Usage::

    python3 fake_acp_agent.py --script SCRIPT.json --record RECORD.jsonl

The script is JSON::

    {"turns": [
       {"match": "substring of the prompt", "actions": [
           {"chunk": "text"},          # stream an agent_message_chunk
           {"write_file": "path"},     # marker for a test handshake
           {"wait_for_file": "path"},  # block until the path exists
           {"wait_cancel": true},      # block until session/cancel arrives
           {"permission": {"kind": "read", "title": "read a file"}},
           {"error": "something went wrong"},  # answer the prompt with an error
           {"stop": "refusal"}         # answer end_turn (the default) or stop
       ]}
     ],
     "default": [ ...actions used when no turn matches... ]}

The first turn whose ``match`` is a substring of the prompt runs once;
later prompts fall through to ``default`` (empty: answer end_turn at
once).  Every observation is appended to the record file as one JSON
object per line (agent_start, initialize, session_new, prompt, chunk,
file_written, permission_requested, permission_reply, cancel,
turn_finished, crash), so a test can assert on what the agent saw and
did by watching files, without sleeping on fixed delays.

Exit codes: 137 on {"crash": true} (so the adapter's crash path can be
tested), 4 on an internal wait timeout (a test bug), 2 on a bad script.
"""

from __future__ import annotations

import argparse
import json
import os
import queue
import sys
import threading
import time

EXIT_CRASH = 137
EXIT_WAIT_TIMEOUT = 4
WAIT_TIMEOUT = 30.0
POLL = 0.01


class FakeAgent:
    def __init__(self, script: dict, record_path: str) -> None:
        self.script = script
        self.record_path = record_path
        self.stdin = sys.stdin.buffer
        self.stdout = sys.stdout.buffer
        self.lock = threading.Lock()
        self.work: queue.Queue = queue.Queue()
        self.responses: queue.Queue = queue.Queue()
        self.cancel_events: dict[str, threading.Event] = {}
        self.session_counter = 0
        self.request_counter = 0
        self.used_turns: set[int] = set()

    # -- record and wire ---------------------------------------------------

    def note(self, **fields) -> None:
        with self.lock:
            with open(self.record_path, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(fields) + "\n")

    def send(self, message: dict) -> None:
        with self.lock:
            self.stdout.write(json.dumps(message).encode("utf-8") + b"\n")
            self.stdout.flush()

    def send_result(self, request_id, result) -> None:
        self.send({"jsonrpc": "2.0", "id": request_id, "result": result})

    def send_error(self, request_id, code, message) -> None:
        self.send({"jsonrpc": "2.0", "id": request_id,
                   "error": {"code": code, "message": message}})

    # -- stdin reader ---------------------------------------------------------

    def read_stdin(self) -> None:
        for raw in self.stdin:
            line = raw.decode("utf-8", "replace").strip()
            if not line:
                continue
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if not isinstance(message, dict):
                continue
            if "method" in message and "id" in message:
                self.work.put(message)
            elif "method" in message:
                self.handle_notification(message)
            elif "id" in message:
                self.responses.put(message)
        self.work.put(None)

    def handle_notification(self, message: dict) -> None:
        if message.get("method") != "session/cancel":
            return
        params = message.get("params") or {}
        session_id = params.get("sessionId")
        self.note(event="cancel", session_id=session_id)
        event = self.cancel_events.get(session_id)
        if event is not None:
            event.set()

    # -- main loop --------------------------------------------------------------

    def run(self) -> None:
        self.note(event="agent_start", pid=os.getpid())
        threading.Thread(target=self.read_stdin, daemon=True).start()
        while True:
            message = self.work.get()
            if message is None:
                return
            method = message.get("method")
            if method == "initialize":
                self.note(event="initialize")
                self.send_result(message["id"], {
                    "protocolVersion": 1,
                    "agentCapabilities": {"loadSession": False},
                })
            elif method == "session/new":
                self.handle_session_new(message)
            elif method == "session/prompt":
                self.handle_prompt(message)
            else:
                self.send_error(message["id"], -32601,
                                f"unknown method {method}")

    def handle_session_new(self, message: dict) -> None:
        if not isinstance(message["params"].get("mcpServers"), list):
            self.send_error(message["id"], -32602, "mcpServers is required")
            return
        self.session_counter += 1
        session_id = f"fake-session-{self.session_counter}"
        self.cancel_events[session_id] = threading.Event()
        self.note(event="session_new", session_id=session_id)
        self.send_result(message["id"], {"sessionId": session_id})

    def pick_turn(self, text: str) -> list:
        for index, turn in enumerate(self.script.get("turns") or []):
            match = turn.get("match")
            if match and match in text and index not in self.used_turns:
                self.used_turns.add(index)
                return list(turn.get("actions") or [])
        return list(self.script.get("default") or [])

    def handle_prompt(self, message: dict) -> None:
        params = message.get("params") or {}
        session_id = params.get("sessionId")
        text = "".join(
            item.get("text", "")
            for item in params.get("prompt") or []
            if isinstance(item, dict) and item.get("type") == "text"
        )
        self.note(event="prompt", session_id=session_id, text=text)
        actions = self.pick_turn(text)
        cancelled = False
        stop_reason = "end_turn"
        for action in actions:
            if "chunk" in action:
                chunk = action["chunk"]
                self.note(event="chunk", session_id=session_id, text=chunk)
                self.send({"jsonrpc": "2.0", "method": "session/update",
                           "params": {"sessionId": session_id, "update": {
                               "sessionUpdate": "agent_message_chunk",
                               "content": {"type": "text", "text": chunk}}}})
            elif "write_file" in action:
                with open(action["write_file"], "w", encoding="utf-8"):
                    pass
                self.note(event="file_written", path=action["write_file"])
            elif "wait_for_file" in action:
                self.wait_for_file(action["wait_for_file"])
            elif action.get("wait_cancel"):
                self.wait_cancel(session_id)
                cancelled = True
            elif "permission" in action:
                self.request_permission(session_id, action["permission"])
            elif "crash" in action:
                self.note(event="crash", session_id=session_id,
                          pid=os.getpid())
                os._exit(EXIT_CRASH)
            elif "error" in action:
                self.send_error(message["id"], -32000, action["error"])
                self.note(event="turn_finished", session_id=session_id,
                          error=action["error"])
                return
            elif "stop" in action:
                stop_reason = action["stop"]
        if cancelled:
            stop_reason = "cancelled"
        self.send_result(message["id"], {"stopReason": stop_reason})
        self.note(event="turn_finished", session_id=session_id,
                  stop_reason=stop_reason)

    # -- blocking helpers (the stdin reader keeps running meanwhile) ------------

    def wait_for_file(self, path: str) -> None:
        deadline = time.monotonic() + WAIT_TIMEOUT
        while not os.path.exists(path):
            if time.monotonic() > deadline:
                self.note(event="fake_timeout", waiting_for=path)
                os._exit(EXIT_WAIT_TIMEOUT)
            time.sleep(POLL)

    def wait_cancel(self, session_id) -> None:
        event = self.cancel_events.get(session_id)
        deadline = time.monotonic() + WAIT_TIMEOUT
        while event is None or not event.is_set():
            if time.monotonic() > deadline:
                self.note(event="fake_timeout", waiting_for="cancel",
                          session_id=session_id)
                os._exit(EXIT_WAIT_TIMEOUT)
            time.sleep(POLL)

    def request_permission(self, session_id, spec: dict) -> None:
        self.request_counter += 1
        request_id = f"fake-permission-{self.request_counter}"
        kind = str(spec.get("kind") or "unknown")
        title = spec.get("title") or ""
        self.send({"jsonrpc": "2.0", "id": request_id,
                   "method": "session/request_permission",
                   "params": {
                       "sessionId": session_id,
                       "toolCall": {"kind": kind, "title": title},
                       "options": [
                           {"optionId": "always", "kind": "allow_always",
                            "name": "Always allow"},
                           {"optionId": "allow", "kind": "allow_once",
                            "name": "Allow once"},
                           {"optionId": "reject", "kind": "reject_once",
                            "name": "Reject"},
                       ],
                   }})
        self.note(event="permission_requested", session_id=session_id,
                  tool_kind=kind, request_id=request_id)
        try:
            reply = self.responses.get(timeout=WAIT_TIMEOUT)
        except queue.Empty:
            self.note(event="fake_timeout", waiting_for="permission_reply")
            os._exit(EXIT_WAIT_TIMEOUT)
        result = reply.get("result")
        result = result if isinstance(result, dict) else {}
        outcome = result.get("outcome")
        outcome = outcome if isinstance(outcome, dict) else {}
        self.note(event="permission_reply", session_id=session_id,
                  tool_kind=kind, request_id=request_id,
                  outcome=outcome.get("outcome"),
                  option_id=outcome.get("optionId"))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Scripted fake ACP agent")
    parser.add_argument("--script", required=True,
                        help="path to the JSON script file")
    parser.add_argument("--record", required=True,
                        help="path of the JSON-lines record file")
    args = parser.parse_args(argv)
    try:
        with open(args.script, encoding="utf-8") as handle:
            script = json.load(handle)
    except (OSError, ValueError) as exc:
        sys.stderr.write(f"cannot read script: {exc}\n")
        return 2
    if not isinstance(script, dict):
        sys.stderr.write("script must be a JSON object\n")
        return 2
    FakeAgent(script, args.record).run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())