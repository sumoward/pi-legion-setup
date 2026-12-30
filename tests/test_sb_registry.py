"""SB-06: lane file and doctor (switchboard/CONTRACT.md)."""

import contextlib
import io
import json
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from switchboard import router
from switchboard.lanes import FakeTalkLane, FakeWorkLane, Health, Lane, LaneError
from switchboard.lanes import registry
from switchboard.lanes.registry import (
    LaneConfig,
    NotBuiltLane,
    RegistryError,
    doctor,
    load_config,
    load_lanes,
    main,
)

REPO = Path(__file__).resolve().parents[1]
SHIPPED = REPO / "config" / "switchboard-lanes.json"
MISSING = "switchboard.lanes.no_such_adapter_module"


def entry(**overrides):
    base = {
        "id": "fake1",
        "name": "Fake One",
        "adapter": "fake",
        "command": None,
        "url": None,
        "voice": "fake-one",
        "live": False,
        "cost_class": "free",
        "private_ok": False,
        "enabled": True,
    }
    base.update(overrides)
    return base


class RegistryTestCase(unittest.TestCase):
    def write_config(self, data):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "lanes.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def write_lanes(self, lanes, **top):
        return self.write_config({"version": 1, "lanes": lanes, **top})


class TestShippedLaneFile(RegistryTestCase):
    def test_every_contract_lane_in_router_order_only_pi_enabled(self):
        configs = load_config(SHIPPED)
        self.assertEqual([c.id for c in configs], list(router.LANES))
        self.assertEqual([c.id for c in configs if c.enabled], ["pi"])
        self.assertFalse(any(c.allow_paid for c in configs))

    def test_adapter_mapping_and_spoken_names(self):
        by_id = {c.id: c for c in load_config(SHIPPED)}
        for lane_id in ("claude", "gemini", "copilot", "opencode", "codex", "grok"):
            self.assertEqual(by_id[lane_id].adapter, "acp", lane_id)
        for lane_id in ("tokenator", "antigravity"):
            self.assertEqual(by_id[lane_id].adapter, "blackboard", lane_id)
        self.assertEqual(by_id["paul"].adapter, "devin")
        self.assertEqual(by_id["pi"].adapter, "pi_queue")
        self.assertEqual(by_id["qwen"].adapter, "local_chat")
        self.assertEqual(by_id["codex"].name, "ChatGPT")
        self.assertEqual(by_id["codex"].spoken_name, "ChatGPT")

    def test_grok_command_and_entry_fields(self):
        raw = json.loads(SHIPPED.read_text(encoding="utf-8"))
        self.assertFalse(raw["allow_paid"])
        for lane in raw["lanes"]:
            for key in ("id", "name", "adapter", "command", "url", "voice",
                        "live", "cost_class", "private_ok", "enabled"):
                self.assertIn(key, lane, lane.get("id"))
        grok = next(lane for lane in raw["lanes"] if lane["id"] == "grok")
        self.assertEqual(grok["command"], "grok agent stdio")
        by_id = {c.id: c for c in load_config(SHIPPED)}
        self.assertEqual(by_id["grok"].command, ("grok", "agent", "stdio"))
        # Private text only to the two local lanes.
        self.assertEqual(
            [c.id for c in by_id.values() if c.private_ok], ["pi", "qwen"]
        )

    def test_doctor_on_shipped_file_one_line_per_lane(self):
        lines = doctor(SHIPPED, timeout=2)
        self.assertEqual(len(lines), len(router.LANES))
        for line, lane_id in zip(lines, router.LANES):
            self.assertTrue(line.startswith(f"{lane_id} ("), line)
            self.assertNotIn("\n", line)
        self.assertIn("codex (ChatGPT):", lines[router.LANES.index("codex")])

    def test_load_lanes_on_shipped_file_only_pi(self):
        lanes = load_lanes(SHIPPED)
        self.assertEqual(list(lanes), ["pi"])
        self.assertEqual(lanes["pi"].name, "Pi")
        self.assertFalse(lanes["pi"].live)
        self.assertTrue(lanes["pi"].private_ok)


