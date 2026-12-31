"""Tests for lane choice (route-04): choose / choices / unchoose; the
plan and failover commands now apply the stored choice too.

A choice only reorders the chain before the existing checks; it can
never enable a disabled lane, paid use, or cloud use for private work.

Run: python3 -m unittest tests.test_lane_choice
"""
import contextlib
import io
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

CONFIG_PATH = ROOT / "config" / "cli-proxy.json"


def base_config():
    return cli_proxy.load_config(CONFIG_PATH)


class LaneChoiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.choice_path = Path(self.tmp.name) / "lane-choice.json"
        self.env = mock.patch.dict(
            os.environ, {"PI_LANE_CHOICE": str(self.choice_path)})
        self.env.start()
        self.addCleanup(self.env.stop)

    def plan(self, **kwargs):
        kwargs.setdefault("role", "worker")
        return cli_proxy.plan_route(base_config(), **kwargs)

    # --- the choice reorders, nothing else -----------------------------

    def test_choice_lands_first_for_that_role_only(self):
        plan = self.plan(lane_choice="claude-direct",
                         allow_included=True, allow_cloud=True)
        self.assertEqual(plan["chain"][0], "claude-direct")
        # The rest of the chain keeps rule order after the choice.
        self.assertEqual(plan["chain"][1:],
                         ["basalt-local", "basalt-direct", "opencode-free",
                          "antigravity"])
        # Another role's plan is untouched by the same choice.
        other = cli_proxy.plan_route(base_config(), role="lead",
                                     allow_included=True, allow_cloud=True)
        self.assertNotEqual(other["chain"][0], "claude-direct")

    def test_choice_adds_lane_the_rule_does_not_name(self):
        # devin is not in the worker rule; with public privacy and
        # explicit included-lane selection it is routable, at the front.
        plan = self.plan(lane_choice="devin", privacy="public",
                         allow_included=True)
        self.assertEqual(plan["chain"][0], "devin")

    def test_choice_is_per_role_key(self):
        choices = {"worker": "claude-direct"}
        plan = cli_proxy.plan_route(base_config(), role="worker",
                                    lane_choice=choices.get("worker"),
                                    allow_included=True, allow_cloud=True)
        self.assertEqual(plan["chain"][0], "claude-direct")
        plan = cli_proxy.plan_route(base_config(), role="default",
                                    lane_choice=choices.get("default"))
        self.assertEqual(plan["chain"], ["basalt-local", "basalt-direct"])

    def test_unknown_lane_choice_is_ignored(self):
        plan = self.plan(lane_choice="no-such-lane")
        self.assertEqual(plan["chain"], ["basalt-local", "basalt-direct"])

    # --- a choice cannot weaken an existing check ----------------------

    def test_choice_cannot_enable_a_disabled_lane(self):
        for lid in ("ollama-local", "grok-build", "anthropic-api"):
            with self.subTest(lane=lid):
                plan = self.plan(lane_choice=lid)
                self.assertNotIn(lid, plan["chain"])
                reasons = {r["lane"]: r["reason"] for r in plan["skipped"]}
                self.assertIn(lid, reasons)

    def test_choice_cannot_allow_paid_use(self):
        plan = self.plan(lane_choice="kimi-api", allow_cloud=True)
        self.assertNotIn("kimi-api", plan["chain"])
        reasons = {r["lane"]: r["reason"] for r in plan["skipped"]}
        self.assertIn("paid", reasons["kimi-api"])

    def test_choice_cannot_send_private_work_to_cloud(self):
        plan = self.plan(lane_choice="opencode-free")
        self.assertNotIn("opencode-free", plan["chain"])
        reasons = {r["lane"]: r["reason"] for r in plan["skipped"]}
        self.assertIn("private/unclassified", reasons["opencode-free"])

    def test_blocked_choice_reports_reason_and_keeps_normal_chain(self):
        plan = self.plan(lane_choice="ollama-local")
        self.assertEqual(plan["chain"], ["basalt-local", "basalt-direct"])
        reasons = {r["lane"]: r["reason"] for r in plan["skipped"]}
        self.assertEqual(reasons["ollama-local"], "disabled in config")

    # --- the commands ---------------------------------------------------

    def run_cmd(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli_proxy.main(argv)
        return rc, out.getvalue(), err.getvalue()

    def test_choose_refuses_unknown_role_and_lane(self):
        rc, _, err = self.run_cmd(["choose", "basalt-local",
                                   "--role", "nosuchrole"])
        self.assertEqual(rc, 2)
        self.assertIn("unknown role", err)
        rc, _, err = self.run_cmd(["choose", "no-such-lane",
                                   "--role", "worker"])
        self.assertEqual(rc, 2)
        self.assertIn("unknown lane", err)
        self.assertFalse(self.choice_path.exists())

    def test_choose_prints_whether_the_lane_would_be_used(self):
        rc, out, _ = self.run_cmd(["choose", "claude-direct",
                                   "--role", "worker"])
        self.assertEqual(rc, 0)
        self.assertIn("would not be used now", out)
        self.assertIn("private", out)
        rc, out, _ = self.run_cmd(["choose", "basalt-direct",
                                   "--role", "worker"])
        self.assertEqual(rc, 0)
        self.assertIn("will try basalt-direct first", out)

    def test_choices_prints_chosen_and_first_lane_per_role(self):
        cli_proxy.write_lane_choices({"worker": "claude-direct"})
        rc, out, _ = self.run_cmd(["choices"])
        self.assertEqual(rc, 0)
        self.assertIn("worker: chosen=claude-direct", out)
        self.assertIn("first-tried=basalt-local", out)  # private default
        for role in ("default", "lead", "worker:docs"):
            self.assertIn(f"{role}: chosen=(none)", out)

    def test_unchoose_drops_the_key(self):
        cli_proxy.write_lane_choices({"worker": "claude-direct",
                                      "lead": "antigravity"})
        rc, out, _ = self.run_cmd(["unchoose", "--role", "worker"])
        self.assertEqual(rc, 0)
        data = json.loads(self.choice_path.read_text())
        self.assertEqual(data, {"lead": "antigravity"})
        rc, _, err = self.run_cmd(["unchoose", "--role", "nosuchrole"])
        self.assertEqual(rc, 2)
        self.assertIn("unknown role", err)

    def test_file_is_mode_600_and_valid_json(self):
        self.run_cmd(["choose", "claude-direct", "--role", "worker"])
        mode = self.choice_path.stat().st_mode & 0o777
        self.assertEqual(mode, 0o600)
        data = json.loads(self.choice_path.read_text())
        self.assertEqual(data, {"worker": "claude-direct"})
        self.run_cmd(["unchoose", "--role", "worker"])
        self.assertEqual(json.loads(self.choice_path.read_text()), {})

    # --- missing and damaged files ---------------------------------------

    def test_missing_file_changes_nothing(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            choices = cli_proxy.read_lane_choices()
        self.assertEqual(choices, {})
        self.assertEqual(err.getvalue(), "")
        self.assertEqual(self.plan()["chain"], ["basalt-local",
                                                "basalt-direct"])

    def test_damaged_file_is_ignored_with_a_warning(self):
        self.choice_path.write_text("{not json", encoding="utf-8")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            choices = cli_proxy.read_lane_choices()
        self.assertEqual(choices, {})
        self.assertIn("damaged", err.getvalue())
        self.assertEqual(self.plan()["chain"], ["basalt-local",
                                                "basalt-direct"])
        self.choice_path.write_text("[1, 2]", encoding="utf-8")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            choices = cli_proxy.read_lane_choices()
        self.assertEqual(choices, {})
        self.assertIn("damaged", err.getvalue())

    # --- plan and failover apply the stored choice (route-06) ----------

    def test_plan_uses_the_stored_choice_when_checks_allow(self):
        rc, _, _ = self.run_cmd(["choose", "opencode-free", "--role", "worker"])
        self.assertEqual(rc, 0)
        rc, out, _ = self.run_cmd(["plan", "--role", "worker",
                                   "--privacy", "public"])
        self.assertEqual(rc, 0)
        plan = json.loads(out)
        self.assertEqual(plan["chain"],
                         ["opencode-free", "basalt-local", "basalt-direct"])

    def test_private_plan_keeps_local_chain_and_lists_the_blocked_pick(self):
        rc, _, _ = self.run_cmd(["choose", "opencode-free", "--role", "worker"])
        self.assertEqual(rc, 0)
        rc, out, _ = self.run_cmd(["plan", "--role", "worker"])
        self.assertEqual(rc, 0)
        plan = json.loads(out)
        self.assertEqual(plan["chain"], ["basalt-local", "basalt-direct"])
        self.assertEqual(plan["skipped"][0]["lane"], "opencode-free")
        self.assertIn("private", plan["skipped"][0]["reason"])

    def test_no_choice_file_plan_and_failover_unchanged(self):
        self.assertFalse(self.choice_path.exists())
        rc, out, _ = self.run_cmd(["plan", "--role", "worker"])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out),
                         cli_proxy.plan_route(base_config(), role="worker"))
        rc, out, _ = self.run_cmd(["failover"])
        self.assertEqual(rc, 0)
        self.assertEqual(out, cli_proxy.failover_report(base_config()) + "\n")

    def test_damaged_choice_file_warns_and_plans_normally(self):
        self.choice_path.write_text("{not json", encoding="utf-8")
        rc, out, err = self.run_cmd(["plan", "--role", "worker"])
        self.assertEqual(rc, 0)
        self.assertIn("warning", err)
        self.assertIn("damaged", err)
        self.assertEqual(json.loads(out)["chain"],
                         ["basalt-local", "basalt-direct"])

    def test_failover_lists_chosen_lane_first(self):
        rc, before, _ = self.run_cmd(["failover"])
        self.assertEqual(rc, 0)
        cli_proxy.write_lane_choices({"worker": "opencode-free",
                                      "reviewer": "ollama-local"})
        rc, out, _ = self.run_cmd(["failover"])
        self.assertEqual(rc, 0)

        def rule_line(text, name):
            return next(ln for ln in text.splitlines()
                        if ln.startswith(f"rule {name}: "))

        worker = rule_line(out, "worker")
        # The pick is shown first, with its reason (blocked here: private
        # work); the rest of the chain keeps rule order.
        self.assertTrue(worker.startswith("rule worker: opencode-free [blocked:"))
        self.assertIn("] -> basalt-local -> basalt-direct", worker)
        # A rule without a choice is untouched.
        self.assertEqual(rule_line(out, "lead"), rule_line(before, "lead"))
        # A blocked pick still shows first, with its reason.
        self.assertTrue(rule_line(out, "reviewer").startswith(
            "rule reviewer: ollama-local [blocked: disabled in config] ->"))

    def test_choice_key_follows_the_rule_plan_route_will_use(self):
        cli_proxy.write_lane_choices({"worker:docs": "basalt-direct",
                                      "default": "basalt-direct"})
        rc, out, _ = self.run_cmd(["plan", "--role", "worker",
                                   "--task", "docs"])
        self.assertEqual(rc, 0)
        plan = json.loads(out)
        self.assertEqual(plan["rule"], "worker:docs")
        self.assertEqual(plan["chain"], ["basalt-direct", "basalt-local"])
        # The task-specific key does not touch the plain worker rule.
        rc, out, _ = self.run_cmd(["plan", "--role", "worker"])
        self.assertEqual(rc, 0)
        plan = json.loads(out)
        self.assertEqual(plan["rule"], "worker")
        self.assertEqual(plan["chain"][0], "basalt-local")
        # An unknown role falls back to the default rule and its choice.
        rc, out, _ = self.run_cmd(["plan", "--role", "nosuchrole"])
        self.assertEqual(rc, 0)
        plan = json.loads(out)
        self.assertEqual(plan["rule"], "default")
        self.assertEqual(plan["chain"], ["basalt-direct", "basalt-local"])


if __name__ == "__main__":
    unittest.main()
