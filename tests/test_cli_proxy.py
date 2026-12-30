"""Tests for swarm-history/cli_proxy.py (queue item 6, CLI proxy).

Run: python3 -m pytest tests/test_cli_proxy.py -q
 or: python3 -m unittest tests.test_cli_proxy
"""
import copy
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "swarm-history"))

import cli_proxy  # noqa: E402


def base_config():
    return cli_proxy.load_config(ROOT / "config" / "cli-proxy.json")


def priced_kimi(config):
    config = copy.deepcopy(config)
    config["lanes"]["kimi-api"]["inputUsdPerMTok"] = 2.0
    config["lanes"]["kimi-api"]["outputUsdPerMTok"] = 10.0
    return config


class ConfigGateTests(unittest.TestCase):
    def test_shipped_config_is_valid_and_loopback(self):
        config = base_config()
        self.assertEqual(config["proxy"]["host"], "127.0.0.1")
        self.assertIn("default", config["rules"])

    def test_public_bind_rejected(self):
        raw = json.loads((ROOT / "config" / "cli-proxy.json").read_text())
        raw["proxy"]["host"] = "0.0.0.0"
        with self.assertRaises(cli_proxy.ConfigError):
            cli_proxy.validate_config(raw)

    def test_subscription_oauth_via_proxy_rejected(self):
        raw = json.loads((ROOT / "config" / "cli-proxy.json").read_text())
        for lane in raw["lanes"]:
            if lane["id"] == "codex-subscription":
                lane["transport"] = "proxy"
                lane["enabled"] = True
        with self.assertRaises(cli_proxy.ConfigError):
            cli_proxy.validate_config(raw)

    def test_direct_only_via_proxy_rejected(self):
        raw = json.loads((ROOT / "config" / "cli-proxy.json").read_text())
        for lane in raw["lanes"]:
            if lane["id"] == "antigravity":
                lane["transport"] = "proxy"
        with self.assertRaises(cli_proxy.ConfigError):
            cli_proxy.validate_config(raw)

    def test_api_key_lane_must_name_env_not_value(self):
        raw = json.loads((ROOT / "config" / "cli-proxy.json").read_text())
        for lane in raw["lanes"]:
            if lane["id"] == "kimi-api":
                del lane["apiKeyEnv"]
        with self.assertRaises(cli_proxy.ConfigError):
            cli_proxy.validate_config(raw)

    def test_unknown_lane_in_rule_rejected(self):
        raw = json.loads((ROOT / "config" / "cli-proxy.json").read_text())
        raw["rules"]["worker"]["lanes"].append("nope")
        with self.assertRaises(cli_proxy.ConfigError):
            cli_proxy.validate_config(raw)


