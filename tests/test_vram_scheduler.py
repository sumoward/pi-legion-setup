import argparse
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from scripts import vram_observability as obs, vram_scheduler as vram


ROOT = Path(__file__).resolve().parents[1]


class MockIO(vram.SchedulerIO):
    def __init__(self, path, initial=None, free=12227, ram=32768):
        super().__init__(path)
        self.engines = dict(initial or ())
        self.operations = []
        self.free = free
        self.ram = ram

    def inventory(self):
        return self.engines.copy()

    def resources(self):
        return {"gpu": {"free_mib": self.free}, "ram_free_mib": self.ram}

    def load(self, engine, model, check_resources):
        self.operations.append(("load", engine, model))
        self.engines[engine] = model

    def unload(self, engine):
        self.operations.append(("unload", engine, self.engines.pop(engine, None)))


class SchedulerTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.log = self.folder / "events.jsonl"

    def events(self):
        return obs.read_records(self.log)

    def test_mode_definitions_and_opt_in(self):
        expected = {
            "A": ({"ollama": "qwen3.5:9b", "whisper": "large-v3-turbo"}, 8600, 4096),
            "B": ({"basalt": "qwen4"}, 10500, 4096),
            "C": ({"ollama": "qwen3.8:27b"}, 9000, 12288),
            "D": ({"strata": "qwen3.8-flash-next-iq3_xxs"}, 9500, 12288),
            "E": ({"whisper": "large-v3-turbo"}, 2000, 2048),
        }
        self.assertEqual(expected, {
            code: (dict(mode.engines), mode.min_free_vram_mib, mode.min_free_ram_mib)
            for code, mode in vram.MODES.items()
        })
        self.assertEqual(["D"], [code for code, mode in vram.MODES.items() if mode.opt_in])
        io = Mock(spec=vram.SchedulerIO)
        with self.assertRaisesRegex(vram.backend.SwitchError, "--allow-strata"):
            vram.switch_mode(io, "D")
        with self.assertRaisesRegex(vram.backend.SwitchError, "--allow-strata"):
            vram.Scheduler(io).submit("batch", "trial", "D", iter)
        self.assertEqual(io.mock_calls, [])
        pin = json.loads(vram.strata_trial.PIN.read_text(encoding="utf-8"))
        self.assertEqual(expected["D"][0]["strata"], pin["model"])

    def test_engine_transitions_unload_before_load(self):
        for old, new, removed, added in (
            ("A", "B", ["whisper", "ollama"], ["basalt"]),
            ("B", "A", ["basalt"], ["whisper", "ollama"]),
            ("B", "C", ["basalt"], ["ollama"]),
            ("C", "E", ["ollama"], ["whisper"]),
            ("A", "D", ["whisper", "ollama"], ["strata"]),
            ("A", "C", ["whisper", "ollama"], ["ollama"]),
            ("A", "E", ["ollama"], []),
            ("E", "A", [], ["ollama"]),
            ("B", "B", [], []),
        ):
            with self.subTest(old=old, new=new):
                io = MockIO(self.log, vram.MODES[old].engines)
                vram.switch_mode(io, new, allow_strata=new == "D")
                self.assertEqual([(action, engine) for action, engine, _ in io.operations],
                                 [("unload", engine) for engine in removed] +
                                 [("load", engine) for engine in added])
                self.assertEqual(io.inventory(), dict(vram.MODES[new].engines))

    def test_guard_reprobes_after_unload_and_refuses_vram_or_ram(self):
        for free, ram in ((8999, 12288), (9000, 12287)):
            with self.subTest(free=free, ram=ram):
                io = MockIO(self.log, vram.MODES["B"].engines, free=free, ram=ram)
                with self.assertRaises(vram.ContentionError):
                    vram.switch_mode(io, "C")
                self.assertEqual(io.operations, [("unload", "basalt", "qwen4")])
                before, unload, admission, alert = self.events()[-4:]
                self.assertEqual([r["event"] for r in (before, unload, admission, alert)],
                                 ["before", "unload", "admission", "contention"])
                self.assertEqual((alert["alert"], alert["gpu"]["free_mib"], alert["ram_free_mib"]),
                                 ("oom_guard", free, ram))

    def test_partial_switch_guard_cleans_up_new_load(self):
        io = MockIO(self.log)
        original_load = io.load

        def load(engine, model, check_resources):
            original_load(engine, model, check_resources)
            io.free = 6599

        io.load = load
        with self.assertRaises(vram.ContentionError):
            vram.switch_mode(io, "A")
        self.assertEqual([(action, engine) for action, engine, _ in io.operations],
                         [("load", "whisper"), ("unload", "whisper")])
        self.assertEqual(io.inventory(), {})
        self.assertEqual([row["min_free_vram_mib"] for row in self.events()
                          if row["event"] == "admission"], [8600, 6600])

    def test_priority_fifo_and_empty_queue(self):
        scheduler = vram.Scheduler(MockIO(self.log))
        scheduler.run()
        self.assertFalse(self.log.exists())
        order = []
        for lane, name in (("batch", "b1"), ("interactive", "i1"), ("dictation", "d1"),
                           ("interactive", "i2"), ("dictation", "d2"), ("batch", "b2")):
            def work(name=name):
                order.append(name)
                yield

            scheduler.submit(lane, name, "E", work)
        scheduler.run()
        self.assertEqual(order, ["d1", "d2", "i1", "i2", "b1", "b2"])

    def test_simulation_shows_preempt_pause_resume_no_overlap_and_guard(self):
        vram.simulate_contention(self.log)
        events = self.events()
        decisions = [(row["event"], row["job"]) for row in events
                     if row["event"] in {"started", "paused", "resumed", "finished", "refused"}]
        self.assertEqual(decisions, [
            ("started", "batch"), ("paused", "batch"), ("started", "interactive"),
            ("paused", "interactive"), ("started", "dictation"), ("finished", "dictation"),
            ("resumed", "interactive"), ("finished", "interactive"), ("resumed", "batch"),
            ("finished", "batch"), ("refused", "low-vram"),
        ])
        alerts = [row for row in events if row["event"] == "contention"]
        self.assertEqual([row["alert"] for row in alerts], ["preemption", "preemption", "oom_guard"])
        resident = set()
        for row in events:
            if row["event"] == "load":
                resident.add(row["engine"])
                if len(resident) > 1:
                    self.assertEqual(resident, {"whisper", "ollama"})
                    self.assertEqual(row["model"], "qwen3.5:9b")
            elif row["event"] == "unload":
                resident.remove(row["engine"])
        self.assertEqual(resident, set())
        self.assertTrue(all(row["utc"] for row in events))

    def test_localhost_request_is_literal_and_does_not_follow_redirect(self):
        with patch.object(vram.backend.http.client, "HTTPConnection") as connection:
            client = connection.return_value
            for engine, port in {"basalt": 8080, "ollama": 11434, "whisper": 8765, "strata": 8081}.items():
                client.getresponse.return_value.status = 200
                client.getresponse.return_value.read.return_value = b"{}"
                self.assertEqual(vram.backend.request(engine, "/health"), {})
                connection.assert_called_with("127.0.0.1", port, timeout=5)
            client.getresponse.return_value.status = 302
            with self.assertRaisesRegex(vram.backend.SwitchError, "HTTP 302"):
                vram.backend.request("strata", "/v1/models")
            with self.assertRaises(KeyError):
                vram.backend.request("not-a-local-engine", "/health")
            self.assertEqual(connection.call_count, 5)

    def test_windows_load_checks_local_model_and_resources_before_ollama_warmup(self):
        args = argparse.Namespace(log=self.log, trial_dir=None)
        with patch.object(vram.backend, "Windows") as windows:
            io = vram.WindowsIO(args)
        host = windows.return_value
        host.http.return_value = {"models": []}
        check_resources = Mock()
        with self.assertRaisesRegex(vram.backend.SwitchError, "already be installed"):
            io.load("ollama", "qwen3.8:27b", check_resources)
        check_resources.assert_not_called()
        host.http.reset_mock()
        host.http.return_value = {"models": [{"name": "qwen3.8:27b"}]}
        check_resources.side_effect = vram.ContentionError("low VRAM")
        with self.assertRaises(vram.ContentionError):
            io.load("ollama", "qwen3.8:27b", check_resources)
        host.http.assert_called_once_with("ollama", "/api/tags")

    def test_switch_pins_resident_ollama_after_loading_missing_engines(self):
        args = argparse.Namespace(log=self.log, trial_dir=None)
        for mode, model, missing in (("A", "qwen3.5:9b", True), ("C", "qwen3.8:27b", False)):
            with self.subTest(mode=mode), patch.object(vram.backend, "Windows") as windows:
                io = vram.WindowsIO(args)
                host = windows.return_value
                host.http.return_value = {"models": [{"name": model, "size_vram": 4096}]}
                resident = {"ollama": model}
                io.inventory = Mock(side_effect=resident.copy)
                io.resources = Mock(return_value={"gpu": {"free_mib": 4000}, "ram_free_mib": 32768})
                io.prepare = Mock()
                io.unload = Mock()

                def load(engine, loaded_model, _check_resources):
                    host.http.assert_not_called()
                    resident[engine] = loaded_model

                io.load = Mock(side_effect=load)
                vram.switch_mode(io, mode)
                io.unload.assert_not_called()
                self.assertEqual(io.load.call_count, int(missing))
                self.assertEqual(host.http.call_count, 2)
                host.http.assert_called_with("ollama", "/api/generate",
                                             {"model": model, "keep_alive": -1, "stream": False},
                                             timeout=90)

    def test_admission_refusal_does_not_pin_resident_ollama(self):
        resident = {"ollama": "qwen3.5:9b"}
        io = MockIO(self.log, resident, free=1999)
        io.retain = Mock()
        with self.assertRaises(vram.ContentionError):
            vram.switch_mode(io, "A")
        io.retain.assert_not_called()
        self.assertEqual(io.operations, [])
        self.assertEqual(io.inventory(), resident)

    def test_retention_does_not_reload_an_evicted_model(self):
        args = argparse.Namespace(log=self.log, trial_dir=None)
        with patch.object(vram.backend, "Windows") as windows:
            io = vram.WindowsIO(args)
        host = windows.return_value
        host.http.return_value = {"models": []}
        with self.assertRaisesRegex(vram.backend.SwitchError, "no longer resident"):
            io.retain("ollama", "qwen3.8:27b")
        host.http.assert_called_once_with("ollama", "/api/ps")

    def test_parse_gpu_and_linux_available_ram(self):
        gpu = vram.parse_gpu("9216, 12288, 3072, 82, 20, 0x20\n")
        self.assertEqual((gpu["utilization_pct"], gpu["gpu_utilization_pct"]), (75.0, 20))
        self.assertEqual((gpu["temp_c"], gpu["throttle_active"], gpu["throttle_reasons"]),
                         (82, True, "0x20"))
        self.assertIsNone(vram.parse_gpu("0,12288,12288,[N/A],0,[Not Supported]")["throttle_active"])
        with self.assertRaisesRegex(vram.backend.SwitchError, "expected one NVIDIA GPU"):
            vram.parse_gpu("")
        with patch.object(vram.sys, "platform", "linux"), patch.object(
            Path, "read_text", return_value="MemFree: 1 kB\nMemAvailable: 4194304 kB\n"
        ):
            self.assertEqual(vram.free_ram_mib(), 4096)

    def command(self, module, *args):
        return subprocess.run([sys.executable, "-B", str(ROOT / "scripts" / f"{module}.py"),
                               *map(str, args)], text=True, capture_output=True, timeout=15)

    def test_cli_smoke_and_error(self):
        result = self.command("vram_scheduler", "switch", "D", "--dry-run", "--log", self.log)
        self.assertEqual(result.returncode, 1)
        self.assertIn("--allow-strata", result.stderr)
        self.assertFalse(self.log.exists())
        result = self.command("vram_scheduler", "switch", "D", "--allow-strata", "--dry-run",
                              "--log", self.log)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["mode"], "D")
        result = self.command("vram_scheduler", "simulate-contention", "--log", self.log)
        self.assertEqual(result.returncode, 0, result.stderr)
        for cmd, output_format in (("dashboard", "json"), ("dashboard", "markdown"), ("alerts", "text")):
            result = self.command("vram_observability", cmd, "--log", self.log, "--format", output_format)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("oom_guard", result.stdout)
            if output_format == "json":
                self.assertIn("metrics", json.loads(result.stdout))
        self.log.write_text('{"event":"status"}\n{bad}\n', encoding="utf-8")
        result = self.command("vram_observability", "dashboard", "--log", self.log)
        self.assertEqual(result.returncode, 1)
        self.assertIn("events.jsonl:2:", result.stderr)


