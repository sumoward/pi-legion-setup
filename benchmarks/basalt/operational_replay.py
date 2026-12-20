"""Synthetic operational trace. Never a performance result or acceptance gate."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import threading

from benchmarks.basalt.client import validate_loopback_url
from scripts.task_timing import build_attempt_event, identifier, sanitize_event, summarize_attempts

SCHEMA_VERSION = "pi-swarm.operational-replay.v1"
LAUNCH_PATH = "benchmarks.basalt.operational_replay"
JOB_FIXTURE = "builder_tool_review+mixed_contention"
EXPECTED_OUTPUTS = (
    "cold_builder_retried", "warm_unchanged_prefix_hit", "warm_changed_prefix_miss",
    "tool_result_accepted", "review_test_passed", "mixed_trace_completed",
)
PRIORITY = ("interactive", "dictation", "batch")
TOOLS = (
    {"name": "read", "arguments": {"path": "fixture.txt"}},
    {"name": "patch", "arguments": {"path": "fixture.txt", "before": "old", "after": "new"}},
    {"name": "test", "arguments": {"suite": "fixture", "expected": "new"}},
)


@dataclass
class MockClock:
    _ms: float = 0.0

    def now_ms(self):
        return self._ms

    def advance_ms(self, delta):
        if not 0 <= delta < float("inf"):
            raise ValueError("mock clock requires a finite nonnegative delta")
        self._ms += delta


def _sha(value):
    return value if isinstance(value, str) and re.fullmatch(r"[0-9a-fA-F]{7,64}", value) else "unknown"


def build_replay_manifest(events, *, status="unverified", source_sha=None, deployed_sha=None,
                          profile="basalt-default", verified_outputs=()):
    rows = [sanitize_event(event) for event in events]
    verified = [output for output in EXPECTED_OUTPUTS if output in verified_outputs]
    if status not in ("pass", "fail", "unverified"):
        raise ValueError("invalid replay status")
    if status == "pass" and len(verified) != len(EXPECTED_OUTPUTS):
        raise ValueError("replay pass requires all fixture outputs")
    return {
        "schema_version": SCHEMA_VERSION,
        "synthetic_clock": True,
        "counts_as_performance_result": False,
        "counts_as_gate_pass": False,
        "source_sha": _sha(source_sha),
        "deployed_sha": _sha(deployed_sha),
        "launch_path": LAUNCH_PATH,
        "profile": identifier(profile) or "unknown",
        "job_fixture": JOB_FIXTURE,
        "expected_outputs": list(EXPECTED_OUTPUTS),
        "verified_outputs": verified,
        "status": status,
        "timing_summary": summarize_attempts(rows),
        "events": rows,
    }


def _post(endpoint, payload):
    scheme, host, port, path = endpoint
    connection = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
    conn = connection(host, port, timeout=5)
    try:
        conn.request("POST", path, json.dumps(payload), {"Content-Type": "application/json"})
        response = conn.getresponse()
        if response.status != 200:
            return response.status, {}
        row = json.loads(response.read(65536))
        return response.status, row if isinstance(row, dict) else {}
    except TimeoutError:
        return None, {}
    except (OSError, http.client.HTTPException, ValueError):
        return 0, {}
    finally:
        conn.close()


def _apply_tools(calls):
    """Execute only the fixture's exact tool calls against in-memory state."""
    if calls != list(TOOLS):
        return None
    content = "old"
    results = []
    for call in calls:
        args = call["arguments"]
        if call["name"] == "read":
            results.append({"name": "read", "content": content})
        elif call["name"] == "patch":
            content = content.replace(args["before"], args["after"])
            results.append({"name": "patch", "content": content})
        else:
            results.append({"name": "test", "passed": content == args["expected"]})
    return results