class RoutingTests(unittest.TestCase):
    def test_worker_free_local_first_paid_and_cloud_blocked_by_default(self):
        plan = cli_proxy.plan_route(base_config(), role="worker")
        self.assertEqual(plan["privacy"], "private")
        self.assertEqual(plan["chain"], ["basalt-local", "basalt-direct"])
        skipped = {row["lane"]: row["reason"] for row in plan["skipped"]}
        self.assertIn("opencode-free", skipped)
        self.assertIn("private/unclassified", skipped["opencode-free"])
        self.assertIn("kimi-api", skipped)

    def test_private_default_blocks_opencode_free_and_all_cloud_lanes(self):
        config = priced_kimi(base_config())
        for role in ("default", "worker", "worker:hard", "worker:docs",
                     "lead", "architect", "reviewer", "local-only"):
            plan = cli_proxy.plan_route(
                config, role=role, allow_paid=True, allow_included=True,
                est_input_tokens=1000, est_output_tokens=1000)
            self.assertNotIn("opencode-free", plan["chain"],
                             f"role={role} leaked private work to opencode-free")
            for lid in plan["chain"]:
                self.assertTrue(config["lanes"][lid]["privateOk"],
                                f"role={role} routed private work to non-private lane {lid}")

    def test_cloud_opt_in_unlocks_opencode_free(self):
        config = base_config()
        plan_public = cli_proxy.plan_route(config, role="worker", privacy="public")
        self.assertEqual(plan_public["chain"],
                         ["basalt-local", "basalt-direct", "opencode-free"])
        plan_opt_in = cli_proxy.plan_route(config, role="reviewer", allow_cloud=True)
        self.assertEqual(plan_opt_in["chain"][0], "opencode-free")

    def test_architect_has_basalt_direct_fallback(self):
        plan = cli_proxy.plan_route(base_config(), role="architect", proxy_up=False)
        self.assertEqual(plan["chain"], ["basalt-direct"])

    def test_task_rule_beats_role_rule(self):
        plan = cli_proxy.plan_route(base_config(), role="worker", task="docs",
                                    allow_paid=True, allow_cloud=True)
        self.assertEqual(plan["rule"], "worker:docs")
        self.assertNotIn("kimi-api", plan["chain"])

    def test_unknown_role_falls_back_to_default(self):
        plan = cli_proxy.plan_route(base_config(), role="whatever")
        self.assertEqual(plan["rule"], "default")

    def test_paid_needs_allow_paid_and_known_price(self):
        config = base_config()
        plan = cli_proxy.plan_route(config, role="architect", allow_paid=True,
                                    allow_cloud=True)
        self.assertNotIn("kimi-api", plan["chain"])  # price unknown, cap set
        plan = cli_proxy.plan_route(priced_kimi(config), role="architect",
                                    allow_paid=True, allow_cloud=True,
                                    est_input_tokens=1000,
                                    est_output_tokens=1000)
        self.assertEqual(plan["chain"], ["basalt-local", "basalt-direct", "kimi-api"])

    def test_daily_cap_blocks_paid(self):
        plan = cli_proxy.plan_route(priced_kimi(base_config()),
                                    role="architect", allow_paid=True,
                                    allow_cloud=True,
                                    spent_usd_today=4.99,
                                    est_input_tokens=100_000,
                                    est_output_tokens=100_000)
        self.assertNotIn("kimi-api", plan["chain"])
        reasons = {row["lane"]: row["reason"] for row in plan["skipped"]}
        self.assertIn("daily USD cap", reasons["kimi-api"])

    def test_per_run_cap_blocks_paid(self):
        plan = cli_proxy.plan_route(priced_kimi(base_config()),
                                    role="architect", allow_paid=True,
                                    allow_cloud=True,
                                    est_input_tokens=1_000_000,
                                    est_output_tokens=1_000_000)
        self.assertNotIn("kimi-api", plan["chain"])

    def test_subscription_lane_needs_explicit_selection(self):
        config = base_config()
        plan = cli_proxy.plan_route(config, role="lead", allow_cloud=True)
        self.assertNotIn("antigravity", plan["chain"])
        plan = cli_proxy.plan_route(config, role="lead", allow_included=True,
                                    allow_cloud=True)
        self.assertIn("antigravity", plan["chain"])

    def test_unverified_terms_lane_never_routed(self):
        config = base_config()
        config["rules"]["default"]["lanes"].insert(0, "codex-subscription")
        config["lanes"]["codex-subscription"]["enabled"] = True
        plan = cli_proxy.plan_route(config, role="worker",
                                    allow_included=True, allow_cloud=True)
        self.assertNotIn("codex-subscription", plan["chain"])

    def test_proxy_down_means_direct_fallback_only(self):
        plan = cli_proxy.plan_route(base_config(), role="worker",
                                    proxy_up=False)
        self.assertEqual(plan["chain"], ["basalt-direct"])
        plan_public = cli_proxy.plan_route(base_config(), role="worker",
                                           proxy_up=False, privacy="public")
        self.assertEqual(plan_public["chain"], ["basalt-direct", "opencode-free"])

    def test_kill_switch_disables_proxy_lanes(self):
        with mock.patch.dict(os.environ, {cli_proxy.KILL_SWITCH_ENV: "1"}):
            plan = cli_proxy.plan_route(base_config(), role="worker")
        self.assertFalse(plan["proxyUp"])
        self.assertNotIn("basalt-local", plan["chain"])

    def test_local_only_rule_has_no_cloud(self):
        plan = cli_proxy.plan_route(base_config(), role="local-only",
                                    allow_paid=True, allow_included=True,
                                    allow_cloud=True)
        self.assertEqual(plan["chain"], ["basalt-direct"])


