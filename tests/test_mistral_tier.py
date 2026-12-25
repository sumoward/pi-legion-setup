import json
import os
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from benchmarks.basalt.client import stream_chat_completion
from scripts import mistral_tier as tier
from scripts.vram_observability import metrics
from wsl import pi_local


class MistralTierTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.out = Path(temp.name)
        self.cost = self.out / "cost-ledger.jsonl"
        self.requests = []
        self.content = "OK"
        self.stream = False
        self.status = 200
        self.usage = {"prompt_tokens": 1000, "completion_tokens": 100,
                      "prompt_tokens_details": {"cached_tokens": 500}}
        self.corpus = {"runs_per_prompt": 1, "prompts": [
            {"id": "smoke", "system": "Reply with OK.", "prompt": "A mocked eval task."}
        ]}
        env = patch.dict(os.environ, {"MISTRAL_API_KEY": "dummy-in-memory", "PI_FREE_MODE": "",
                                    "PI_BUDGET_CAP_USD": "0.50", "PI_DAILY_BUDGET_CAP_USD": "1.00"})
        env.start()
        self.addCleanup(env.stop)

    def serve(self):
        test = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                test.requests.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
                if test.stream:
                    chunk = {"choices": [{"delta": {"content": test.content}}], "usage": test.usage}
                    body = f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n".encode()
                else:
                    response = {"choices": [{"message": {"content": test.content}}]}
                    if test.usage is not None:
                        response["usage"] = test.usage
                    body = json.dumps(response).encode()
                self.send_response(test.status)
                self.send_header("Content-Type", "text/event-stream" if test.stream else "application/json")
                self.end_headers()
                self.wfile.write(body)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        worker = threading.Thread(target=server.serve_forever)
        worker.start()
        self.addCleanup(server.server_close)
        self.addCleanup(worker.join)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}/v1"

    def test_structured_replies_extract_only_text(self):
        endpoint = self.serve()
        self.content = [{"type": "thinking", "text": "ignore me"}, {"type": "text", "text": "print"},
                        {"type": "text", "text": "('OK')"}]
        for self.stream in (False, True):
            with self.subTest(stream=self.stream):
                reply = stream_chat_completion(endpoint, tier.MODELS[1], [])
                self.assertTrue(reply.ok)
                self.assertEqual(reply.content, "print('OK')")

    def test_provider_config_and_routing_defaults(self):
        for name in ("basalt.example", "windows", "wsl"):
            config = json.loads((tier.ROOT / f"config/models.{name}.json").read_text())
            provider = config["providers"]["mistral"]
            self.assertEqual(provider["apiKey"], "$MISTRAL_API_KEY")
            self.assertEqual(provider["api"], "openai-completions")
            self.assertTrue(provider["authHeader"])
            self.assertEqual(provider["baseUrl"], "https://api.mistral.ai/v1")
            self.assertEqual([m["id"] for m in provider["models"]], list(tier.MODELS[1:3]))
            self.assertEqual(list(config["providers"])[0], "ollama")
        routing = (tier.ROOT / "config/model-routing.yaml").read_text()
        self.assertIn("\ntier_policy:\n  default: tier0\n", routing)
        self.assertIn('model: "mistral/mistral-5-nano-2612"', routing)
        self.assertIn('model: "mistral/mistral-5-flash-2612"', routing)

    def test_cheapest_explicit_tier_and_escalation_evidence(self):
        path = self.out / "escalations.jsonl"
        job = dict(task_id="job", role="worker1", reason="local inadequate", log_path=path)
        self.assertEqual(tier.route_tier(**job), "tier0")
        self.assertEqual(tier.route_tier(("tier1",), **job), "tier0")
        self.assertIsNone(tier.route_tier(("tier1",), on_block="stop", **job))
        self.assertFalse(path.exists())
        self.assertEqual(tier.route_tier(("tier2", "tier1"), max_tier="tier2", **job), "tier1")
        row = json.loads(path.read_text())
        self.assertEqual({k: row[k] for k in ("from_tier", "to_tier", "role", "task_id", "reason", "cost_usd")},
                         {"from_tier": "tier0", "to_tier": "tier1", "role": "worker1",
                          "task_id": "job", "reason": "local inadequate", "cost_usd": 0})
        self.assertTrue(row["timestamp"])

    def test_mock_api_usage_cost_and_completed_task(self):
        endpoint = self.serve()
        with patch.dict(tier.ENDPOINTS, {"mistral": endpoint}), patch.object(tier, "load_corpus", return_value=self.corpus):
            tracker = tier.SpendTracker("smoke", self.cost, self.out)
            with self.assertRaisesRegex(ValueError, "requires --live"):
                tier.run_eval("tier1", "tier1", self.out, tracker, local_url=endpoint)
            self.assertEqual(self.requests, [])
            result = tier.run_eval("tier1", "tier1", self.out, tracker, local_url=endpoint, live=True)
        self.assertEqual(self.requests[0][0], "/v1/chat/completions")
        self.assertEqual(self.requests[0][1]["model"], "mistral-5-nano-2612")
        self.assertEqual(tier.compute_turn_cost("tier1", self.usage), Decimal("0.00008775"))
        self.assertEqual(result["cost_per_completed_task_usd"], 0.00008775)
        self.assertEqual(result["completed"], 1)
        row = json.loads(self.cost.read_text())
        self.assertEqual(row["cached_input_tokens"], 500)
        self.assertEqual(tier.SpendTracker.spend(tracker.daily_path(row["ts"])), Decimal("0.00008775"))
        report = metrics([row], {})
        self.assertEqual(report["cached_input_tokens"], 500)
        self.assertEqual(report["paid_cost_usd"], result["cost_per_completed_task_usd"])
        self.assertEqual(report["cost_per_completed_task_usd"], report["paid_cost_usd"])
        self.assertAlmostEqual(report["cost_saved_vs_kimi_usd"], 0.003 - 0.00008775)
        self.assertIsNone(tier.cost_per_completed_task([]))
        with self.assertRaisesRegex(ValueError, "invalid token usage"):
            tier.compute_turn_cost("tier1", {**self.usage, "cached_input_tokens": 1001})

    def test_cap_blocks_before_http_and_router_can_fall_back(self):
        endpoint = self.serve()
        now = tier.timestamp()
        for which, spent in (("job", Decimal("0.50")), ("daily", Decimal("1.00"))):
            with self.subTest(which=which):
                base = self.out / which
                tracker = tier.SpendTracker("current", base / "cost.jsonl", base)
                previous_task = "current" if which == "job" else "another-task"
                tier.SpendTracker(previous_task, tracker.cost_path, base).record(now, "tier1", {}, spent, False)
                with patch.dict(tier.ENDPOINTS, {"mistral": endpoint}), patch.object(tier, "load_corpus", return_value=self.corpus):
                    report = tier.run_eval("tier1", "tier1", base, tracker, local_url=endpoint, live=True)
                self.assertFalse(report["complete"])
                self.assertEqual(report["completed"], 0)
                selected = tier.route_tier(("tier1",), max_tier="tier1", task_id="current", role="worker",
                                           reason="cap", log_path=base / "route.jsonl",
                                           budget_ok=lambda _: tracker.permits(now, 0))
                self.assertEqual(selected, "tier0")
                self.assertEqual(tracker.spend(tracker.daily_path(now)), spent)
        self.assertEqual(self.requests, [])

    def test_kimi_cached_tokens_are_discounted_and_recorded(self):
        usage = {"prompt_tokens": 1000, "completion_tokens": 100, "cached_tokens": 500}
        cost = tier.compute_turn_cost("tier3", usage)
        self.assertEqual(cost, Decimal("0.0021"))
        tracker = tier.SpendTracker("kimi", self.cost, self.out)
        row = tracker.record(tier.timestamp(), "tier3", usage, cost, True)
        self.assertEqual(row["cached_input_tokens"], 500)
        self.assertEqual(row["costUsd"], 0.0021)

    def test_paid_reply_without_usage_charges_bound_and_stops(self):
        endpoint = self.serve()
        self.usage = {}
        tracker = tier.SpendTracker("bad-usage", self.cost, self.out)
        with patch.dict(tier.ENDPOINTS, {"mistral": endpoint}), patch.object(tier, "load_corpus", return_value=self.corpus):
            result = tier.run_eval("tier2", "tier2", self.out, tracker, local_url=endpoint, live=True)
        self.assertFalse(result["complete"])
        self.assertIsNone(result["cost_per_completed_task_usd"])
        self.assertTrue(json.loads(self.cost.read_text())["estimated"])
        self.assertEqual(len(self.requests), 1)

    def test_rejected_paid_request_does_not_consume_budget(self):
        endpoint = self.serve()
        self.status = 429
        self.usage = {}
        tracker = tier.SpendTracker("rejected", self.cost, self.out)
        with patch.dict(tier.ENDPOINTS, {"mistral": endpoint}), patch.object(tier, "load_corpus", return_value=self.corpus):
            result = tier.run_eval("tier1", "tier1", self.out, tracker, local_url=endpoint, live=True)
        row = json.loads(self.cost.read_text())
        self.assertFalse(result["complete"])
        self.assertEqual(result["completed"], 0)
        self.assertEqual(row["costUsd"], 0)
        self.assertFalse(row["estimated"])
        self.assertFalse(tracker.daily_path(row["ts"]).exists())

    def test_unauthorized_paid_request_without_usage_does_not_charge_either_ledger(self):
        endpoint = self.serve()
        self.status = 401
        self.usage = None
        tracker = tier.SpendTracker("unauthorized", self.cost, self.out)
        with patch.dict(tier.ENDPOINTS, {"mistral": endpoint}), patch.object(tier, "load_corpus", return_value=self.corpus):
            result = tier.run_eval("tier1", "tier1", self.out, tracker, local_url=endpoint, live=True)
        trial = json.loads((self.out / "tier1.jsonl").read_text())
        self.assertEqual(trial["status_code"], 401)
        self.assertFalse(result["complete"])
        self.assertEqual(trial["costUsd"], 0.0)
        self.assertFalse(trial["estimated"])
        self.assertEqual(tracker.spend(self.cost, tracker.task_id), 0)
        self.assertFalse(tracker.daily_path(trial["ts"]).exists())

    def test_paid_call_needs_budget_check_and_ledger_entry_and_sends_once(self):
        endpoint = self.serve()
        tracker = tier.SpendTracker("paid", self.cost, self.out)
        ledger = self.out / "paid-calls.jsonl"
        now = tier.timestamp()
        send = dict(tools=None, max_tokens=8, api_key="dummy-in-memory")
        with self.assertRaisesRegex(ValueError, "budget check refused"):
            tier.PaidCall(tracker, "tier1", now, "0.51")
        with self.assertRaisesRegex(ValueError, "not a paid tier"):
            tier.PaidCall(tracker, "tier0", now, "0.01")
        with self.assertRaises(TypeError):
            tier.PaidCall(None, "tier1", now, "0.01")
        with patch.object(tier, "append_row", side_effect=OSError("disk full")), self.assertRaises(OSError):
            tier.PaidCall(tracker, "tier1", now, "0.01")
        self.assertFalse(ledger.exists())
        call = tier.PaidCall(tracker, "tier1", now, "0.01")
        row = json.loads(ledger.read_text())
        self.assertEqual((row["taskId"], row["model"], row["upperCostUsd"]), ("paid", "mistral-5-nano-2612", 0.01))
        with patch.dict(tier.ENDPOINTS, {"mistral": endpoint}):
            call.send([{"role": "user", "content": "hi"}], **send)
            with self.assertRaisesRegex(ValueError, "only once"):
                call.send([{"role": "user", "content": "hi"}], **send)
        self.assertEqual(len(self.requests), 1)

    def test_paid_call_audit_never_lands_in_the_cost_ledger(self):
        tracker = tier.SpendTracker("paid", self.out / "paid-calls.jsonl", self.out)
        for _ in range(2):
            tier.PaidCall(tracker, "tier1", tier.timestamp(), "0.01")
        self.assertFalse(tracker.cost_path.exists())
        self.assertEqual(len((self.out / "paid-calls-audit.jsonl").read_text().splitlines()), 2)

    def test_evaluation_gates_and_table(self):
        kimi = {"tool_total": 100, "tool_valid": 100, "silent_corruptions": 0, "patches": {"patch": True},
                "complete": True, "cost_per_completed_task_usd": 0.5,
                "ttft_ms": 10, "total_ms": 20, "completed": 100, "trials": 100}
        nano = {**kimi, "cost_per_completed_task_usd": 0.1, "tool_valid": 95}
        flash = {**nano, "cost_per_completed_task_usd": 0.2, "patches": {"patch": False}}
        self.assertTrue(tier.evaluate_mistral_gate(nano, kimi)["passed"])
        self.assertEqual(tier.evaluate_mistral_gate(flash, kimi)["patch_regressions"], 1)
        for change in ({"tool_valid": 94}, {"silent_corruptions": 1}, {"cost_per_completed_task_usd": 0.5},
                       {"complete": False}, {"tool_total": 0}, {"cost_per_completed_task_usd": None}):
            self.assertFalse(tier.evaluate_mistral_gate({**nano, **change}, kimi)["passed"])
        report = tier.render_comparison(dict(zip(tier.TIERS, [kimi, nano, flash, kimi])),
                                        {"tier1": "tier3", "tier2": "tier3"})
        self.assertIn("PASS vs tier3", report)
        self.assertIn("REJECT vs tier3: patch regression", report)

    def test_local_launcher_rejects_mistral_and_clears_inherited_env(self):
        run = subprocess.run([sys.executable, tier.ROOT / "wsl/pi_local.py", "mistral", "--smoke"],
                             text=True, capture_output=True)
        self.assertEqual(run.returncode, 2)
        self.assertIn("invalid choice", run.stderr)
        args = pi_local.sandbox("bwrap", "/package", "/node", "/worktree", "/bridge", "/models", "basalt", False)
        self.assertIn("--clearenv", args)
        exported = {args[i + 1] for i, arg in enumerate(args) if arg == "--setenv"}
        self.assertFalse({"MISTRAL_API_KEY", "MOONSHOT_API_KEY"} & exported)
        self.assertEqual(set(pi_local.select_model("basalt")["providers"]), {"basalt"})

    def test_shell_launchers_unset_inherited_keys(self):
        for name, stop_at in (("pi-swarm.sh", "# Discover active WSL interop"),
                              ("pi-github-dispatch.sh", 'if [[ -z "$TARGET_REPO"')):
            source = (tier.ROOT / "wsl" / name).read_text().split(stop_at, 1)[0]
            for free, budget in (("1", "0.5"), ("0", "0"), ("0", "0.00")):
                with self.subTest(name=name, free=free, budget=budget):
                    env = dict(os.environ, HOME=str(self.out), PI_FREE_MODE=free, PI_BUDGET_CAP_USD=budget,
                               MISTRAL_API_KEY="dummy-in-memory", MOONSHOT_API_KEY="dummy-in-memory")
                    run = subprocess.run(["bash", "-c", source +
                                          '\ntest -z "${MISTRAL_API_KEY+x}${MOONSHOT_API_KEY+x}"'],
                                         env=env, text=True, capture_output=True)
                    self.assertEqual(run.returncode, 0, run.stderr)

    def test_swarm_panes_forward_the_daily_budget(self):
        script = (tier.ROOT / "wsl/pi-swarm.sh").read_text()
        source = script.split("\ncreate_wall_session()", 1)[0]
        invocation = '\npane_launch_cmd worker1 job mistral/mistral-nano-4-128b /prompt /work hybrid 0.50 purpose'
        for value, expected in ((None, "1.00"), ("", "1.00"), (" \t ", "1.00"), ("1.", "1."), (".5", ".5"),
                                ("0.25", "0.25"), (" 0.25 ", "0.25"), (" \t0.25 ", "0.25"),
                                ("1.00", "1.00"), ("0", "0"),
                                ("-0.00", "0"), ("0,25", "0"), ("abc", "0"), ("invalid'budget", "0")):
            with self.subTest(value=value):
                env = dict(os.environ, HOME=str(self.out))
                env.pop("PI_DAILY_BUDGET_CAP_USD", None)
                if value is not None:
                    env["PI_DAILY_BUDGET_CAP_USD"] = value
                result = subprocess.run(["bash", "-c", source + invocation],
                                        env=env,
                                        check=True, capture_output=True, text=True)
                self.assertIn(f'PI_DAILY_BUDGET_CAP_USD="{expected}"', result.stdout)
        self.assertIn(r'PI_BUDGET_CAP_USD=\"$eff_budget\" PI_DAILY_BUDGET_CAP_USD=\"$DAILY_BUDGET_CAP\"', script)


if __name__ == "__main__":
    unittest.main()