def run_replay(base_url, *, clock=None, source_sha=None, deployed_sha=None, profile="basalt-default"):
    """Run the fixed fixture over HTTP; the virtual queue is independent of wire timing."""
    parsed = validate_loopback_url(base_url)
    if parsed.username is not None or parsed.password is not None or parsed.query or parsed.fragment:
        raise ValueError("replay requires a loopback mock URL without credentials, query or fragment")
    host = "127.0.0.1" if parsed.hostname == "localhost" else parsed.hostname
    endpoint = parsed.scheme, host, parsed.port, parsed.path.rstrip("/") + "/operational-replay"
    clock = MockClock() if clock is None else clock
    events, verified = [], set()

    def record(task, attempt, status, reply, *, valid, queue, readiness, elapsed, calls=None, tool_ms=None,
               first_output=None, settle=None):
        usage = reply.get("usage")
        usage = usage if valid and isinstance(usage, dict) else {}
        events.append(build_attempt_event(
            task, attempt, role=task, provider="basalt", model="replay-fixture",
            queue_wait_ms=queue, readiness_ms=readiness, total_ms=queue + elapsed,
            first_output_ms=first_output if valid else None, tool_time_ms=tool_ms,
            settle_ms=settle, tool_calls=calls, retries=attempt - 1,
            outcome="success" if valid else "timeout" if status is None else "failed",
            **{k: usage[k] for k in ("input_tokens", "output_tokens", "cache_read_tokens",
                                     "cache_write_tokens", "usage_source") if k in usage},
        ))

    def step(task, attempt, context, *, readiness=0, tool_results=None):
        start = clock.now_ms()
        clock.advance_ms(readiness)
        status, reply = _post(endpoint, {
            "stage": task, "attempt": attempt, "context": context,
            **({"tools": TOOLS} if task == "builder" else {}),
            **({"tool_output": tool_results} if tool_results is not None else {}),
        })
        clock.advance_ms(5)
        return start, status, reply

    start, status, reply = step("builder", 1, "fixture-original", readiness=30)
    attempt = 1
    readiness = 30
    if status == 503:
        record("builder", 1, status, reply, valid=False, queue=0, readiness=readiness,
               elapsed=clock.now_ms() - start)
        attempt, readiness = 2, 0
        start, status, reply = step("builder", attempt, "fixture-original")
    results = _apply_tools(reply.get("tool_calls")) if status == 200 else None
    if results is not None:
        clock.advance_ms(3)
    record("builder", attempt, status, reply, valid=results is not None, queue=0, readiness=readiness,
           elapsed=clock.now_ms() - start, calls=len(results) if results is not None else None,
           tool_ms=3 if results is not None else None, first_output=5)
    if results is not None and attempt == 2:
        verified.add("cold_builder_retried")

    if results is not None:
        start, status, reply = step("tool_result", 1, "fixture-original", tool_results=results)
        accepted = status == 200 and reply.get("result_accepted") is True
        hit = accepted and reply.get("prefix_hit") is True
        if hit:
            verified.add("warm_unchanged_prefix_hit")
        if accepted:
            verified.add("tool_result_accepted")
        record("tool_result", 1, status, reply, valid=hit, queue=0, readiness=0,
               elapsed=clock.now_ms() - start, first_output=5)
        if accepted:
            start, status, reply = step("review_test", 1, "fixture-changed", tool_results=results)
            reviewed = status == 200 and reply.get("review_passed") is True
            miss = status == 200 and reply.get("prefix_hit") is False
            if reviewed:
                verified.add("review_test_passed")
            if miss:
                verified.add("warm_changed_prefix_miss")
            clock.advance_ms(2)
            record("review_test", 1, status, reply, valid=reviewed and miss, queue=0, readiness=0,
                   elapsed=clock.now_ms() - start, first_output=5, settle=2)

    queued = clock.now_ms()
    with ThreadPoolExecutor(max_workers=len(PRIORITY)) as executor:
        pending = {
            job: executor.submit(_post, endpoint, {"stage": "mixed_contention", "class": job})
            for job in reversed(PRIORITY)
        }
        for job in PRIORITY:
            queue = clock.now_ms() - queued
            status, reply = pending[job].result()
            valid = status == 200 and reply.get("completed_class") == job
            clock.advance_ms(5)
            record(job, 1, status, reply, valid=valid, queue=queue, readiness=0, elapsed=5, first_output=5)
    if all(row["outcome"] == "success" for row in events[-len(PRIORITY):]):
        verified.add("mixed_trace_completed")
    manifest = build_replay_manifest(
        events, status="pass" if len(verified) == len(EXPECTED_OUTPUTS) else "fail",
        source_sha=source_sha, deployed_sha=deployed_sha, profile=profile, verified_outputs=verified,
    )
    manifest["contention_priority"] = list(PRIORITY)
    return manifest


class ReplayMockHandler(BaseHTTPRequestHandler):
    """Ephemeral loopback fixture, not a Basalt API or a live-model adapter."""

    def log_message(self, *_):
        pass

    def do_POST(self):
        if self.path != "/v1/operational-replay":
            self.send_error(404)
            return
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        stage = payload.get("stage")
        if stage == "builder":
            if payload.get("attempt") == 1:
                self.send_response(503)
                self.end_headers()
                return
            response = {"tool_calls": payload["tools"]}
        elif stage in ("tool_result", "review_test"):
            response = {
                "prefix_hit": payload.get("context") == "fixture-original",
                "result_accepted": payload.get("tool_output") == _apply_tools(list(TOOLS)),
                "review_passed": payload.get("tool_output") == _apply_tools(list(TOOLS)),
                "usage": {"cache_read_tokens": 9 if stage == "tool_result" else 0,
                          "usage_source": "measured"},
            }
        elif stage == "mixed_contention":
            response = {"completed_class": payload.get("class")}
        else:
            self.send_error(400)
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(response).encode("utf-8"))


def self_test(**metadata):
    with ThreadingHTTPServer(("127.0.0.1", 0), ReplayMockHandler) as server:
        worker = threading.Thread(target=server.serve_forever)
        worker.start()
        try:
            return run_replay(f"http://127.0.0.1:{server.server_port}/v1", **metadata)
        finally:
            server.shutdown()
            worker.join()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    endpoint = parser.add_mutually_exclusive_group(required=True)
    endpoint.add_argument("--base-url", help="loopback replay fixture endpoint, not a live Basalt URL")
    endpoint.add_argument("--self-test", action="store_true", help="start an ephemeral loopback mock")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--profile", default="basalt-default")
    parser.add_argument("--source-sha")
    parser.add_argument("--deployed-sha")
    args = parser.parse_args(argv)
    metadata = dict(profile=args.profile, source_sha=args.source_sha, deployed_sha=args.deployed_sha)
    try:
        manifest = self_test(**metadata) if args.self_test else run_replay(args.base_url, **metadata)
        args.out.write_text(json.dumps(manifest, separators=(",", ":"), allow_nan=False) + "\n",
                            encoding="utf-8", newline="\n")
    except (OSError, ValueError) as exc:
        parser.exit(1, f"Operational replay failed: {exc}\n")
    return 0 if manifest["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