class TestValidation(RegistryTestCase):
    def test_unknown_adapter_refused_naming_entry(self):
        path = self.write_lanes([entry(id="claude", name="Claude", adapter="acpx")])
        with self.assertRaises(RegistryError) as caught:
            load_config(path)
        message = str(caught.exception)
        self.assertIn("claude", message)
        self.assertIn("Claude", message)
        self.assertIn("acpx", message)

    def test_duplicate_id_refused_naming_entry(self):
        path = self.write_lanes([
            entry(id="pi", name="Pi"),
            entry(id="pi", name="Pie"),
        ])
        with self.assertRaises(RegistryError) as caught:
            load_config(path)
        self.assertIn("duplicate", str(caught.exception))
        self.assertIn("pi", str(caught.exception))

    def test_duplicate_spoken_name_refused_naming_entry(self):
        path = self.write_lanes([
            entry(id="one", name="Claude"),
            entry(id="two", name="claude"),
        ])
        with self.assertRaises(RegistryError) as caught:
            load_config(path)
        message = str(caught.exception)
        self.assertIn("duplicate spoken name", message)
        self.assertIn("two", message)

    def test_bad_fields_refused_naming_entry(self):
        bad = [
            entry(cost_class="cheap"),
            entry(enabled="yes"),
            entry(live=1),
            entry(private_ok="no"),
            entry(command=["ok", 3]),
            entry(command=""),
            entry(id="Not An Id"),
            entry(name=""),
            entry(voice=""),
        ]
        for lane in bad:
            with self.subTest(lane=lane):
                with self.assertRaises(RegistryError):
                    load_config(self.write_lanes([lane]))

    def test_missing_file_and_bad_json_are_registry_errors(self):
        with self.assertRaises(RegistryError):
            load_config(REPO / "config" / "no-such-lanes.json")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "lanes.json"
        path.write_text("{not json", encoding="utf-8")
        with self.assertRaises(RegistryError):
            load_config(path)

    def test_aliases_and_bare_list_and_defaults(self):
        path = self.write_config([
            {"id": "codex", "spoken_name": "ChatGPT", "adapter": "fake",
             "cost": "included", "enabled": True},
        ])
        (config,) = load_config(path)
        self.assertEqual(config.name, "ChatGPT")
        self.assertEqual(config.cost_class, "included")
        self.assertEqual(config.voice, "codex")
        self.assertFalse(config.live)
        self.assertFalse(config.private_ok)
        self.assertIsNone(config.command)

    def test_command_string_and_list_forms(self):
        path = self.write_lanes([
            entry(id="a", name="A", command='grok agent "two words"'),
            entry(id="b", name="B", command=["opencode", "acp"]),
        ])
        a, b = load_config(path)
        self.assertEqual(a.command, ("grok", "agent", "two words"))
        self.assertEqual(b.command, ("opencode", "acp"))


class TestBuildingLanes(RegistryTestCase):
    def test_fake_work_and_talk_lanes_built_with_metadata(self):
        path = self.write_lanes([
            entry(id="work", name="Work", command="run --fast", voice="work-voice"),
            entry(id="talk", name="Talk", live=True, url="http://127.0.0.1:9/v1"),
        ])
        lanes = load_lanes(path)
        self.assertIsInstance(lanes["work"], FakeWorkLane)
        self.assertIsInstance(lanes["talk"], FakeTalkLane)
        self.assertEqual(lanes["work"].command, ["run", "--fast"])
        self.assertEqual(lanes["work"].voice, "work-voice")
        self.assertEqual(lanes["talk"].url, "http://127.0.0.1:9/v1")
        external = lanes["work"].dispatch({"client_id": "c1", "title": "t"})
        self.assertEqual(lanes["work"].poll(external)[-1].kind, "completion")

    def test_disabled_lane_not_built_or_imported(self):
        path = self.write_lanes([entry(enabled=False)])
        with mock.patch.object(
            registry, "_build_lane", side_effect=AssertionError("built a disabled lane")
        ):
            self.assertEqual(load_lanes(path), {})
            self.assertEqual(doctor(path), ["fake1 (Fake One): off - disabled"])

    def test_missing_module_is_not_built_yet_not_a_crash(self):
        path = self.write_lanes([
            entry(id="claude", name="Claude", adapter="acp", live=True),
            entry(id="gemini", name="Gemini", adapter="acp", enabled=False),
        ])
        with mock.patch.dict(registry.ADAPTERS, {"acp": MISSING}):
            lanes = load_lanes(path)
            lines = doctor(path)
        self.assertIsInstance(lanes["claude"], NotBuiltLane)
        self.assertNotIn("gemini", lanes)
        self.assertEqual(lanes["claude"].health(), Health(False, "not built yet"))
        with self.assertRaises(LaneError) as caught:
            lanes["claude"].dispatch({"client_id": "c1"})
        self.assertIn("not built yet", str(caught.exception))
        self.assertEqual(lanes["claude"].poll("x")[0].kind, "unknown")
        self.assertEqual(lines, [
            "claude (Claude): not built yet",
            "gemini (Gemini): not built yet",
        ])

    def test_adapter_class_discovery_and_declared_kwargs(self):
        seen = {}

        class CustomLane(Lane):
            def __init__(self, id, name, *, command=None, target=None, config=None,
                         **lane_kwargs):
                super().__init__(id, name, **lane_kwargs)
                seen.update(command=command, target=target, config=config)

        module = types.ModuleType("custom_adapter")
        module.CustomLane = CustomLane
        CustomLane.__module__ = "custom_adapter"
        config = LaneConfig(
            id="tokenator", name="Tokenator", adapter="blackboard",
            command=("run",), extra={"target": "Tokenator"},
            raw={"id": "tokenator", "target": "Tokenator"}, enabled=True,
        )
        lane = registry._construct(registry._adapter_class(module, config), config)
        self.assertIsInstance(lane, CustomLane)
        self.assertEqual(seen["command"], ["run"])
        self.assertEqual(seen["target"], "Tokenator")
        self.assertEqual(seen["config"]["target"], "Tokenator")

    def test_var_keyword_config_is_not_fed_the_whole_entry(self):
        # Adapters like pi_queue take **config and refuse unknown keys;
        # the **config parameter itself must not receive the entry.
        class StrictLane(Lane):
            def __init__(self, id, name, *, command=None, live=False,
                         cost_class="free", private_ok=False,
                         allow_paid=False, **config):
                if config:
                    raise TypeError(f"unexpected config keys: {sorted(config)}")
                super().__init__(id, name, live=live, cost_class=cost_class,
                                 private_ok=private_ok, allow_paid=allow_paid)
                self.argv = command

        config = LaneConfig(
            id="pi", name="Pi", adapter="pi_queue",
            command=("python3", "supervisor/pi_supervisor.py"),
            voice="pi", private_ok=True, enabled=True,
            raw={"id": "pi", "adapter": "pi_queue", "voice": "pi"},
        )
        lane = registry._construct(StrictLane, config)
        self.assertEqual(lane.argv, ["python3", "supervisor/pi_supervisor.py"])