class ObservabilityTests(unittest.TestCase):
    def test_kimi_savings_baseline_matches_model_configs(self):
        input_usd = obs.metrics([{"input_tokens": 1_000_000}], {})["cost_saved_vs_kimi_usd"]
        output_usd = obs.metrics([{"output_tokens": 1_000_000}], {})["cost_saved_vs_kimi_usd"]
        self.assertEqual((input_usd, output_usd), (2, 10))
        for name in ("models.wsl.json", "models.windows.json", "models.basalt.example.json"):
            with self.subTest(config=name):
                config = json.loads((ROOT / "config" / name).read_text(encoding="utf-8"))
                moonshot = config["providers"]["moonshot"]
                kimi = next(model for model in moonshot["models"] if model["id"] == "kimi-k3.1-pro")
                self.assertEqual(kimi["cost"], {
                    "input": input_usd, "output": output_usd, "cacheRead": 0.2, "cacheWrite": 2,
                })

    def test_idle_gpu_is_not_throttling(self):
        for reasons, throttled in (
            ("0x0000000000000001", False),
            ("0x0000000000000004", True),
            ("0x0000000000000021", True),
        ):
            with self.subTest(reasons=reasons):
                gpu = vram.parse_gpu(f"0,12288,12288,40,0,{reasons}")
                self.assertEqual(gpu["throttle_reasons"], reasons)
                self.assertIs(gpu["throttle_active"], throttled)
                alerts = obs.evaluate_alerts([], obs.metrics([], {"gpu": gpu}))
                self.assertEqual([a["code"] for a in alerts], ["thermal_throttle"] if throttled else [])

    def test_metrics_with_real_benchmark_shape_and_inference_records(self):
        records = [
            {"corpus_runs": [{"effective_tok_s": 20, "prompt_tokens": 1_000_000,
                              "completion_tokens": 100_000}],
             "tool_suite": {"valid": 2, "total": 3}},
            {"tok_per_sec": 10, "tool_success": True},
            {"tok_per_sec": 45, "tool_success": False, "input_tokens": 500_000,
             "output_tokens": 25_000},
            {"tok_per_sec": 999, "ok": False},
        ]
        snapshot = {"gpu": vram.parse_gpu("11200,12000,600,82,99,0x0"), "ram_free_mib": 17000}
        report = obs.metrics(records, snapshot)
        self.assertEqual(report["tok_per_sec"], {"median": 20, "mean": 25})
        self.assertEqual(report["tool_success_rate"], {"passed": 3, "total": 5, "rate": 0.6})
        self.assertEqual(report["cost_saved_vs_kimi_usd"], 4.25)
        self.assertEqual(report["vram"], {"used_mib": 11200, "total_mib": 12000, "free_mib": 600,
                                         "utilization_pct": 100 * 11200 / 12000})
        self.assertEqual(report["thermals"],
                         {"temp_c": 82, "throttle_reasons": "0x0", "throttle_active": False})
        self.assertEqual(report["ram_free_mib"], 17000)
        events = [{"event": "contention"}, {"event": "contention", "alert": "preemption"},
                  {"event": "contention", "alert": "oom_guard"}, {"event": "status", **snapshot}]
        self.assertEqual(obs.latest_snapshot(events), events[-1])
        self.assertEqual([(a["code"], a["severity"]) for a in obs.evaluate_alerts(events, report)],
                         [("contention", "warning"), ("preemption", "warning"),
                          ("oom_guard", "critical"), ("vram_pressure", "warning"),
                          ("thermal_warning", "warning")])

    def test_alert_thresholds(self):
        for used, free, temp, reasons, expected in (
            (9200, 800, 79, "0x0", ["vram_pressure"]),
            (9000, 699, 80, "0x0", ["vram_pressure", "thermal_warning"]),
            (9000, 700, 85, "0x0", ["thermal_throttle"]),
            (9000, 700, 75, "0x4", ["thermal_throttle"]),
        ):
            with self.subTest(expected=expected):
                gpu = vram.parse_gpu(f"{used},10000,{free},{temp},50,{reasons}")
                alerts = obs.evaluate_alerts([], obs.metrics([], {"gpu": gpu}))
                self.assertEqual([a["code"] for a in alerts], expected)
                if "thermal_throttle" in expected:
                    self.assertEqual(alerts[-1]["severity"], "critical")

    def test_empty_and_invalid_metrics(self):
        report = obs.metrics([], obs.latest_snapshot([]))
        self.assertEqual(report["tok_per_sec"], {"median": None, "mean": None})
        self.assertIsNone(report["cost_saved_vs_kimi_usd"])
        self.assertIsNone(report["tool_success_rate"]["rate"])
        self.assertEqual(obs.evaluate_alerts([], report), [])
        with self.assertRaisesRegex(ValueError, "token counts"):
            obs.metrics([{"input_tokens": -1}], {})
        with self.assertRaisesRegex(ValueError, "tok/s"):
            obs.metrics([{"tok_per_sec": float("nan")}], {})


if __name__ == "__main__":
    unittest.main()
