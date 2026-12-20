import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from benchmarks.basalt import client, harness, strata
from scripts import backend_profile as backend
from scripts import strata_trial as trial
from wsl import pi_local


class StrataTrialTest(unittest.TestCase):
    def test_every_artifact_and_exact_shard_set_required(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp).resolve()
            pin = strata.pin()
            self.assertEqual(pin["quantization"], "IQ3_XXS")
            paths = []
            for entry in pin["artifacts"]:
                path = folder / entry["file"]
                path.parent.mkdir(exist_ok=True)
                path.write_bytes(path.name.encode())
                entry["sha256"] = hashlib.sha256(path.name.encode()).hexdigest()
                paths.append(path)
            self.assertEqual(trial.verified_artifacts(folder, pin), paths)
            paths[-1].unlink()
            with self.assertRaisesRegex(backend.SwitchError, "missing"):
                trial.verified_artifacts(folder, pin)
            paths[-1].write_bytes(b"tampered")
            with self.assertRaisesRegex(backend.SwitchError, "SHA-256 mismatch"):
                trial.verified_artifacts(folder, pin)
            paths[-1].write_bytes(paths[-1].name.encode())
            (paths[-1].parent / "unexpected.gguf").touch()
            with self.assertRaisesRegex(backend.SwitchError, "only the pinned"):
                trial.verified_artifacts(folder, pin)

    def controller(self):
        io = Mock(pin=strata.pin())
        state = {name: [] for name in backend.PORTS}
        state["basalt"] = [1]
        io.snapshot.side_effect = lambda: dict(state)
        io.stop.side_effect = lambda name, _: state.update({name: []})
        io.wait.side_effect = lambda label, check: backend.require(check(), label)
        io.start_trial.side_effect = lambda: state.update(strata=[2])
        io.listening.side_effect = lambda name: bool(state[name])
        return io

    def test_wrong_model_rolls_back_after_strata_stops(self):
        io = self.controller()
        io.http.return_value = {"data": [{"id": "q2_0"}]}
        with patch.object(backend, "switch_to") as switch:
            switch.side_effect = lambda *_: self.assertFalse(io.snapshot()["strata"])
            with self.assertRaisesRegex(backend.SwitchError, "pinned Strata model"):
                trial.run_trial(io)
        switch.assert_called_once_with(io, "ollama")
        self.assertEqual([call.args[0] for call in io.stop.call_args_list], ["basalt", "strata"])
        io.monitor.assert_not_called()

    def test_only_strata_is_started_and_operator_stop_restores(self):
        io = self.controller()
        io.http.side_effect = [{"data": [{"id": io.pin["model"]}]},
                               {"choices": [{"message": {"content": "OK"}}]}]
        io.monitor.side_effect = KeyboardInterrupt
        with patch.object(backend, "switch_to") as switch:
            trial.run_trial(io)
        self.assertEqual(io.http.call_args_list[0].args, ("strata", "/v1/models"))
        self.assertFalse(any(io.snapshot().values()))
        switch.assert_called_once_with(io, "ollama")

    def test_integrity_refusal_leaves_the_current_engine_intact(self):
        io = self.controller()
        io.prepare.side_effect = backend.SwitchError("invalid hash")
        with self.assertRaisesRegex(backend.SwitchError, "invalid hash"):
            trial.run_trial(io)
        self.assertEqual(io.snapshot()["basalt"], [1])
        io.stop.assert_not_called()
        io.start_trial.assert_not_called()

    def test_admit_reads_pinned_cli_plan_envelope(self):
        io = object.__new__(trial.TrialWindows)
        io.launch_args = ("launch",)
        io.sample = Mock(return_value={"ram_free_mib": 42 * 1024, "vram_free_mib": 10240,
                                       "disk_free_bytes": 20 * trial.GIB})
        io.record = Mock()
        plan = {"download": {"gb": 0, "parts": [], "engine_usable": True}}
        io.cli = Mock(return_value=json.dumps({"schema_version": 1, "ok": True, "plan": plan}))

        io.admit()

        io.cli.assert_called_once_with("launch", "--plan", "--output", "json")
        io.record.assert_called_with("launch_plan", plan=plan)
        plan["download"]["parts"] = ["model"]
        io.cli.return_value = json.dumps({"schema_version": 1, "ok": True, "plan": plan})
        with self.assertRaisesRegex(backend.SwitchError, "without downloading"):
            io.admit()

    def test_listener_must_be_loopback_and_owned(self):
        io = object.__new__(backend.Windows)
        io.strata_runtime = Path("/trial/runtime")
        data = {"processes": [{"Name": "python.exe", "ExecutablePath": "/trial/runtime/python.exe",
                               "ProcessId": 42, "CommandLine": ""}],
                "listeners": [{"LocalPort": 8081, "LocalAddress": "127.0.0.1", "OwningProcess": 42}]}
        with patch.object(backend, "command", side_effect=lambda _: json.dumps(data)):
            self.assertTrue(io.listening("strata"))
            data["listeners"][0]["LocalAddress"] = "0.0.0.0"
            with self.assertRaisesRegex(backend.SwitchError, "unsafe"):
                io.snapshot()
            self.assertEqual(io.scan(check_listeners=False)[0]["strata"], [42])
            data["listeners"][0]["LocalAddress"] = "127.0.0.1"
            io.strata_runtime = None
            io.whisper_scripts = []
            with self.assertRaisesRegex(backend.SwitchError, "unrecognized listener"):
                io.snapshot()

    def test_free_mode_checks_model_before_launch_and_locks_one_pane(self):
        port, model = pi_local.target("strata")
        provider = pi_local.select_model("strata")["providers"]["strata"]
        self.assertEqual((port, provider["models"][0]["id"]), (8081, model))
        response = Mock(status=200)
        conn = Mock()
        conn.getresponse.return_value = response
        response.read.return_value = json.dumps({"data": [{"id": model}]}).encode()
        with tempfile.TemporaryDirectory() as tmp, patch.object(Path, "home", return_value=Path(tmp)), \
                patch.object(pi_local.http.client, "HTTPConnection", return_value=conn) as http, \
                patch.object(pi_local, "launch", return_value=0) as launch:
            self.assertEqual(pi_local.launch_strata("reviewer", True), 0)
            launch.assert_called_once_with("strata", True)
            http.assert_called_once_with("127.0.0.1", 8081, timeout=5)
            with (Path(tmp) / ".pi-legion-strata-pane.lock").open("a") as lock:
                pi_local.fcntl.flock(lock, pi_local.fcntl.LOCK_EX)
                with self.assertRaisesRegex(ValueError, "already open"):
                    pi_local.launch_strata("lead", False)
            response.read.return_value = b'{"data":[{"id":"q2_0"}]}'
            with self.assertRaisesRegex(ValueError, "only the pinned model"):
                pi_local.launch_strata("lead", False)
            self.assertEqual(launch.call_count, 1)


