import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "swarm-history"))
import machines
import peer_link


def _seed_registry(path, *, include_dell=True, revoke_dell=False):
    reg = machines.empty_registry()
    machines.register_machine(
        reg,
        machine_id="legion",
        name="Legion",
        pairing_code="legion-code-1234",
        capabilities={
            "cpuCores": 16,
            "ramGb": 64,
            "gpu": "RTX 5070 Ti",
            "vramGb": 12,
            "models": ["qwen3.5:9b"],
            "agents": ["pi"],
            "inferenceSlots": 4,
        },
    )
    if include_dell:
        machines.register_machine(
            reg,
            machine_id="dell",
            name="Dell Omarchy",
            pairing_code="dell-code-5678",
            capabilities={
                "cpuCores": 8,
                "ramGb": 16,
                "gpu": "integrated",
                "vramGb": 0,
                "models": ["qwen3:1.7b"],
                "agents": ["pi"],
            },
        )
        if revoke_dell:
            machines.revoke_machine(reg, "dell")
    machines.save_registry(reg, path)


class TestPeerLink(unittest.TestCase):
    def test_dell_offline_is_quiet_noop(self):
        with tempfile.TemporaryDirectory() as tmp:
            reg_path = Path(tmp) / "machines.json"
            peers_path = Path(tmp) / "peers.json"
            state_path = Path(tmp) / "peer-link.json"
            snapshot = peer_link.run_probe(
                registry_path=reg_path,
                peers_config=peers_path,
                state_path=state_path,
                local_load_fn=lambda: {"cpuPercent": 12.0, "ramPercent": 30.0},
                tcp_probe=lambda host, port, timeout: False,
            )
            self.assertFalse(reg_path.exists())
            self.assertTrue(state_path.is_file())
            self.assertEqual(len(snapshot["peers"]), 1)
            dell = snapshot["peers"][0]
            self.assertEqual(dell["id"], "dell")
            self.assertFalse(dell["online"])
            self.assertFalse(dell["tcpReachable"])
            self.assertEqual(dell["reason"], "unreachable")

    def test_dell_online_records_heartbeats_and_routes(self):
        with tempfile.TemporaryDirectory() as tmp:
            reg_path = Path(tmp) / "machines.json"
            peers_path = Path(tmp) / "peers.json"
            state_path = Path(tmp) / "peer-link.json"
            _seed_registry(reg_path, include_dell=True)

            snapshot = peer_link.run_probe(
                registry_path=reg_path,
                peers_config=peers_path,
                state_path=state_path,
                local_load_fn=lambda: {"cpuPercent": 15.0, "gpuPercent": 5.0, "tempC": 55.0},
                tcp_probe=lambda host, port, timeout: True,
                ssh_probe=lambda host, user, port, timeout: (
                    {"cpuPercent": 10.0, "ramPercent": 25.0, "tempC": 52.0},
                    "ok",
                ),
            )
            self.assertTrue(snapshot["local"]["heartbeatRecorded"])
            dell = snapshot["peers"][0]
            self.assertTrue(dell["online"])
            self.assertTrue(dell["heartbeatRecorded"])
            self.assertEqual(dell["reason"], "ok")

            status = peer_link.read_status(registry_path=reg_path, state_path=state_path)
            self.assertEqual(status["routing"]["gpu_inference"], "legion")
            self.assertEqual(status["routing"]["test"], "dell")

    def test_unregistered_dell_never_auto_joins(self):
        with tempfile.TemporaryDirectory() as tmp:
            reg_path = Path(tmp) / "machines.json"
            peers_path = Path(tmp) / "peers.json"
            state_path = Path(tmp) / "peer-link.json"
            _seed_registry(reg_path, include_dell=False)

            snapshot = peer_link.run_probe(
                registry_path=reg_path,
                peers_config=peers_path,
                state_path=state_path,
                local_load_fn=lambda: {"cpuPercent": 10.0},
                tcp_probe=lambda host, port, timeout: True,
                ssh_probe=lambda host, user, port, timeout: ({"cpuPercent": 5.0}, "ok"),
            )
            dell = snapshot["peers"][0]
            self.assertFalse(dell["registered"])
            self.assertFalse(dell["heartbeatRecorded"])
            self.assertEqual(dell["reason"], "unregistered")
            loaded = machines.load_registry(reg_path)
            self.assertEqual([m["id"] for m in loaded["machines"]], ["legion"])

    def test_revoked_dell_cannot_heartbeat(self):
        with tempfile.TemporaryDirectory() as tmp:
            reg_path = Path(tmp) / "machines.json"
            peers_path = Path(tmp) / "peers.json"
            state_path = Path(tmp) / "peer-link.json"
            _seed_registry(reg_path, include_dell=True, revoke_dell=True)

            snapshot = peer_link.run_probe(
                registry_path=reg_path,
                peers_config=peers_path,
                state_path=state_path,
                local_load_fn=lambda: {"cpuPercent": 10.0},
                tcp_probe=lambda host, port, timeout: True,
                ssh_probe=lambda host, user, port, timeout: ({"cpuPercent": 5.0}, "ok"),
            )
            dell = snapshot["peers"][0]
            self.assertFalse(dell["online"])
            self.assertFalse(dell["heartbeatRecorded"])
            self.assertEqual(dell["reason"], "revoked")

    def test_tcp_open_ssh_failed_reports_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp:
            reg_path = Path(tmp) / "machines.json"
            peers_path = Path(tmp) / "peers.json"
            state_path = Path(tmp) / "peer-link.json"
            snapshot = peer_link.run_probe(
                registry_path=reg_path,
                peers_config=peers_path,
                state_path=state_path,
                local_load_fn=lambda: {"cpuPercent": 10.0},
                tcp_probe=lambda host, port, timeout: True,
                ssh_probe=lambda host, user, port, timeout: (None, "ssh_failed"),
            )
            dell = snapshot["peers"][0]
            self.assertTrue(dell["tcpReachable"])
            self.assertFalse(dell["sshOk"])
            self.assertFalse(dell["online"])
            self.assertEqual(dell["reason"], "ssh_failed")

    def test_cli_init_peers_and_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            reg_path = str(Path(tmp) / "machines.json")
            peers_path = str(Path(tmp) / "peers.json")
            state_path = str(Path(tmp) / "peer-link.json")
            rc = peer_link.main([
                "--registry", reg_path,
                "--peers-config", peers_path,
                "--state", state_path,
                "init-peers", "--host", "omarchy-dell", "--user", "sumom",
            ])
            self.assertEqual(rc, 0)
            saved = json.loads(Path(peers_path).read_text())
            self.assertEqual(saved["peers"][0]["host"], "omarchy-dell")
            rc_status = peer_link.main([
                "--registry", reg_path,
                "--peers-config", peers_path,
                "--state", state_path,
                "status",
            ])
            self.assertEqual(rc_status, 0)

    def test_probe_preserves_existing_active_model_calls(self):
        with tempfile.TemporaryDirectory() as tmp:
            reg_path = Path(tmp) / "machines.json"
            peers_path = Path(tmp) / "peers.json"
            state_path = Path(tmp) / "peer-link.json"
            _seed_registry(reg_path, include_dell=True)
            reg = machines.load_registry(reg_path)
            machines.heartbeat(reg, "legion", load={
                "activeModelCalls": 4,
                "cpuPercent": 10,
                "cpuTempC": 99,
            })
            machines.save_registry(reg, reg_path)

            peer_link.run_probe(
                registry_path=reg_path,
                peers_config=peers_path,
                state_path=state_path,
                local_load_fn=lambda: {"cpuPercent": 20.0},
                tcp_probe=lambda host, port, timeout: False,
            )
            reloaded = machines.load_registry(reg_path)
            legion = [m for m in reloaded["machines"] if m["id"] == "legion"][0]
            self.assertEqual(legion["load"]["activeModelCalls"], 4)
            self.assertIsNone(legion["load"].get("cpuTempC"))
            self.assertIsNone(machines.route_task(reloaded, "gpu_inference")["chosen"])

    def test_deeply_nested_remote_json_does_not_abort_probe(self):
        from unittest import mock

        deep = "[" * 2000 + "]" * 2000
        fake_proc = mock.Mock(returncode=0, stdout=deep)
        with mock.patch.object(peer_link.subprocess, "run", return_value=fake_proc):
            load, reason = peer_link.ssh_collect_load("omarchy-dell", "sumom", 22, 2.0)
        self.assertIsNone(load)
        self.assertEqual(reason, "invalid_telemetry")


if __name__ == "__main__":
    unittest.main()