class ExecuteTests(unittest.TestCase):
    def test_free_to_paid_fallback_and_cost_log(self):
        config = priced_kimi(base_config())
        plan = cli_proxy.plan_route(config, role="architect", allow_paid=True,
                                    allow_cloud=True,
                                    est_input_tokens=1000,
                                    est_output_tokens=1000)

        def sender(lane):
            if lane["id"] in ("basalt-local", "basalt-direct"):
                return {"ok": False, "error": "429", "inputTokens": 10,
                        "outputTokens": 0}
            return {"ok": True, "inputTokens": 1000, "outputTokens": 500}

        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "proxy-cost.jsonl"
            out = cli_proxy.execute_chain(config, plan, sender,
                                          log_path=log, agent="lead",
                                          task="design")
            rows = cli_proxy.read_cost_log(log)
        self.assertTrue(out["ok"])
        self.assertEqual(out["lane"], "kimi-api")
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0]["costUsd"], 0.0)
        self.assertTrue(rows[0]["costKnown"])
        self.assertAlmostEqual(rows[2]["costUsd"], 0.007)
        self.assertEqual(rows[2]["classification"], "paid")
        self.assertEqual(rows[2]["transport"], "proxy")

    def test_proxy_down_skips_remaining_proxy_lanes(self):
        config = priced_kimi(base_config())
        config["rules"]["worker"]["lanes"] = [
            "basalt-local", "kimi-api", "basalt-direct"]
        plan = cli_proxy.plan_route(config, role="worker", allow_paid=True,
                                    allow_cloud=True,
                                    est_input_tokens=10, est_output_tokens=10)
        seen = []

        def sender(lane):
            seen.append(lane["id"])
            if lane["transport"] == "proxy":
                return {"ok": False, "proxyDown": True, "error": "refused"}
            return {"ok": True, "inputTokens": 1, "outputTokens": 1}

        out = cli_proxy.execute_chain(config, plan, sender)
        self.assertTrue(out["ok"])
        self.assertEqual(out["lane"], "basalt-direct")
        self.assertEqual(seen, ["basalt-local", "basalt-direct"])

    def test_sender_exception_falls_through(self):
        config = base_config()
        plan = cli_proxy.plan_route(config, role="worker")

        def sender(lane):
            if lane["id"] == "basalt-local":
                raise RuntimeError("boom")
            return {"ok": True, "inputTokens": 1, "outputTokens": 1}

        out = cli_proxy.execute_chain(config, plan, sender)
        self.assertEqual(out["lane"], "basalt-direct")

    def test_all_fail_returns_not_ok(self):
        config = base_config()
        plan = cli_proxy.plan_route(config, role="worker:docs".split(":")[0],
                                    task="docs")
        out = cli_proxy.execute_chain(
            config, plan, lambda lane: {"ok": False, "error": "x"})
        self.assertFalse(out["ok"])
        self.assertIsNone(out["lane"])


class CostLogTests(unittest.TestCase):
    def test_spend_summary_counts_unknown_not_invented(self):
        rows = [
            {"timestamp": "2026-12-21T10:00:00+00:00", "lane": "kimi-api",
             "inputTokens": 100, "outputTokens": 50, "costUsd": 0.01,
             "costKnown": True},
            {"timestamp": "2026-12-21T11:00:00+00:00", "lane": "devin",
             "inputTokens": 10, "outputTokens": 5, "costUsd": None,
             "costKnown": False},
            {"timestamp": "2026-12-20T11:00:00+00:00", "lane": "kimi-api",
             "inputTokens": 999, "outputTokens": 999, "costUsd": 9.0,
             "costKnown": True},
        ]
        summary = cli_proxy.spend_summary(rows, day="2026-12-21")
        self.assertEqual(summary["calls"], 2)
        self.assertEqual(summary["spentUsd"], 0.01)
        self.assertEqual(summary["unknownCostCalls"], 1)
        self.assertEqual(summary["tokens"], 165)

    def test_estimate_cost_local_zero_paid_unknown(self):
        config = base_config()
        self.assertEqual(cli_proxy.estimate_cost_usd(
            config["lanes"]["basalt-local"], 10**6, 10**6), 0.0)
        self.assertIsNone(cli_proxy.estimate_cost_usd(
            config["lanes"]["kimi-api"], 1000, 1000))


class RenderTests(unittest.TestCase):
    def test_rendered_config_loopback_no_oauth_no_secrets(self):
        text = cli_proxy.render_cliproxyapi_config(base_config())
        self.assertIn('host: "127.0.0.1"', text)
        self.assertIn("allow-remote: false", text)
        self.assertNotIn("0.0.0.0", text)
        for forbidden in ("--claude-login", "--codex-login",
                          "--gemini-cli-login", "sk-"):
            self.assertNotIn(forbidden, text)
        self.assertIn("MOONSHOT_API_KEY", text)  # env name, not a value
        self.assertIn("basalt-local", text)

    def test_probe_never_goes_off_box(self):
        config = base_config()
        config["proxy"]["host"] = "203.0.113.10"
        self.assertFalse(cli_proxy.probe_proxy(config, timeout=0.1))


if __name__ == "__main__":
    unittest.main()
