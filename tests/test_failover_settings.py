"""Tests for failover settings validation and inspection (route-01).

Run: python3 -m unittest tests.test_failover_settings
"""
import contextlib
import io
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "swarm-history"))

import cli_proxy  # noqa: E402

CONFIG_PATH = ROOT / "config" / "cli-proxy.json"


def shipped_raw():
    return json.loads(CONFIG_PATH.read_text())


def base_config():
    return cli_proxy.load_config(CONFIG_PATH)


def with_failover(**overrides):
    """Shipped config with the failover block replaced by overrides."""
    raw = shipped_raw()
    raw["failover"] = overrides
    return raw


class FailoverValidationTests(unittest.TestCase):
    def test_shipped_config_loads_and_failover_round_trips(self):
        fo = base_config()["failover"]
        self.assertEqual(fo["mode"], "advise")
        self.assertEqual(fo["defaultPrivacy"], "private")
        self.assertEqual(fo["moveAfterFailures"], 2)
        self.assertEqual(fo["rateLimitCooldownMinutes"], 30)
        self.assertEqual(fo["moveOn"], ["verification_failed",
                                        "judge_rejected", "out_of_credit",
                                        "rate_limited", "unavailable"])
        self.assertEqual(fo["finishLane"], "basalt-direct")

    def test_missing_block_gives_mode_off(self):
        raw = shipped_raw()
        del raw["failover"]
        config = cli_proxy.validate_config(raw)
        self.assertEqual(config["failover"]["mode"], "off")
        self.assertEqual(config["failover"]["defaultPrivacy"], "private")

    def test_each_valid_mode_accepted(self):
        for mode in ("off", "advise", "on"):
            config = cli_proxy.validate_config(with_failover(mode=mode))
            self.assertEqual(config["failover"]["mode"], mode)

    def test_invalid_mode_refused_with_clear_message(self):
        for bad in ("Off", "enabled", "sometimes", "", True, 1, None):
            with self.subTest(mode=bad):
                with self.assertRaises(cli_proxy.ConfigError) as ctx:
                    cli_proxy.validate_config(with_failover(mode=bad))
                self.assertIn("mode", str(ctx.exception))

    def test_unknown_field_refused(self):
        raw = with_failover(mode="off")
        raw["failover"]["colour"] = "blue"
        with self.assertRaises(cli_proxy.ConfigError) as ctx:
            cli_proxy.validate_config(raw)
        self.assertIn("unknown field", str(ctx.exception))
        self.assertIn("colour", str(ctx.exception))

    def test_invalid_defaultPrivacy_still_refused(self):
        # The existing privacy gate must stay exactly as it was.
        with self.assertRaises(cli_proxy.ConfigError) as ctx:
            cli_proxy.validate_config(with_failover(defaultPrivacy="secret"))
        self.assertIn("defaultPrivacy", str(ctx.exception))

    def test_move_after_failures_bounds(self):
        for good in (1, 5):
            config = cli_proxy.validate_config(
                with_failover(moveAfterFailures=good))
            self.assertEqual(config["failover"]["moveAfterFailures"], good)
        for bad in (0, 6, -1, 1.5, "2", True, None):
            with self.subTest(value=bad):
                with self.assertRaises(cli_proxy.ConfigError) as ctx:
                    cli_proxy.validate_config(
                        with_failover(moveAfterFailures=bad))
                self.assertIn("moveAfterFailures", str(ctx.exception))

    def test_rate_limit_cooldown_bounds(self):
        for good in (1, 1440):
            config = cli_proxy.validate_config(
                with_failover(rateLimitCooldownMinutes=good))
            self.assertEqual(config["failover"]["rateLimitCooldownMinutes"],
                             good)
        for bad in (0, 1441, -1, 2.5, "30", True, None):
            with self.subTest(value=bad):
                with self.assertRaises(cli_proxy.ConfigError) as ctx:
                    cli_proxy.validate_config(
                        with_failover(rateLimitCooldownMinutes=bad))
                self.assertIn("rateLimitCooldownMinutes", str(ctx.exception))

    def test_move_on_must_be_non_empty_list_of_known_reasons(self):
        config = cli_proxy.validate_config(
            with_failover(moveOn=["rate_limited"]))
        self.assertEqual(config["failover"]["moveOn"], ["rate_limited"])
        for bad in ([], "rate_limited", ["verification_failed", "nope"],
                    ["RATE_LIMITED"], [123]):
            with self.subTest(value=bad):
                with self.assertRaises(cli_proxy.ConfigError) as ctx:
                    cli_proxy.validate_config(with_failover(moveOn=bad))
                self.assertIn("moveOn", str(ctx.exception))

    def test_finish_lane_must_be_local_and_enabled(self):
        config = cli_proxy.validate_config(with_failover(finishLane="basalt-direct"))
        self.assertEqual(config["failover"]["finishLane"], "basalt-direct")
        # Disabled local lane.
        with self.assertRaises(cli_proxy.ConfigError) as ctx:
            cli_proxy.validate_config(with_failover(finishLane="ollama-local"))
        self.assertIn("finishLane", str(ctx.exception))
        self.assertIn("disabled", str(ctx.exception))
        # Cloud/external lane (free but not local).
        with self.assertRaises(cli_proxy.ConfigError) as ctx:
            cli_proxy.validate_config(with_failover(finishLane="opencode-free"))
        self.assertIn("finishLane", str(ctx.exception))
        self.assertIn("local", str(ctx.exception))
        # Paid lane.
        with self.assertRaises(cli_proxy.ConfigError):
            cli_proxy.validate_config(with_failover(finishLane="kimi-api"))
        # Unknown lane id.
        with self.assertRaises(cli_proxy.ConfigError) as ctx:
            cli_proxy.validate_config(with_failover(finishLane="no-such-lane"))
        self.assertIn("unknown lane", str(ctx.exception))


class FailoverCommandTests(unittest.TestCase):
    def test_failover_command_prints_settings_and_chains(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = cli_proxy.main(["failover"])
        self.assertEqual(rc, 0)
        text = out.getvalue()
        self.assertIn("mode: 'advise'", text)
        self.assertIn("finishLane: 'basalt-direct'", text)
        for rule in ("architect", "default", "lead", "local-only",
                     "reviewer", "worker", "worker:docs", "worker:hard"):
            self.assertIn(f"rule {rule}:", text)
        # Blocked/off lanes are marked with their reason.
        self.assertIn("[blocked: disabled in config]", text)
        self.assertIn("private/unclassified", text)
        self.assertIn("rule local-only: basalt-direct", text)


class RoutingUnchangedTests(unittest.TestCase):
    """route-01 validates and inspects only; routing behaviour is intact."""

    def test_worker_and_default_chains_unchanged(self):
        config = base_config()
        self.assertEqual(
            cli_proxy.plan_route(config, role="worker")["chain"],
            ["basalt-local", "basalt-direct"])
        self.assertEqual(
            cli_proxy.plan_route(config, role="worker", task="docs")["chain"],
            ["basalt-local", "basalt-direct"])
        plan = cli_proxy.plan_route(config, role="default")
        self.assertEqual(plan["privacy"], "private")
        self.assertNotIn("opencode-free", plan["chain"])

    def test_mode_does_not_change_planning(self):
        for mode in ("off", "advise", "on"):
            config = cli_proxy.validate_config(with_failover(mode=mode))
            plan = cli_proxy.plan_route(config, role="worker")
            self.assertEqual(plan["chain"], ["basalt-local", "basalt-direct"])


if __name__ == "__main__":
    unittest.main()