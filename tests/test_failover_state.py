"""State-file skip logic for failover suggestions (route-03).

An out-of-credit lane is skipped until its reset time (or until a person
clears it); a rate-limited lane for rateLimitCooldownMinutes. A damaged
state file skips every non-local lane. The clock is injected as a datetime,
so nothing here waits. No account name, key or token is ever stored.

Run: python3 -B -m unittest tests.test_failover_state -v
"""
import ast
import copy
import json
import os
import stat
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]

from supervisor import failover  # noqa: E402

SHIPPED = failover.load_settings()
NOW = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)


class LaneStateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.path = self.dir / "lane-state.json"

    def status(self, lane_id, now=NOW, state=None, settings=None):
        if state is None:
            state = failover.read_lane_state(self.path)
        return failover.lane_status(lane_id, now, state, settings or SHIPPED)

    # Chain walk -----------------------------------------------------------

    def test_fake_out_of_credit_walks_whole_chain_and_ends_local(self):
        job = {"role": "worker", "privacy": "public"}
        attempts = [{"provider": "basalt"}, {"provider": "basalt"}]  # two local tries, per moveAfterFailures
        reset = NOW + timedelta(hours=5)
        walked, final = [], None
        for _ in range(20):  # bounded; a walk that never ends fails the test
            state = failover.read_lane_state(self.path)
            # "backend_overloaded" is the mapped input reason; the lane mark
            # itself is the fake out-of-credit reply.
            lane, why, _ = failover.suggest_lane(job, "backend_overloaded", attempts, SHIPPED,
                                              lane_state=state, now=NOW)
            self.assertIsNotNone(lane, why)
            lane_info = SHIPPED["lanes"][lane]
            if lane_info.get("costClass") == "local":
                final = lane
                break
            walked.append(lane)
            failover.mark_lane(lane, "out_of_credit", NOW, path=self.path, reset_at=reset)
            attempts.append({"provider": lane_info.get("provider")})
        self.assertEqual(walked, ["opencode-free", "antigravity", "claude-direct"])
        self.assertEqual(final, "basalt-direct")  # the finish lane, always local
        marks = failover.read_lane_state(self.path)
        self.assertEqual(set(marks), set(walked))
        self.assertTrue(all(m["reason"] == "out_of_credit" for m in marks.values()))

    def test_default_behaviour_is_unchanged_without_lane_state(self):
        failover.mark_lane("opencode-free", "out_of_credit", NOW, path=self.path)
        lane, _, _ = failover.suggest_lane({"role": "worker", "privacy": "public"},
                                        "backend_overloaded", [{"provider": "basalt"}, {"provider": "basalt"}], SHIPPED)
        self.assertEqual(lane, "opencode-free")  # marks ignored when not given

    # Reset timing ----------------------------------------------------------

    def test_rate_limited_lane_returns_after_cooldown_not_before(self):
        failover.mark_lane("opencode-free", "rate_limited", NOW, path=self.path)
        state = failover.read_lane_state(self.path)
        one_before = NOW + timedelta(minutes=30) - timedelta(minutes=1)
        self.assertEqual(self.status("opencode-free", one_before, state),
                         "skipped:rate_limited")
        at_cooldown = NOW + timedelta(minutes=30)
        self.assertEqual(self.status("opencode-free", at_cooldown, state), "available")

    def test_custom_cooldown_minutes_from_settings(self):
        settings = copy.deepcopy(SHIPPED)
        settings["failover"]["rateLimitCooldownMinutes"] = 5
        failover.mark_lane("antigravity", "rate_limited", NOW, path=self.path)
        state = failover.read_lane_state(self.path)
        self.assertEqual(self.status("antigravity", NOW + timedelta(minutes=4), state, settings),
                         "skipped:rate_limited")
        self.assertEqual(self.status("antigravity", NOW + timedelta(minutes=5), state, settings),
                         "available")

    def test_out_of_credit_returns_exactly_at_reset_time(self):
        reset = NOW + timedelta(hours=2)
        failover.mark_lane("claude-direct", "out_of_credit", NOW, path=self.path,
                           reset_at=reset)
        state = failover.read_lane_state(self.path)
        self.assertEqual(self.status("claude-direct", reset - timedelta(minutes=1), state),
                         "skipped:out_of_credit")
        self.assertEqual(self.status("claude-direct", reset, state), "available")

    def test_out_of_credit_without_reset_stays_skipped_until_cleared(self):
        failover.mark_lane("devin", "out_of_credit", NOW, path=self.path)
        far = NOW + timedelta(days=30)
        self.assertEqual(self.status("devin", far), "skipped:out_of_credit")
        failover.clear_lane("devin", path=self.path)
        self.assertEqual(self.status("devin", far), "available")
        self.assertNotIn("devin", failover.read_lane_state(self.path))

    def test_success_clears_the_mark(self):
        failover.mark_lane("opencode-free", "out_of_credit", NOW, path=self.path)
        failover.mark_lane("antigravity", "rate_limited", NOW, path=self.path)
        failover.clear_lane("opencode-free", path=self.path)
        failover.clear_lane("antigravity", path=self.path)
        self.assertEqual(failover.read_lane_state(self.path), {})
        self.assertEqual(self.status("opencode-free"), "available")
        self.assertEqual(self.status("antigravity"), "available")

    # Damaged state file ----------------------------------------------------

    def test_damaged_state_file_allows_local_lanes_only(self):
        self.path.write_text("not json{{", encoding="utf-8")
        self.assertIsNone(failover.read_lane_state(self.path))
        self.assertEqual(self.status("opencode-free", state=None), "unknown")
        self.assertTrue(failover.lane_skip("opencode-free", NOW, None, SHIPPED))
        self.assertEqual(self.status("basalt-direct", state=None), "available")
        self.assertFalse(failover.lane_skip("basalt-direct", NOW, None, SHIPPED))
        # a walk on a damaged file ends straight on the local finish lane
        lane, why, _ = failover.suggest_lane({"role": "worker", "privacy": "public"},
                                          "backend_overloaded", [{"provider": "basalt"}, {"provider": "basalt"}], SHIPPED,
                                          lane_state=failover.read_lane_state(self.path),
                                          now=NOW)
        self.assertEqual(lane, "basalt-direct")
        self.assertIn("finish locally", why)

    def test_damaged_file_blocks_mark_and_clear_without_touching_bytes(self):
        self.path.write_text("damaged{{", encoding="utf-8")
        before = self.path.read_bytes()
        for call in (lambda: failover.mark_lane("devin", "out_of_credit", NOW, path=self.path),
                     lambda: failover.clear_lane("devin", path=self.path)):
            with self.assertRaises(ValueError):
                call()
        self.assertEqual(self.path.read_bytes(), before)  # marks are never lost

    def test_wrong_shape_and_malformed_entries_are_unknown_never_available(self):
        self.path.write_text("[1, 2]", encoding="utf-8")
        self.assertIsNone(failover.read_lane_state(self.path))
        bad = {"opencode-free": "oops",
               "claude-direct": {"reason": "weird"},
               "antigravity": {"reason": "rate_limited", "markedAt": "nope"}}
        for lane_id, entry in bad.items():
            with self.subTest(lane_id=lane_id):
                self.assertEqual(self.status(lane_id, state={lane_id: entry}), "unknown")
        # unparseable markedAt: malformed entry, unknown, never available
        self.assertEqual(self.status("antigravity",
                                     state={"antigravity": {"reason": "rate_limited",
                                                            "markedAt": "nope"}}),
                         "unknown")

    # No secrets -------------------------------------------------------------

    def test_state_file_stores_no_account_names_keys_or_tokens(self):
        for lane_id in SHIPPED["lanes"]:
            failover.mark_lane(lane_id, "out_of_credit", NOW, path=self.path,
                               reset_at=NOW + timedelta(hours=1))
        text = self.path.read_text(encoding="utf-8")
        data = json.loads(text)
        self.assertEqual(set(data), set(SHIPPED["lanes"]))
        for entry in data.values():
            self.assertTrue(set(entry) <= {"reason", "markedAt", "resetAt"})
            self.assertEqual(entry["reason"], "out_of_credit")
        for forbidden in ("MOONSHOT_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY",
                          "GEMINI_API_KEY", "moonshot", "@", "sk-", "ghp_",
                          "AKIA", "Bearer"):
            self.assertNotIn(forbidden, text, forbidden)
        lowered = text.lower()
        for word in ("key", "token", "secret", "password"):
            self.assertNotIn(word, lowered, word)

    # File hygiene -----------------------------------------------------------

    def test_state_file_is_mode_600_written_without_temp_leftovers(self):
        failover.mark_lane("devin", "out_of_credit", NOW, path=self.path)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertEqual([p.name for p in self.dir.iterdir()], ["lane-state.json"])
        json.loads(self.path.read_text(encoding="utf-8"))  # parses after the write

    def test_existing_folder_keeps_its_permissions(self):
        folder = self.dir / "folder"
        folder.mkdir()
        folder.chmod(0o755)
        failover.mark_lane("devin", "out_of_credit", NOW, path=folder / "lane-state.json")
        self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o755)

    def test_failover_module_has_no_broad_except_handler(self):
        tree = ast.parse((ROOT / "supervisor" / "failover.py").read_text(encoding="utf-8"))
        handlers = [node for node in ast.walk(tree) if isinstance(node, ast.ExceptHandler)]
        for node in handlers:
            self.assertIsNotNone(node.type, "a bare except is not allowed")
            if isinstance(node.type, ast.Name):
                names = [node.type.id]
            elif isinstance(node.type, ast.Tuple):
                names = [elt.id for elt in node.type.elts if isinstance(elt, ast.Name)]
            else:
                names = []
            self.assertFalse({"Exception", "BaseException"} & set(names),
                             f"broad except handler at line {node.lineno}")

    def test_lane_state_path_default_and_pi_log_dir_override(self):
        with mock.patch.dict(os.environ):
            os.environ.pop("PI_LOG_DIR", None)
            self.assertEqual(failover.lane_state_path(),
                             Path.home() / "pi-logs" / "lane-state.json")
        with mock.patch.dict(os.environ, {"PI_LOG_DIR": str(self.dir)}):
            self.assertEqual(failover.lane_state_path(), self.path)
            failover.mark_lane("devin", "rate_limited", NOW)  # uses the override
            self.assertTrue(self.path.exists())
            self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)


if __name__ == "__main__":
    unittest.main()