class StrataBenchmarkTest(unittest.TestCase):
    def test_health_gets_only_pinned_model_without_following_redirect(self):
        model = strata.pin()["model"]
        conn = Mock()
        response = conn.getresponse.return_value
        response.status = 200
        response.read.return_value = json.dumps({"data": [{"id": model}]}).encode()
        with patch.object(client.http.client, "HTTPConnection", return_value=conn):
            url = "http://127.0.0.1:8081/v1"
            self.assertTrue(client.check_endpoint_health(url, "strata", expected_model=model)["ok"])
            response.read.return_value = b'{"data":[{"id":"q2_0"}]}'
            self.assertFalse(client.check_endpoint_health(url, "strata", expected_model=model)["ok"])
            response.status = 302
            self.assertFalse(client.check_endpoint_health(url, "strata", expected_model=model)["ok"])
        self.assertEqual([call.args for call in conn.request.call_args_list], [("GET", "/v1/models")] * 3)

    def test_runner_refuses_unpinned_or_unhealthy_trial_before_inference(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(harness, "check_endpoint_health") as health, \
                patch.object(harness, "run_corpus_benchmark") as corpus:
            options = {"out_dir": Path(tmp)}
            with self.assertRaisesRegex(ValueError, "requires --strata-trial"):
                harness.run_profile_benchmark(strata.PROFILE, **options)
            with self.assertRaisesRegex(ValueError, "does not allow target overrides"):
                harness.run_profile_benchmark(strata.PROFILE, strata_trial=True, model="other", **options)
            health.assert_not_called()
            health.return_value = {"ok": False, "url": "http://127.0.0.1:8081/v1/models"}
            with self.assertRaisesRegex(ValueError, "health probe failed"):
                harness.run_profile_benchmark(strata.PROFILE, strata_trial=True, **options)
            corpus.assert_not_called()

    def hard_tasks(self, passing):
        answers = [json.dumps(expected if index < passing else {})
                   for index, (_, expected) in enumerate(strata.HARD_TASKS.values()) for _ in range(3)]
        with patch.object(strata, "stream_chat_completion", side_effect=[
                SimpleNamespace(ok=True, content=answer, total_ms=100) for answer in answers]) as stream:
            result = strata.run_hard_tasks("http://127.0.0.1:8081/v1", "test", "local")
            self.assertEqual(stream.call_count, 12)
            self.assertTrue(all(call.kwargs["temperature"] == 0 for call in stream.call_args_list))
        return result

    def test_prompt8_gate_and_hard_gain_are_both_required_with_no_auto_adoption(self):
        pin = strata.pin()
        targets = {}
        for key in (strata.PROFILE, strata.BASELINE, "basalt-drafter-off", *strata.OLLAMA):
            candidate = key == strata.PROFILE
            targets[key] = {
                "profile_id": key, "corpus_id": harness.load_corpus()["corpus_id"], "machine": "mock",
                "health": {"ok": True},
                "corpus_summary": {"effective_tok_s_median": 30 if candidate else 10,
                                   "prompt_count": 10, "runs_per_prompt": 3, "total_runs": 30, "failed_runs": 0},
                "tool_suite": {"total": 100, "valid": 100, "silent_arg_corruption": 0},
                "patch_suite": {"total": 1, "passed": 1, "per_prompt": {"a": True}},
                "context_sweep": {"status": "completed", "results": [
                    {"target_tokens": n} for n in (8192, 32768, 65536, 131072)]},
                "thermal_soak": {"status": "completed", "target_duration_sec": 900, "actual_duration_sec": 901,
                                 "requests_completed": 20, "temp_max_c": 50},
            }
        targets[strata.PROFILE].update(backend="strata", model=pin["model"], strata_pin=pin,
                                      base_url="http://127.0.0.1:8081/v1", hard_tasks=self.hard_tasks(3))
        targets[strata.BASELINE].update(backend="basalt", model="qwen4", drafter="on", hard_tasks=self.hard_tasks(2))
        with tempfile.TemporaryDirectory() as tmp:
            evidence = Path(tmp)

            def report():
                for key, data in targets.items():
                    (evidence / f"{key}.json").write_text(json.dumps(data))
                return harness.generate_report_from_dir(evidence, strata_trial=True)

            verdict, markdown = report()
            self.assertEqual(verdict["verdict"], "ELIGIBLE")
            self.assertIn("ELIGIBLE is not adoption", markdown)
            targets[strata.PROFILE]["tool_suite"]["valid"] = 94
            self.assertEqual(report()[0]["verdict"], "REJECT")
            targets[strata.PROFILE]["tool_suite"]["valid"] = 100
            targets[strata.PROFILE]["hard_tasks"] = targets[strata.BASELINE]["hard_tasks"]
            self.assertEqual(report()[0]["verdict"], "REJECT")
            targets[strata.PROFILE].pop("hard_tasks")
            self.assertEqual(report()[0]["verdict"], "INCOMPLETE")
