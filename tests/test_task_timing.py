import contextlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
import threading
import unittest
from unittest.mock import patch

from scripts import task_timing as timing


def jsonl(rows):
    return "\n".join(json.dumps(row) for row in rows)


class AttemptTests(unittest.TestCase):
    def test_schema_and_redaction(self):
        payload = {key: "private payload" for key in (
            "prompt", "messages", "content", "tool_output", "tool_args", "arguments",
            "headers", "authorization", "api_key",
        )}
        row = timing.build_attempt_event("task", 1, **payload, basalt_metrics=payload)
        self.assertEqual(row["schema_version"], "pi-swarm.task-attempt.v1")
        self.assertEqual(row["event_id"], "task:1")
        self.assertEqual(row["usage_source"], "unknown")
        for key in (*timing.PHASES, *timing.TOKEN_FIELDS, "actual_cost_usd", "tool_calls"):
            self.assertIsNone(row[key])
        self.assertFalse(payload.keys() & row.keys())
        self.assertNotIn("private payload", json.dumps(row))
        with self.assertRaisesRegex(ValueError, "positive attempt"):
            timing.build_attempt_event("task", 0)
        with self.assertRaisesRegex(ValueError, "unsupported"):
            timing.build_attempt_event("task", 1, schema_version="future")

    def test_deduplicates_updates_without_erasing_known_fields(self):
        first = timing.build_attempt_event("task", 2, queue_wait_ms=0, retries=1,
                                           event_id="first", usage_source="measured", input_tokens=40)
        update = dict(task_id="task", attempt=2, event_id="second", outcome="success",
                      usage_source="estimated", input_tokens=55, total_ms=9)
        rows, dropped = timing.deduplicate_events([first, update])
        self.assertEqual(dropped, 1)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["event_id"], "second")
        self.assertEqual(rows[0]["queue_wait_ms"], 0)
        self.assertEqual(rows[0]["retries"], 1)
        self.assertEqual(rows[0]["total_ms"], 9)
        self.assertEqual(rows[0]["input_tokens"], 40)
        self.assertEqual(rows[0]["usage_source"], "measured")

    def test_report_counts_cost_and_intervals_over_all_attempts(self):
        events = [
            timing.build_attempt_event("task", 1, queue_wait_ms=2, total_ms=10, outcome="failed",
                                       input_tokens=100, output_tokens=20, usage_source="measured",
                                       actual_cost_usd=0.03),
            timing.build_attempt_event("task", 2, queue_wait_ms=8, total_ms=20, outcome="success",
                                       cache_read_tokens=75, cache_write_tokens=20, retries=1,
                                       input_tokens=25, output_tokens=10, usage_source="estimated",
                                       actual_cost_usd=0.01),
            timing.build_attempt_event("other", 1, outcome="cancelled", input_tokens=200),
        ]
        report = timing.summarize_attempts(events)
        self.assertEqual(report["total_attempts"], 3)
        self.assertEqual(report["successful_tasks"], 1)
        self.assertEqual(report["failed_attempts"], 1)
        self.assertEqual(report["retried_attempts"], 1)
        self.assertEqual(report["measured_usage_attempts"], 1)
        self.assertEqual(report["estimated_usage_attempts"], 1)
        self.assertEqual(report["unknown_usage_attempts"], 1)
        self.assertEqual(report["attempts_with_known_cost"], 2)
        self.assertEqual(report["actual_cost_usd"], 0.04)
        self.assertEqual(report["cost_per_successful_task_usd"], 0.04)
        self.assertEqual(report["uncached_kimi_counterfactual_usd"], 0.00074)
        self.assertEqual(report["phase_times"]["total_ms"], {"p50": 10, "p95": 20})
        self.assertEqual(report["phase_times"]["tool_time_ms"], {"p50": None, "p95": None})
        self.assertEqual(events[1]["cache_read_tokens"], 75)
        self.assertEqual(events[1]["cache_write_tokens"], 20)

    def test_partial_preferred_usage_does_not_erase_known_counts(self):
        estimated = timing.build_attempt_event("task", 1, usage_source="estimated",
                                               input_tokens=40, output_tokens=10, cache_read_tokens=5)
        for update, source, outgoing in (
            ({"usage_source": "measured"}, "estimated", 10),
            ({"usage_source": "measured", "output_tokens": 0}, "measured", 0),
        ):
            preferred = timing.build_attempt_event("task", 1, **update)
            for events in ([estimated, preferred], [preferred, estimated]):
                with self.subTest(update=update, events=events):
                    (row,), dropped = timing.deduplicate_events(events)
                    self.assertEqual(dropped, 1)
                    self.assertEqual(row["input_tokens"], 40)
                    self.assertEqual(row["output_tokens"], outgoing)
                    self.assertEqual(row["cache_read_tokens"], 5)
                    self.assertIsNone(row["cache_write_tokens"])
                    self.assertEqual(row["usage_source"], source)

    def test_uncached_kimi_includes_cache_reads_and_writes(self):
        row = timing.build_attempt_event("cached", 1, input_tokens=10, output_tokens=3,
                                         cache_read_tokens=90, cache_write_tokens=15)
        self.assertEqual(timing.summarize_attempts([row])["uncached_kimi_counterfactual_usd"], 0.00026)

    def test_token_source_priority_is_tracked_per_field_across_updates(self):
        rows = [
            timing.build_attempt_event("task", 1, usage_source="estimated", input_tokens=10, output_tokens=20),
            timing.build_attempt_event("task", 1, usage_source="measured", input_tokens=12),
            timing.build_attempt_event("task", 1, usage_source="estimated", input_tokens=15, output_tokens=25),
        ]
        (row,), dropped = timing.deduplicate_events(rows)
        self.assertEqual(dropped, 2)
        self.assertEqual(row["usage_source"], "measured")
        self.assertEqual(row["input_tokens"], 12)
        self.assertEqual(row["output_tokens"], 25)

    def test_report_no_samples_or_success(self):
        report = timing.summarize_attempts([])
        self.assertEqual(report["total_attempts"], 0)
        for key in ("actual_cost_usd", "cost_per_successful_task_usd", "uncached_kimi_counterfactual_usd"):
            self.assertIsNone(report[key])
        result = timing.summarize_attempts([timing.build_attempt_event("failed", 1, actual_cost_usd=0)])
        self.assertEqual(result["actual_cost_usd"], 0)
        self.assertIsNone(result["cost_per_successful_task_usd"])

    def test_capture_cli_streams_redacted_observations(self):
        output = io.StringIO()
        rows = [
            {"type": "session", "timestamp_ms": 0, "content": "private payload"},
            {"type": "turn_start", "timestamp_ms": 2},
            {"type": "message_start", "timestamp_ms": 3},
            {"type": "message_update", "timestamp_ms": 5},
        ]
        with patch("sys.stdin", io.StringIO(jsonl(rows))):
            with contextlib.redirect_stdout(output):
                self.assertEqual(timing.main(["attempt", "--task-id", "test", "--attempt", "2",
                                              "--queue-wait-ms", "5"]), 0)
        event = json.loads(output.getvalue())
        self.assertEqual(event["queue_wait_ms"], 5)
        self.assertEqual(event["launch_ms"], 2)
        self.assertEqual(event["model_wait_ms"], 2)
        self.assertEqual(event["attempt"], 2)
        self.assertEqual(event["outcome"], "unknown")
        self.assertIsNone(event["readiness_ms"])
        self.assertNotIn("private payload", output.getvalue())


