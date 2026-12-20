#!/usr/bin/env python3
"""Tests for the Prompt 8 Basalt benchmark harness against local loopback mock servers."""

from __future__ import annotations

import contextlib
import io
import json
import pathlib
import re
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from benchmarks.basalt.client import check_endpoint_health, stream_chat_completion, validate_loopback_url
from benchmarks.basalt.evaluators import evaluate_patch, expand_tool_suite, validate_tool_call
from benchmarks.basalt.gate import evaluate_gate, render_markdown_report
from benchmarks.basalt.harness import (
    DEFAULT_CORPUS_PATH,
    generate_report_from_dir,
    load_corpus,
    main as cli_main,
    run_profile_benchmark,
)
from benchmarks.basalt.thermal import run_thermal_soak


FIXED_PATCHES = {
    "loopback.py": """```python
import ipaddress

def is_loopback_host(host: str) -> bool:
    cleaned = host.strip().lower()
    if not cleaned:
        return False
    if cleaned == "localhost":
        return True
    try:
        return ipaddress.ip_address(cleaned).is_loopback
    except ValueError:
        return False
```""",
    "dedupe.py": """```python
def process_batch(items, seen, worker):
    results = []
    for item in items:
        if item in seen:
            continue
        result = worker(item)
        seen.add(item)
        results.append(result)
    return results
```""",
    "vram.py": """```python
def can_admit(total_mib: int, used_mib: int, requested_mib: int, reserve_mib: int = 512) -> bool:
    vals = (total_mib, used_mib, requested_mib, reserve_mib)
    if any(isinstance(v, bool) or not isinstance(v, int) or v < 0 for v in vals):
        return False
    if used_mib > total_mib:
        return False
    return (used_mib + requested_mib + reserve_mib) <= total_mib
```""",
}

BROKEN_VRAM_PATCH = """```python
def can_admit(total_mib: int, used_mib: int, requested_mib: int, reserve_mib: int = 512) -> bool:
    return True
```"""


def _build_expected_tool_args_from_prompt(prompt: str, tool_name: str) -> dict[str, Any]:
    """Parse deterministic arguments back out of the corpus/suite prompt for the mock server."""
    if tool_name == "read_file":
        m = re.search(r"lines (\d+) through (\d+) of ([^\s]+)", prompt)
        assert m, f"unmatched read_file prompt: {prompt}"
        return {"path": m.group(3), "start_line": int(m.group(1)), "end_line": int(m.group(2))}
    if tool_name == "run_command":
        m = re.search(
            r"command '([^']+)' in (?:working directory|cwd) '([^']+)' with timeout_sec (\d+) and capture_stderr (true|false)",
            prompt,
        )
        assert m, f"unmatched run_command prompt: {prompt}"
        return {
            "command": m.group(1),
            "cwd": m.group(2),
            "timeout_sec": int(m.group(3)),
            "capture_stderr": m.group(4) == "true",
        }
    if tool_name == "search_code":
        m = re.search(
            r"(?:regex )?pattern '([^']+)' (?:under|in) directory '([^']+)' with glob '([^']+)', case_sensitive (true|false), (?:and )?max_results (\d+)",
            prompt,
        )
        assert m, f"unmatched search_code prompt: {prompt}"
        return {
            "pattern": m.group(1),
            "directory": m.group(2),
            "glob": m.group(3),
            "case_sensitive": m.group(4) == "true",
            "max_results": int(m.group(5)),
        }
    if tool_name == "edit_file":
        m = re.search(
            r"(?:on|Edit) '([^']+)' (?:to replace|replacing) old_text '([^']+)' with new_text '([^']+)'(?: and |, )replace_all (true|false)",
            prompt,
        )
        assert m, f"unmatched edit_file prompt: {prompt}"
        return {
            "path": m.group(1),
            "old_text": m.group(2),
            "new_text": m.group(3),
            "replace_all": m.group(4) == "true",
        }
    raise AssertionError(f"unknown tool {tool_name}")