class TestPaidLanes(RegistryTestCase):
    def test_paid_lane_off_unless_allow_paid(self):
        path = self.write_lanes([entry(cost_class="paid")])
        self.assertEqual(load_lanes(path), {})
        self.assertEqual(
            doctor(path),
            ["fake1 (Fake One): off - paid lane and allow_paid is not set"],
        )

    def test_paid_lane_runs_with_entry_allow_paid(self):
        path = self.write_lanes([entry(cost_class="paid", allow_paid=True)])
        lanes = load_lanes(path)
        self.assertTrue(lanes["fake1"].allow_paid)
        self.assertTrue(lanes["fake1"].health().ok)
        self.assertTrue(doctor(path)[0].startswith("fake1 (Fake One): ok"))

    def test_paid_lane_runs_with_file_allow_paid_entry_can_opt_out(self):
        path = self.write_lanes([entry(cost_class="paid")], allow_paid=True)
        self.assertIn("fake1", load_lanes(path))
        path = self.write_lanes(
            [entry(cost_class="paid", allow_paid=False)], allow_paid=True
        )
        self.assertEqual(load_lanes(path), {})


class HangingLane(Lane):
    def _check_health(self):
        time.sleep(30)
        return Health(True, "eventually")


class TestDoctor(RegistryTestCase):
    def test_doctor_finishes_fast_even_if_a_lane_hangs(self):
        path = self.write_lanes([
            entry(id="hang", name="Hang"),
            entry(id="fine", name="Fine"),
        ])
        lanes = {
            "hang": HangingLane(id="hang", name="Hang"),
            "fine": FakeWorkLane(id="fine", name="Fine"),
        }
        started = time.monotonic()
        lines = doctor(path, timeout=0.2, lanes=lanes)
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 2.0)
        self.assertEqual(lines[0], "hang (Hang): unavailable - health check timed out")
        self.assertTrue(lines[1].startswith("fine (Fine): ok"), lines)

    def test_doctor_reports_unhealthy_lane_on_one_line(self):
        path = self.write_lanes([entry()])
        lane = FakeWorkLane(id="fake1", name="Fake One", healthy=False,
                            health_detail="engine\ndown")
        self.assertEqual(
            doctor(path, lanes={"fake1": lane}),
            ["fake1 (Fake One): unavailable - engine down"],
        )

    def test_cli_doctor_prints_one_line_per_lane(self):
        path = self.write_lanes([
            entry(),
            entry(id="off", name="Off", enabled=False),
        ])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main(["doctor", "--config", str(path)])
        self.assertEqual(code, 0)
        lines = out.getvalue().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[0].startswith("fake1 (Fake One): ok"), lines)
        self.assertEqual(lines[1], "off (Off): off - disabled")

    def test_cli_rejects_bad_usage_and_bad_config(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(main([]), 2)
            self.assertEqual(main(["doctor", "--nope"]), 2)
            bad = self.write_lanes([entry(adapter="nope")])
            self.assertEqual(main(["doctor", "--config", str(bad)]), 2)
        self.assertIn("fake1", err.getvalue())


if __name__ == "__main__":
    unittest.main()