class PreflightTests(unittest.TestCase):
    def test_normal_path(self):
        result = timing.check_nvidia_smi_preflight("/bin", lambda cmd, path: "/bin/" + cmd)
        self.assertTrue(result["ok"])
        self.assertFalse(result["wsl_lib_needed"])
        self.assertEqual(result["resolved_path"], "/bin/nvidia-smi")
        self.assertEqual(result["suggested_path"], "/bin")

    def test_wsl_path_and_missing(self):
        def which(cmd, path):
            return f"{path}/{cmd}" if path == "/usr/lib/wsl/lib" else None

        old = os.environ.get("PATH")
        result = timing.check_nvidia_smi_preflight("/opt/bin:/bin", which)
        self.assertTrue(result["ok"])
        self.assertTrue(result["wsl_lib_needed"])
        self.assertEqual(result["suggested_path"], "/usr/lib/wsl/lib:/opt/bin:/bin")
        self.assertEqual(os.environ.get("PATH"), old)
        missing = timing.check_nvidia_smi_preflight("/bin", lambda *_args, **_kw: None)
        self.assertFalse(missing["ok"])
        self.assertIsNone(missing["resolved_path"])
        self.assertIn("verify the Windows NVIDIA driver", missing["diagnostic"])


class MetricsTests(unittest.TestCase):
    def test_exposition_labels_histogram_counters_and_aliases(self):
        text = r'''
# HELP basalt_queue_wait_seconds Queue time.
# TYPE basalt_queue_wait_seconds histogram
basalt_queue_wait_seconds_bucket{le="+Inf"} 4
basalt_queue_wait_seconds_sum{model="fixture\"}a"} 0.12
basalt_queue_wait_seconds_count{model="fixture\"}a"} 4
basalt_cached_prompt_tokens_total{model="a"} 10
basalt_cached_prompt_tokens_total{model="b"} 5
basalt_prompt_tokens 100
basalt_draft_accepted_tokens 6
basalt_draft_proposed_tokens 8
'''
        self.assertEqual(timing.parse_basalt_prometheus_metrics(text), {
            "queue_wait_ms": 30, "cached_prompt_tokens": 15, "prompt_tokens": 100,
            "draft_accepted_tokens": 6, "draft_proposed_tokens": 8, "draft_acceptance_rate": 0.75,
        })

    def test_partial_nonfinite_and_zero_values(self):
        result = timing.parse_basalt_prometheus_metrics(
            "basalt_queue_wait_seconds 0.25\nbasalt_prompt_cache_hit_tokens 0\n"
            "basalt_prompt_tokens NaN\nbasalt_draft_accepted_tokens +Inf\n"
            "basalt_draft_proposed_tokens 0\n"
        )
        self.assertEqual(result["queue_wait_ms"], 250)
        self.assertEqual(result["cached_prompt_tokens"], 0)
        self.assertEqual(result["draft_proposed_tokens"], 0)
        for key in ("prompt_tokens", "draft_accepted_tokens", "draft_acceptance_rate"):
            self.assertIsNone(result[key])
        self.assertTrue(all(value is None for value in timing.parse_basalt_prometheus_metrics("").values()))

    def test_exported_prefix_cache_and_speculative_aliases(self):
        for cache, accepted, proposed in (
            ("prefix_cache_hit_tokens", "draft_tokens_accepted", "draft_tokens_proposed"),
            ("prefix_cache_hits_tokens", "spec_accepted_tokens", "spec_proposed_tokens"),
            ("cache_hit_tokens", "speculative_accepted_tokens", "speculative_proposed_tokens"),
        ):
            with self.subTest(cache=cache):
                result = timing.parse_basalt_prometheus_metrics(
                    f"basalt_{cache}_total 16\nbasalt_{accepted}_total 6\nbasalt_{proposed}_total 8\n"
                    "basalt_draft_acceptance_rate 0.25\n"
                )
                self.assertEqual(result["cached_prompt_tokens"], 16)
                self.assertEqual(result["draft_accepted_tokens"], 6)
                self.assertEqual(result["draft_proposed_tokens"], 8)
                self.assertEqual(result["draft_acceptance_rate"], 0.75)
                self.assertIsNone(result["prompt_tokens"])
        for gauge in ("draft_acceptance_rate", "spec_acceptance_rate"):
            result = timing.parse_basalt_prometheus_metrics(f"basalt_{gauge} 0.5\n")
            self.assertEqual(result["draft_acceptance_rate"], 0.5)
            self.assertIsNone(result["draft_accepted_tokens"])
            self.assertIsNone(result["draft_proposed_tokens"])

    def test_fetch_loopback_and_refuse_redirect(self):
        class Handler(BaseHTTPRequestHandler):
            status = 200
            accept = None
            content_type = "text/plain; version=0.0.4"
            body = b"basalt_prompt_tokens 100\n"

            def log_message(self, *_):
                pass

            def do_GET(self):
                type(self).accept = self.headers.get("Accept")
                self.send_response(self.status if self.path == "/metrics" else 404)
                self.send_header("Content-Type", self.content_type)
                if self.status == 302:
                    self.send_header("Location", "http://example.invalid/")
                self.end_headers()
                self.wfile.write(self.body)

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            worker = threading.Thread(target=server.serve_forever)
            worker.start()
            try:
                base = f"http://127.0.0.1:{server.server_port}/v1"
                self.assertEqual(timing.fetch_basalt_metrics(base)["prompt_tokens"], 100)
                self.assertEqual(Handler.accept, "text/plain; version=0.0.4, text/plain; q=0.9")
                Handler.content_type = "application/json; charset=utf-8"
                Handler.body = b'{"basalt_queue_wait_seconds": 0.025, "cached_prompt_tokens": 12}'
                result = timing.fetch_basalt_metrics(base)
                self.assertEqual(result["queue_wait_ms"], 25)
                self.assertEqual(result["cached_prompt_tokens"], 12)
                self.assertIsNone(result["prompt_tokens"])
                Handler.content_type = "text/plain"
                self.assertEqual(timing.fetch_basalt_metrics(base), result)
                Handler.content_type = "application/json"
                Handler.body = b'{"draft_accepted_tokens": 6, "draft_proposed_tokens": 8}'
                self.assertEqual(timing.fetch_basalt_metrics(base)["draft_acceptance_rate"], 0.75)
                Handler.body = b'{"draft_accepted_tokens": 6, "draft_proposed_tokens": 0}'
                self.assertIsNone(timing.fetch_basalt_metrics(base)["draft_acceptance_rate"])
                Handler.body = b'{"draft_accepted_tokens": 6, "draft_proposed_tokens": 8, "draft_acceptance_rate": 0.5}'
                self.assertEqual(timing.fetch_basalt_metrics(base)["draft_acceptance_rate"], 0.5)
                Handler.body = b"[]"
                with self.assertRaisesRegex(ValueError, "expected a Basalt metrics JSON object"):
                    timing.fetch_basalt_metrics(base)
                Handler.status = 302
                with self.assertRaisesRegex(ValueError, "HTTP 302"):
                    timing.fetch_basalt_metrics(base)
            finally:
                server.shutdown()
                worker.join()
        with self.assertRaisesRegex(ValueError, "non-loopback"):
            timing.fetch_basalt_metrics("http://example.invalid")


