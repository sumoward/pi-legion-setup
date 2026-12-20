import contextlib
from http.server import ThreadingHTTPServer
import io
import json
import threading
import unittest
from unittest.mock import patch

from benchmarks.basalt import operational_replay as replay


@contextlib.contextmanager
def mock_endpoint(handler):
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        worker = threading.Thread(target=server.serve_forever)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1"
        finally:
            server.shutdown()
            worker.join()


class ReplayTests(unittest.TestCase):
    def test_workflow_and_contention_use_http_and_synthetic_clock(self):
        barrier = threading.Barrier(3, timeout=4)
        stages = []

        class ConcurrentMock(replay.ReplayMockHandler):
            def do_POST(self):
                request = self.rfile.read(int(self.headers["Content-Length"]))
                stage = json.loads(request)["stage"]
                stages.append(stage)
                if stage == "mixed_contention":
                    barrier.wait()
                original, self.rfile = self.rfile, io.BytesIO(request)
                try:
                    super().do_POST()
                finally:
                    self.rfile = original

        clock = replay.MockClock()
        with mock_endpoint(ConcurrentMock) as base:
            manifest = replay.run_replay(base, clock=clock, source_sha="a" * 40, deployed_sha="b" * 40)
        self.assertEqual(stages, ["builder", "builder", "tool_result", "review_test"] +
                         ["mixed_contention"] * 3)
        self.assertEqual(clock.now_ms(), 70)
        self.assertEqual(manifest["status"], "pass")
        self.assertEqual(manifest["schema_version"], "pi-swarm.operational-replay.v1")
        self.assertEqual(manifest["source_sha"], "a" * 40)
        self.assertEqual(manifest["deployed_sha"], "b" * 40)
        self.assertEqual(manifest["verified_outputs"], manifest["expected_outputs"])
        self.assertIs(manifest["synthetic_clock"], True)
        self.assertIs(manifest["counts_as_performance_result"], False)
        self.assertIs(manifest["counts_as_gate_pass"], False)
        events = manifest["events"]
        self.assertEqual([row["outcome"] for row in events], ["failed"] + ["success"] * 6)
        self.assertEqual([row["readiness_ms"] for row in events[:2]], [30, 0])
        self.assertEqual(events[1]["retries"], 1)
        self.assertEqual(events[1]["tool_calls"], 3)
        self.assertEqual([row["cache_read_tokens"] for row in events[2:4]], [9, 0])
        self.assertEqual([row["role"] for row in events[-3:]], manifest["contention_priority"])
        self.assertEqual([row["queue_wait_ms"] for row in events[-3:]], [0, 5, 10])
        self.assertEqual(manifest["timing_summary"]["retried_attempts"], 1)
        self.assertIsNone(manifest["timing_summary"]["actual_cost_usd"])
        for private in ("fixture.txt", "fixture-original", "fixture-changed", '"arguments"',
                        '"tool_output"', '"headers"', '"content"', base):
            self.assertNotIn(private, json.dumps(manifest))

    def test_failed_endpoint_cannot_pass_or_fabricate_usage(self):
        class FailingMock(replay.ReplayMockHandler):
            def do_POST(self):
                self.send_error(500, "do not record this response")

        with mock_endpoint(FailingMock) as base:
            manifest = replay.run_replay(base)
        self.assertEqual(manifest["status"], "fail")
        self.assertEqual(manifest["verified_outputs"], [])
        self.assertTrue(all(row["outcome"] == "failed" for row in manifest["events"]))
        self.assertTrue(all(row["first_output_ms"] is None for row in manifest["events"]))
        self.assertNotIn("do not record", json.dumps(manifest))

    def test_empty_manifest_and_bad_endpoint(self):
        manifest = replay.build_replay_manifest([], source_sha="not a SHA", profile="private text")
        self.assertEqual(manifest["status"], "unverified")
        self.assertEqual(manifest["source_sha"], "unknown")
        self.assertEqual(manifest["profile"], "unknown")
        self.assertEqual(manifest["timing_summary"]["total_attempts"], 0)
        with self.assertRaisesRegex(ValueError, "all fixture outputs"):
            replay.build_replay_manifest([], status="pass")
        with patch.object(replay, "_post") as post:
            with self.assertRaisesRegex(ValueError, "non-loopback"):
                replay.run_replay("http://example.invalid/v1")
            with self.assertRaisesRegex(ValueError, "without credentials"):
                replay.run_replay("http://user@127.0.0.1/v1")
            post.assert_not_called()

    def test_manifest_redacts_extra_keys_and_private_identifiers(self):
        private_ip = ".".join(("100", "64", "1", "2"))
        secret_pattern = "ghp_" + "x" * 20
        manifest = replay.build_replay_manifest(
            [{"task_id": "fixture", "attempt": 1, "tool_output": "private-tool-text",
              "prompt": "private-prompt-text", "headers": {"authorization": secret_pattern},
              "model": secret_pattern, "provider": private_ip}],
            profile=private_ip,
        )
        encoded = json.dumps(manifest)
        for private in (secret_pattern, private_ip, "private-tool-text", "private-prompt-text", "authorization"):
            self.assertNotIn(private, encoded)