class MockInferenceServer:
    """Loopback SSE OpenAI-compatible mock server simulating Basalt or Ollama."""

    def __init__(
        self,
        *,
        backend: str,
        prefill_tok_s: float,
        decode_tok_s: float,
        corrupt_tool_calls: int = 0,
        schema_bad_tool_calls: int = 0,
        break_vram_patch: bool = False,
    ) -> None:
        self.backend = backend
        self.prefill_tok_s = prefill_tok_s
        self.decode_tok_s = decode_tok_s
        self.corrupt_tool_calls = corrupt_tool_calls
        self.schema_bad_tool_calls = schema_bad_tool_calls
        self.break_vram_patch = break_vram_patch
        self._tool_counter = 0
        self._lock = threading.Lock()

        parent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def do_GET(self) -> None:
                if self.path == "/health" and parent.backend == "basalt":
                    body = json.dumps({"status": "ok", "loaded": True}).encode("utf-8")
                    self.send_response(200)
                elif self.path == "/api/tags" and parent.backend == "ollama":
                    body = json.dumps({"models": [{"name": "qwen3.5:9b"}, {"name": "qwen3.8:27b"}]}).encode("utf-8")
                    self.send_response(200)
                else:
                    body = b'{"error":"not found"}'
                    self.send_response(404)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:
                if self.path != "/v1/chat/completions":
                    self.send_response(404)
                    self.end_headers()
                    return
                length = int(self.headers.get("Content-Length", 0))
                req = json.loads(self.rfile.read(length).decode("utf-8"))
                user_msg = req["messages"][-1]["content"]
                tools = req.get("tools")

                prompt_tokens = max(32, len(user_msg) // 4)
                completion_tokens = 64
                chunks: list[dict[str, Any]] = []

                if tools:
                    tool_name = tools[0]["function"]["name"]
                    args = _build_expected_tool_args_from_prompt(user_msg, tool_name)
                    with parent._lock:
                        parent._tool_counter += 1
                        call_num = parent._tool_counter
                    if call_num <= parent.corrupt_tool_calls:
                        first_key = next(iter(args))
                        if isinstance(args[first_key], str):
                            args[first_key] = args[first_key] + "_corrupted"
                        elif isinstance(args[first_key], int) and not isinstance(args[first_key], bool):
                            args[first_key] = args[first_key] + 1
                    elif call_num <= parent.corrupt_tool_calls + parent.schema_bad_tool_calls:
                        args.pop(next(iter(args)))

                    arg_json = json.dumps(args)
                    mid = len(arg_json) // 2
                    chunks.append(
                        {
                            "choices": [
                                {
                                    "index": 0,
                                    "delta": {
                                        "tool_calls": [
                                            {
                                                "index": 0,
                                                "id": f"call_{call_num}",
                                                "type": "function",
                                                "function": {"name": tool_name, "arguments": arg_json[:mid]},
                                            }
                                        ]
                                    },
                                }
                            ]
                        }
                    )
                    chunks.append(
                        {
                            "choices": [
                                {
                                    "index": 0,
                                    "delta": {
                                        "tool_calls": [
                                            {
                                                "index": 0,
                                                "function": {"arguments": arg_json[mid:]},
                                            }
                                        ]
                                    },
                                }
                            ]
                        }
                    )
                else:
                    needle_match = re.search(r"BASALT-CTX-(\d+)-OK", user_msg)
                    if needle_match:
                        reply = needle_match.group(0)
                        prompt_tokens = int(needle_match.group(1))
                    elif "loopback.py" in user_msg:
                        reply = FIXED_PATCHES["loopback.py"]
                    elif "dedupe.py" in user_msg:
                        reply = FIXED_PATCHES["dedupe.py"]
                    elif "vram.py" in user_msg:
                        reply = BROKEN_VRAM_PATCH if parent.break_vram_patch else FIXED_PATCHES["vram.py"]
                    else:
                        reply = "Deterministic local response verified at temperature zero."

                    half = max(1, len(reply) // 2)
                    chunks.append({"choices": [{"index": 0, "delta": {"content": reply[:half]}}]})
                    chunks.append({"choices": [{"index": 0, "delta": {"content": reply[half:]}}]})

                chunks.append(
                    {
                        "choices": [],
                        "usage": {
                            "prompt_tokens": prompt_tokens,
                            "completion_tokens": completion_tokens,
                        },
                        "timings": {
                            "prompt_per_second": parent.prefill_tok_s,
                            "predicted_per_second": parent.decode_tok_s,
                        },
                    }
                )

                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for obj in chunks:
                    self.wfile.write(f"data: {json.dumps(obj)}\n\n".encode("utf-8"))
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}/v1"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def start(self) -> "MockInferenceServer":
        self.thread.start()
        return self

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class LoopbackValidationTest(unittest.TestCase):
    def test_accepts_loopback_endpoints(self) -> None:
        for url in (
            "http://127.0.0.1:8080/v1",
            "http://localhost:11434/v1",
            "http://[::1]:8080/v1",
        ):
            validate_loopback_url(url)

    def test_rejects_non_loopback_endpoints(self) -> None:
        cgnat_ip = ".".join(map(str, (100, 95, 192, 107)))
        for bad in (
            "http://0.0.0.0:8080/v1",
            "https://api.moonshot.ai/v1",
            "http://192.168.1.50:8080/v1",
            f"http://{cgnat_ip}:8080/v1",
            "ftp://127.0.0.1:8080/v1",
        ):
            with self.assertRaises(ValueError, msg=f"expected ValueError for {bad}"):
                validate_loopback_url(bad)


class CorpusAndEvaluatorsTest(unittest.TestCase):
    def test_corpus_structure_and_tool_expansion(self) -> None:
        corpus = load_corpus(DEFAULT_CORPUS_PATH)
        self.assertEqual(len(corpus["prompts"]), 10)
        self.assertEqual(corpus["temperature"], 0.0)
        self.assertEqual(corpus["runs_per_prompt"], 3)
        self.assertEqual(corpus["context_lengths"], [8192, 32768, 65536, 131072])
        trials = expand_tool_suite(corpus, total_trials=100)
        self.assertEqual(len(trials), 100)
        self.assertEqual(trials[0]["trial_index"], 1)
        self.assertEqual(trials[-1]["trial_index"], 100)

    def test_tool_validator_distinguishes_schema_invalid_vs_silent_corruption(self) -> None:
        corpus = load_corpus(DEFAULT_CORPUS_PATH)
        p04 = next(p for p in corpus["prompts"] if p["id"] == "p04_tool_read_file")
        tool_def = p04["tools"][0]
        expected = p04["expected_tool"]

        ok = validate_tool_call(
            [{"function": {"name": "read_file", "arguments": json.dumps(expected["arguments"])}}],
            tool_def,
            expected,
        )
        self.assertTrue(ok.valid)
        self.assertFalse(ok.silent_arg_corruption)

        # Bool passed where integer expected -> schema invalid, not silent corruption.
        bad_type = validate_tool_call(
            [
                {
                    "function": {
                        "name": "read_file",
                        "arguments": json.dumps(
                            {"path": "config/models.basalt.example.json", "start_line": True, "end_line": 48}
                        ),
                    }
                }
            ],
            tool_def,
            expected,
        )
        self.assertFalse(bad_type.valid)
        self.assertFalse(bad_type.schema_valid)
        self.assertFalse(bad_type.silent_arg_corruption)

        # Valid schema & types, but end_line silently altered from 48 to 49 -> silent corruption!
        corrupt = validate_tool_call(
            [
                {
                    "function": {
                        "name": "read_file",
                        "arguments": json.dumps(
                            {"path": "config/models.basalt.example.json", "start_line": 15, "end_line": 49}
                        ),
                    }
                }
            ],
            tool_def,
            expected,
        )
        self.assertFalse(corrupt.valid)
        self.assertTrue(corrupt.schema_valid)
        self.assertTrue(corrupt.silent_arg_corruption)

    def test_patch_evaluator_supports_unified_diff_and_code_block(self) -> None:
        corpus = load_corpus(DEFAULT_CORPUS_PATH)
        p09 = next(p for p in corpus["prompts"] if p["id"] == "p09_patch_retry_dedupe")

        diff_response = """```diff
--- a/dedupe.py
+++ b/dedupe.py
@@ -4,4 +4,5 @@
         if item in seen:
             continue
+        result = worker(item)
         seen.add(item)
-        results.append(worker(item))
+        results.append(result)
     return results
```"""
        res_diff = evaluate_patch(diff_response, p09["patch_spec"])
        self.assertTrue(res_diff.passed, res_diff.error)
        self.assertEqual(res_diff.mode, "unified_diff")

        res_block = evaluate_patch(FIXED_PATCHES["dedupe.py"], p09["patch_spec"])
        self.assertTrue(res_block.passed, res_block.error)
        self.assertEqual(res_block.mode, "code_block")

        res_fail = evaluate_patch("```python\ndef process_batch(a,b,c): return []\n```", p09["patch_spec"])
        self.assertFalse(res_fail.passed)
        self.assertTrue(res_fail.applied)

        # Disallowed imports / builtins are rejected before subprocess execution.
        res_unsafe = evaluate_patch("```python\nimport os\ndef process_batch(a,b,c): return os.listdir('.')\n```", p09["patch_spec"])
        self.assertFalse(res_unsafe.passed)
        self.assertFalse(res_unsafe.applied)
        self.assertIn("disallowed import", res_unsafe.error or "")

    def test_extra_tool_calls_distinguish_duplicate_vs_corrupted_args(self) -> None:
        corpus = load_corpus(DEFAULT_CORPUS_PATH)
        p04 = next(p for p in corpus["prompts"] if p["id"] == "p04_tool_read_file")
        tool_def = p04["tools"][0]
        expected = p04["expected_tool"]
        one = {"function": {"name": "read_file", "arguments": json.dumps(expected["arguments"])}}
        corrupt = {"function": {"name": "read_file", "arguments": json.dumps({"path": "other.py", "start_line": 1, "end_line": 2})}}

        res_dup = validate_tool_call([one, one], tool_def, expected)
        self.assertFalse(res_dup.valid)
        self.assertFalse(res_dup.silent_arg_corruption)
        self.assertIn("expected exactly 1 tool call", res_dup.reason)

        res_corrupt = validate_tool_call([one, corrupt], tool_def, expected)
        self.assertFalse(res_corrupt.valid)
        self.assertTrue(res_corrupt.silent_arg_corruption)

    def test_truncated_sse_stream_and_redirecting_health_check_fail(self) -> None:
        class EdgeHandler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def do_GET(self) -> None:
                self.send_response(302)
                self.send_header("Location", "https://example.com/health")
                self.end_headers()

            def do_POST(self) -> None:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                self.wfile.write(b'data: {"choices":[{"index":0,"delta":{"content":"partial"}}]}\n\n')
                self.wfile.flush()

        srv = ThreadingHTTPServer(("127.0.0.1", 0), EdgeHandler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (srv.shutdown(), srv.server_close()))
        url = f"http://127.0.0.1:{srv.server_address[1]}/v1"

        health = check_endpoint_health(url, "basalt")
        self.assertFalse(health["ok"])
        self.assertEqual(health["status_code"], 302)

        metrics = stream_chat_completion(url, "qwen4", [{"role": "user", "content": "hi"}])
        self.assertFalse(metrics.ok)
        self.assertIn("truncated SSE stream", metrics.error or "")


class ThermalSoakTest(unittest.TestCase):
    def test_15_minute_thermal_soak_with_mocked_clock_and_gpu(self) -> None:
        now = [0.0]

        def fake_clock() -> float:
            return now[0]

        def fake_sleep(sec: float) -> None:
            now[0] += max(sec, 30.0)

        samples = iter(
            [
                {"ok": True, "temp_c": 62.0, "vram_used_mib": 11130.0, "vram_total_mib": 12227.0, "power_w": 110.0, "sm_clock_mhz": 2400.0, "throttled": False, "throttle_raw": "0x0"},
                {"ok": True, "temp_c": 71.0, "vram_used_mib": 11420.0, "vram_total_mib": 12227.0, "power_w": 135.0, "sm_clock_mhz": 2350.0, "throttled": False, "throttle_raw": "0x0"},
                {"ok": True, "temp_c": 78.0, "vram_used_mib": 11500.0, "vram_total_mib": 12227.0, "power_w": 140.0, "sm_clock_mhz": 2100.0, "throttled": True, "throttle_raw": "0x20"},
            ]
        )
        last_sample = {"ok": True, "temp_c": 76.0, "vram_used_mib": 11480.0, "vram_total_mib": 12227.0, "power_w": 132.0, "sm_clock_mhz": 2250.0, "throttled": False, "throttle_raw": "0x0"}

        def fake_gpu() -> dict[str, Any]:
            return next(samples, last_sample)

        def fake_work(iteration: int) -> dict[str, Any]:
            now[0] += 45.0
            return {"ok": True, "decode_tok_s": 180.0 - iteration * 0.5}

        with tempfile.TemporaryDirectory() as tmp:
            csv_path = pathlib.Path(tmp) / "thermal-basalt-drafter-on.csv"
            summary = run_thermal_soak(
                fake_work,
                csv_path,
                duration_sec=900.0,
                sample_interval_sec=30.0,
                gpu_sampler=fake_gpu,
                clock=fake_clock,
                sleep_fn=fake_sleep,
            )
            self.assertEqual(summary["status"], "completed")
            self.assertGreaterEqual(summary["actual_duration_sec"], 900.0)
            self.assertEqual(summary["temp_min_c"], 62.0)
            self.assertEqual(summary["temp_max_c"], 78.0)
            self.assertEqual(summary["vram_peak_mib"], 11500.0)
            self.assertEqual(summary["throttle_events"], 1)
            self.assertTrue(csv_path.is_file())
            self.assertGreater(len(csv_path.read_text(encoding="utf-8").splitlines()), 5)


class EndToEndMockGateTest(unittest.TestCase):
    def _mock_gpu(self, vram: float) -> Any:
        return lambda: {
            "ok": True,
            "temp_c": 68.0,
            "vram_used_mib": vram,
            "vram_total_mib": 12227.0,
            "power_w": 120.0,
            "sm_clock_mhz": 2400.0,
            "throttled": False,
            "throttle_raw": "0x0",
        }

    def test_full_adopt_flow_against_mocked_basalt_and_ollama_endpoints(self) -> None:
        basalt_on = MockInferenceServer(backend="basalt", prefill_tok_s=2400.0, decode_tok_s=185.0).start()
        basalt_off = MockInferenceServer(backend="basalt", prefill_tok_s=2400.0, decode_tok_s=120.0).start()
        ollama_9b = MockInferenceServer(backend="ollama", prefill_tok_s=900.0, decode_tok_s=65.0).start()
        ollama_27b = MockInferenceServer(backend="ollama", prefill_tok_s=450.0, decode_tok_s=30.0).start()
        self.addCleanup(basalt_on.stop)
        self.addCleanup(basalt_off.stop)
        self.addCleanup(ollama_9b.stop)
        self.addCleanup(ollama_27b.stop)

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = pathlib.Path(tmp)
            # Run all 4 profiles against real loopback HTTP servers.
            # Use chars_per_token=1 in CI so 8K..128K payloads stay fast while still testing all 4 lengths.
            for profile_id, srv, vram in (
                ("basalt-drafter-on", basalt_on, 11132.0),
                ("basalt-drafter-off", basalt_off, 10850.0),
                ("ollama-9b", ollama_9b, 6600.0),
                ("ollama-27b", ollama_27b, 10900.0),
            ):
                res = run_profile_benchmark(
                    profile_id,
                    out_dir=out_dir,
                    base_url=srv.base_url,
                    tool_trials=100,
                    context_chars_per_token=1,
                    thermal_minutes=0.001,
                    thermal_interval_sec=0.0,
                    machine_label="CI Mock (not Legion)",
                    gpu_sampler=self._mock_gpu(vram),
                )
                self.assertTrue(res["health"]["ok"])
                self.assertEqual(res["corpus_summary"]["total_runs"], 30)
                self.assertEqual(res["corpus_summary"]["failed_runs"], 0)
                self.assertEqual(res["corpus_summary"]["corpus_tool_total"], 12)
                self.assertEqual(res["corpus_summary"]["corpus_tool_valid"], 12)
                self.assertEqual(res["tool_suite"]["valid"], 100)
                self.assertEqual(res["tool_suite"]["silent_arg_corruption"], 0)
                self.assertEqual(res["patch_suite"]["passed"], 3)
                self.assertEqual(len(res["context_sweep"]["results"]), 4)
                self.assertTrue(all(r["needle_found"] for r in res["context_sweep"]["results"]))

            # Set deterministic effective speeds on the saved JSONs to test speed-ratio gate cleanly
            # (local mock HTTP round-trip is sub-millisecond so wall-clock effective_tok_s is noisy).
            speeds = {
                "basalt-drafter-on": 175.0,
                "basalt-drafter-off": 115.0,
                "ollama-9b": 66.0,
                "ollama-27b": 30.0,
            }
            for pid, spd in speeds.items():
                p = out_dir / f"{pid}.json"
                data = json.loads(p.read_text(encoding="utf-8"))
                data["corpus_summary"]["effective_tok_s_median"] = spd
                p.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

            verdict, report_md = generate_report_from_dir(
                out_dir,
                machine_label="CI Mock (not Legion)",
                mode_label="mock",
            )
            self.assertEqual(verdict["verdict"], "ADOPT")
            self.assertIn("`basalt-drafter-on`", report_md)
            self.assertIn("`basalt-drafter-off`", report_md)
            self.assertIn("`ollama-9b`", report_md)
            self.assertIn("`ollama-27b`", report_md)
            self.assertIn("**ADOPT**", report_md)
            self.assertTrue((out_dir / "report.md").is_file())
            self.assertTrue((out_dir / "verdict.json").is_file())

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = cli_main(["report", "--evidence-dir", str(out_dir), "--mode-label", "mock"])
            self.assertEqual(rc, 0)
            self.assertIn("**ADOPT**", buf.getvalue())

    def test_gate_rejects_silent_arg_corruption_from_mock_server(self) -> None:
        corrupt_basalt = MockInferenceServer(
            backend="basalt", prefill_tok_s=2400.0, decode_tok_s=185.0, corrupt_tool_calls=1
        ).start()
        self.addCleanup(corrupt_basalt.stop)

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = pathlib.Path(tmp)
            res = run_profile_benchmark(
                "basalt-drafter-on",
                out_dir=out_dir,
                base_url=corrupt_basalt.base_url,
                tool_trials=100,
                skip_context=True,
                skip_thermal=True,
            )
            # 1 silent corruption happened during the corpus tool prompts (first call).
            total_corrupt = res["corpus_summary"]["silent_arg_corruption"] + res["tool_suite"]["silent_arg_corruption"]
            self.assertGreaterEqual(total_corrupt, 1)

            targets = {
                "basalt-drafter-on": {
                    **res,
                    "corpus_summary": {**res["corpus_summary"], "effective_tok_s_median": 180.0},
                },
                "ollama-9b": {
                    "backend": "ollama",
                    "model": "qwen3.5:9b",
                    "drafter": "n/a",
                    "corpus_summary": {"effective_tok_s_median": 65.0, "silent_arg_corruption": 0},
                    "tool_suite": {"total": 100, "valid": 98, "silent_arg_corruption": 0},
                    "patch_suite": {"total": 3, "passed": 3, "per_prompt": {"p08_patch_loopback_check": True, "p09_patch_retry_dedupe": True, "p10_patch_vram_admit": True}},
                },
            }
            verdict = evaluate_gate(targets)
            self.assertEqual(verdict["verdict"], "REJECT")
            by_name = {c["criterion"]: c for c in verdict["checks"]}
            self.assertEqual(by_name["zero_silent_arg_corruption"]["status"], "FAIL")

    def test_gate_rejects_speed_tool_rate_and_patch_regression(self) -> None:
        base_target = {
            "backend": "ollama",
            "model": "qwen3.5:9b",
            "drafter": "n/a",
            "corpus_summary": {"effective_tok_s_median": 70.0, "silent_arg_corruption": 0},
            "tool_suite": {"total": 100, "valid": 98, "silent_arg_corruption": 0},
            "patch_suite": {
                "total": 3,
                "passed": 3,
                "per_prompt": {
                    "p08_patch_loopback_check": True,
                    "p09_patch_retry_dedupe": True,
                    "p10_patch_vram_admit": True,
                },
            },
        }
        cand_slow = {
            "backend": "basalt",
            "model": "qwen4",
            "drafter": "on",
            "corpus_summary": {"effective_tok_s_median": 120.0, "silent_arg_corruption": 0},
            "tool_suite": {"total": 100, "valid": 94, "silent_arg_corruption": 0},
            "patch_suite": {
                "total": 3,
                "passed": 2,
                "per_prompt": {
                    "p08_patch_loopback_check": True,
                    "p09_patch_retry_dedupe": True,
                    "p10_patch_vram_admit": False,
                },
            },
        }
        verdict = evaluate_gate({"basalt-drafter-on": cand_slow, "ollama-9b": base_target})
        self.assertEqual(verdict["verdict"], "REJECT")
        by_name = {c["criterion"]: c for c in verdict["checks"]}
        self.assertEqual(by_name["effective_speed_ratio"]["status"], "FAIL")
        self.assertEqual(by_name["tool_call_success_rate"]["status"], "FAIL")
        self.assertEqual(by_name["zero_silent_arg_corruption"]["status"], "PASS")
        self.assertEqual(by_name["no_patch_regression"]["status"], "FAIL")
        self.assertEqual(
            by_name["no_patch_regression"]["measured"]["ollama-9b"]["regressed_tasks"],
            ["p10_patch_vram_admit"],
        )

    def test_gate_marks_incomplete_when_baseline_missing(self) -> None:
        only_basalt = {
            "basalt-drafter-on": {
                "backend": "basalt",
                "model": "qwen4",
                "drafter": "on",
                "corpus_summary": {"effective_tok_s_median": 175.0, "silent_arg_corruption": 0},
                "tool_suite": {"total": 100, "valid": 100, "silent_arg_corruption": 0},
                "patch_suite": {"total": 3, "passed": 3, "per_prompt": {}},
            }
        }
        verdict = evaluate_gate(only_basalt)
        self.assertEqual(verdict["verdict"], "INCOMPLETE")
        report = render_markdown_report(only_basalt, verdict, machine_label="CI Mock", mode_label="mock")
        self.assertIn("**INCOMPLETE**", report)
        self.assertIn("Missing Ollama baseline run", report)

    def test_gate_strictness_short_trials_partial_corpus_missing_target_mismatch_and_rounding(self) -> None:
        def make_target(backend: str, speed: float, **overrides: Any) -> dict[str, Any]:
            base = {
                "backend": backend,
                "model": "qwen4" if backend == "basalt" else "qwen3.5:9b",
                "drafter": "on" if backend == "basalt" else "n/a",
                "corpus_id": "pi-swarm-basalt-v1",
                "corpus_summary": {
                    "prompt_count": 10,
                    "runs_per_prompt": 3,
                    "total_runs": 30,
                    "failed_runs": 0,
                    "effective_tok_s_median": speed,
                    "silent_arg_corruption": 0,
                },
                "tool_suite": {"total": 100, "valid": 100, "silent_arg_corruption": 0},
                "patch_suite": {"total": 3, "passed": 3, "per_prompt": {"p08": True, "p09": True, "p10": True}},
            }
            base.update(overrides)
            return base

        # 1.9996x rounds to 2.000x for display but MUST fail the >= 2.0x gate.
        v_round = evaluate_gate(
            {"basalt-drafter-on": make_target("basalt", 199.96), "ollama-9b": make_target("ollama", 100.0)}
        )
        self.assertEqual(v_round["verdict"], "REJECT")

        # Fewer than 100 tool trials cannot produce ADOPT.
        v_short_tools = evaluate_gate(
            {
                "basalt-drafter-on": make_target("basalt", 210.0, tool_suite={"total": 10, "valid": 10, "silent_arg_corruption": 0}),
                "ollama-9b": make_target("ollama", 100.0),
            }
        )
        self.assertEqual(v_short_tools["verdict"], "INCOMPLETE")

        # Partial corpus (runs_per_prompt=1 or failed_runs>0) cannot produce ADOPT.
        v_partial = evaluate_gate(
            {
                "basalt-drafter-on": make_target(
                    "basalt",
                    210.0,
                    corpus_summary={
                        "prompt_count": 10,
                        "runs_per_prompt": 1,
                        "total_runs": 10,
                        "failed_runs": 0,
                        "effective_tok_s_median": 210.0,
                        "silent_arg_corruption": 0,
                    },
                ),
                "ollama-9b": make_target("ollama", 100.0),
            }
        )
        self.assertEqual(v_partial["verdict"], "INCOMPLETE")

        # Explicitly requested missing candidate or baseline is never silently substituted/dropped.
        targets_ok = {"basalt-drafter-on": make_target("basalt", 210.0), "ollama-9b": make_target("ollama", 100.0)}
        self.assertEqual(evaluate_gate(targets_ok, candidate_id="basalt-drafter-off")["verdict"], "INCOMPLETE")
        self.assertEqual(evaluate_gate(targets_ok, baseline_ids=["ollama-9b", "ollama-27b"])["verdict"], "INCOMPLETE")

        # Mismatched corpus_id across profiles cannot produce ADOPT.
        v_mismatch = evaluate_gate(
            {
                "basalt-drafter-on": make_target("basalt", 210.0, corpus_id="corpus-A"),
                "ollama-9b": make_target("ollama", 100.0, corpus_id="corpus-B"),
            }
        )
        self.assertEqual(v_mismatch["verdict"], "INCOMPLETE")


if __name__ == "__main__":
    unittest.main()
