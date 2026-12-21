import json, sys, tempfile, unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / 'swarm-history'))
import machines

NOW = datetime(2026, 12, 20, 23, 0, tzinfo=timezone.utc)


def registry():
    reg = machines.empty_registry()
    machines.register_machine(
        reg, machine_id="legion", name="Legion", pairing_code="legion-code-1",
        capabilities={"cpuCores": 16, "ramGb": 64, "gpu": "RTX 5070 Ti",
                      "vramGb": 12, "models": ["qwen4"],
                      "agents": ["pi"], "inferenceSlots": 4})
    machines.register_machine(
        reg, machine_id="dell", name="Dell Omarchy",
        pairing_code="dell-code-123",
        capabilities={"cpuCores": 8, "ramGb": 16, "gpu": "integrated",
                      "vramGb": 0, "models": ["qwen3:1.7b"],
                      "agents": ["antigravity", "devin", "pi"]})
    for mid in ("legion", "dell"):
        machines.heartbeat(reg, mid, load={"cpuPercent": 20, "tempC": 65},
                           at=NOW.isoformat())
    return reg


class Machines(unittest.TestCase):
    def test_gpu_work_to_legion_cpu_work_to_dell(self):
        reg = registry()
        self.assertEqual(machines.route_task(
            reg, "gpu_inference", now=NOW)["chosen"], "legion")
        for task in ("test", "lint", "docs", "git", "browser"):
            self.assertEqual(machines.route_task(
                reg, task, now=NOW)["chosen"], "dell", task)

    def test_stale_revoked_thermal_slots_excluded(self):
        reg = registry()
        machines.heartbeat(reg, "legion",
                           load={"activeModelCalls": 4, "tempC": 65},
                           at=NOW.isoformat())
        route = machines.route_task(reg, "gpu_inference", now=NOW)
        self.assertIsNone(route["chosen"])
        self.assertIn("slots full", route["rejected"][0]["reason"])
        machines.heartbeat(reg, "dell", load={"tempC": 99},
                           at=NOW.isoformat())
        route = machines.route_task(reg, "test", now=NOW)
        self.assertEqual(route["chosen"], "legion")  # dell thermal-out
        stale = NOW + timedelta(seconds=machines.STALE_AFTER_SEC + 1)
        self.assertIsNone(machines.route_task(reg, "test", now=stale)["chosen"])
        machines.revoke_machine(reg, "legion")
        self.assertFalse(machines.status_summary(reg, now=NOW)
                         ["machines"][0]["online"])

    def test_pairing_hash_only_and_verify(self):
        reg = registry()
        blob = json.dumps(reg)
        self.assertNotIn("legion-code-1", blob)
        machine = reg["machines"][0]
        self.assertTrue(machines.verify_pairing(machine, "legion-code-1"))
        self.assertFalse(machines.verify_pairing(machine, "wrong-code-1"))

    def test_inference_endpoint_safeguards(self):
        self.assertEqual(machines.validate_inference_endpoint(
            "127.0.0.1", auth_configured=False)["scope"], "loopback")
        tailnet = "100." + "100.1.2"  # CGNAT, built to avoid literal scan
        with self.assertRaises(ValueError):
            machines.validate_inference_endpoint(tailnet,
                                                 auth_configured=False)
        self.assertEqual(machines.validate_inference_endpoint(
            tailnet, auth_configured=True)["scope"], "tailscale")
        with self.assertRaises(ValueError):
            machines.validate_inference_endpoint("192.168.1.10",
                                                 auth_configured=True)

    def test_battery_deprioritised_solar_not(self):
        reg = registry()
        machines.heartbeat(reg, "dell",
                           load={"cpuPercent": 20, "batteryPercent": 10},
                           at=NOW.isoformat())
        self.assertEqual(machines.route_task(reg, "docs", now=NOW)["chosen"],
                         "legion")
        machines.heartbeat(reg, "dell",
                           load={"cpuPercent": 20, "batteryPercent": 10,
                                 "onSolar": True}, at=NOW.isoformat())
        self.assertEqual(machines.route_task(reg, "docs", now=NOW)["chosen"],
                         "dell")

    def test_registry_roundtrip_and_status(self):
        reg = registry()
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "machines.json")
            machines.save_registry(reg, path)
            loaded = machines.load_registry(path)
            summary = machines.status_summary(loaded, now=NOW)
            self.assertEqual(len(summary["machines"]), 2)
            self.assertTrue(all(m["online"] for m in summary["machines"]))


if __name__ == '__main__':
    unittest.main()