class PiEventsTests(unittest.TestCase):
    def test_whole_attempt_and_duplicate_turn_usage(self):
        message = {"role": "assistant", "provider": "basalt", "model": "qwen4", "content": "private",
                   "usage": {"input": 30, "output": 15, "cacheRead": 9, "cacheWrite": 0,
                             "actual_cost_usd": 0}}
        rows = [
            {"type": kind, "timestamp_ms": time, **data}
            for kind, time, data in (
                ("session", 1, {}), ("agent_start", 2, {}), ("turn_start", 4, {}),
                ("message_start", 5, {}),
                ("message_update", 6, {"assistantMessageEvent": {"type": "start"}}),
                ("message_update", 10, {"assistantMessageEvent": {"type": "text_delta", "delta": "private"}}),
                ("message_end", 14, {"message": message}),
                ("tool_execution_start", 15, {"toolCallId": "t", "args": "private"}),
                ("tool_execution_end", 22, {"toolCallId": "t", "result": "private"}),
                ("turn_end", 23, {"message": message}),
                ("turn_start", 24, {}), ("message_end", 28, {"message": message}),
                ("turn_end", 29, {"message": message}), ("agent_end", 31, {}),
            )
        ]
        result = timing.parse_pi_json_events(jsonl(rows))
        self.assertEqual(result, {
            "launch_ms": 3, "model_wait_ms": 5, "first_output_ms": 6, "tool_time_ms": 7,
            "tool_calls": 1, "settle_ms": 3, "total_ms": 30, "provider": "basalt", "model": "qwen4",
            "usage_source": "measured", "input_tokens": 60, "output_tokens": 30, "cache_read_tokens": 18,
            "cache_write_tokens": 0, "actual_cost_usd": 0,
        })

    def test_missing_timestamps_usage_and_incomplete_tools(self):
        result = timing.parse_pi_json_events(jsonl([
            {"type": "turn_start", "timestamp": 10},
            {"type": "message_update"}, {"type": "message_update", "timestamp": 20},
            {"type": "tool_execution_start", "toolCallId": "unfinished"},
            {"type": "turn_end"},
        ]).splitlines(keepends=True))
        self.assertEqual(result["usage_source"], "unknown")
        self.assertEqual(result["tool_calls"], 1)
        for field in ("launch_ms", "model_wait_ms", "first_output_ms", "tool_time_ms", "settle_ms",
                      "total_ms", "actual_cost_usd", *timing.TOKEN_FIELDS):
            self.assertIsNone(result[field])
        self.assertIsNone(timing.parse_pi_json_events("")["tool_calls"])
        with self.assertRaisesRegex(ValueError, "^invalid JSON at line 1$"):
            timing.parse_pi_json_events("{private input")

    def test_pi_rate_derived_cost_is_not_billable_cost(self):
        for estimated in (True, False):
            result = timing.parse_pi_json_events(jsonl([
                {"type": "turn_start", "timestamp": 10},
                {"type": "turn_end", "timestamp": 20,
                 "usage": {"input": 12, "estimated": estimated, "cost": {"total": 1}}},
            ]))
            self.assertEqual(result["usage_source"], "estimated" if estimated else "measured")
            self.assertEqual(result["input_tokens"], 12)
            self.assertIsNone(result["actual_cost_usd"])
