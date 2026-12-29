import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from scripts import backend_profile as profile


class FakeLegion:
    def __init__(self):
        self.procs = {"basalt": [], "ollama": [10], "whisper": [20, 21], "strata": []}
        self.models = [{"name": "qwen3.8:27b", "size_vram": 5000}]
        self.events = []
        self.free = 11000
        self.fail_basalt = False
        self.unknown_listener = False
        self.basalt_model = "qwen4"
        self.backups = 0

    def backup(self):
        self.backups += 1

    def snapshot(self):
        profile.require(not self.unknown_listener, "unknown listener")
        return {name: list(pids) for name, pids in self.procs.items()}

    def preflight(self, name):
        self.snapshot()

    def listening(self, name):
        return bool(self.procs[name])

    def stop(self, name, before_change):
        before_change()
        self.events.append(("stop", name))
        self.procs[name] = []
        if name == "ollama":
            self.models = []

    def start(self, name, before_change):
        before_change()
        self.events.append(("start", name))
        assert not self.procs["basalt"] and not self.procs["ollama"]
        assert name != "basalt" or not self.procs["whisper"]
        self.procs[name] = [30]
        if name == "basalt":
            self.basalt_model = "qwen4"

    def wait(self, message, check):
        profile.require(check(), message)

    def gpu(self):
        return {"total_mib": 12227, "free_mib": self.free}

    def record(self, event, **fields):
        self.events.append((event, fields.get("profile", fields.get("target", fields.get("engine")))))

    def http(self, engine, path, data=None, timeout=5):
        assert self.procs[engine]
        if path == "/api/ps":
            return {"models": self.models}
        if path == "/api/tags":
            return {"models": [{"name": "qwen3.5:9b"}]}
        if path == "/api/generate":
            self.events.append(("generate", data["model"], data["keep_alive"]))
            self.models = [] if data["keep_alive"] == 0 else [
                {"name": data["model"], "size_vram": 6000}]
            return {}
        if path == "/health":
            return ({"loaded": True, "model": self.basalt_model} if engine == "basalt" else
                    {"model": "large-v3-turbo"})
        if path == "/v1/chat/completions":
            self.events.append(("smoke", engine))
            return {"choices": [{"message": {"content":
                    "" if engine == "basalt" and self.fail_basalt else "OK"}}]}
        raise AssertionError(path)


class BackendProfileTest(unittest.TestCase):
    def test_switch_to_basalt_then_explicit_ollama_rollback(self):
        io = FakeLegion()
        self.assertEqual(profile.switch(io, "basalt"), 0)
        self.assertEqual(io.events, [
            ("before", None), ("generate", "qwen3.8:27b", 0), ("stop", "ollama"),
            ("stop", "whisper"), ("admission", "basalt"), ("start", "basalt"),
            ("smoke", "basalt"), ("active", "basalt"),
        ])
        io.events.clear()
        self.assertEqual(profile.switch(io, "ollama"), 0)
        self.assertEqual(io.events, [
            ("before", None), ("stop", "basalt"), ("admission", "whisper"),
            ("start", "whisper"), ("start", "ollama"), ("admission", "ollama"),
            ("generate", "qwen3.5:9b", -1), ("smoke", "ollama"), ("active", "ollama"),
        ])

    def test_failed_basalt_smoke_restores_only_ollama_and_whisper(self):
        io = FakeLegion()
        io.fail_basalt = True
        self.assertEqual(profile.switch(io, "basalt"), 2)
        after_smoke = io.events[io.events.index(("smoke", "basalt")) + 1:]
        self.assertEqual(after_smoke[:4], [
            ("rollback", "ollama"), ("stop", "basalt"), ("admission", "whisper"),
            ("start", "whisper"),
        ])
        self.assertEqual(after_smoke[-1], ("active", "ollama"))

    def test_vram_refusal_does_not_start_basalt(self):
        io = FakeLegion()
        io.free = 8000
        self.assertEqual(profile.switch(io, "basalt"), 2)
        self.assertNotIn(("start", "basalt"), io.events)
        self.assertEqual(io.events[-1], ("active", "ollama"))

    def test_running_basalt_failing_smoke_still_triggers_rollback(self):
        io = FakeLegion()
        io.procs = {"basalt": [30], "ollama": [], "whisper": []}
        io.basalt_model = "not-qwen4"
        io.fail_basalt = True
        self.assertEqual(profile.switch(io, "basalt"), 2)
        self.assertEqual(io.events[:7], [
            ("before", None), ("stop", "basalt"), ("admission", "basalt"), ("start", "basalt"),
            ("smoke", "basalt"), ("rollback", "ollama"), ("stop", "basalt"),
        ])
        self.assertEqual(io.events[-1], ("active", "ollama"))
        self.assertTrue(io.procs["whisper"])

    def test_healthy_resident_profiles_do_not_back_up_restart_or_generate(self):
        for engine in ("basalt", "ollama"):
            with self.subTest(engine=engine):
                io = FakeLegion()
                if engine == "basalt":
                    io.procs = {"basalt": [30], "ollama": [], "whisper": []}
                io.models = [{"name": "qwen3.5:9b", "size_vram": 6000}]
                state = io.snapshot()
                self.assertEqual(profile.switch(io, engine), 0)
                self.assertEqual(io.events, [("before", None), ("unchanged", engine)])
                self.assertEqual(io.snapshot(), state)
                self.assertEqual(io.backups, 0)

    def test_force_backs_up_then_restarts_and_runs_smoke(self):
        for engine in ("basalt", "ollama"):
            with self.subTest(engine=engine):
                io = FakeLegion()
                if engine == "basalt":
                    io.procs = {"basalt": [30], "ollama": [], "whisper": []}
                io.models = [{"name": "qwen3.5:9b", "size_vram": 6000}]
                with patch.object(io, "backup", side_effect=lambda: io.events.append(("backup", None))):
                    self.assertEqual(profile.switch(io, engine, force=True), 0)
                sequence = [("backup", None), ("stop", engine), ("start", engine), ("smoke", engine)]
                self.assertEqual([event for event in io.events if event in sequence], sequence)

    def test_backup_failure_does_not_switch_or_roll_back(self):
        io = FakeLegion()
        with patch.object(io, "backup", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(OSError, "disk full"):
                profile.switch(io, "basalt")
        self.assertEqual(io.events, [("before", None)])

    def test_autostart_only_loads_selected_backend_and_records_ordered_timings(self):
        for engine in ("basalt", "ollama"):
            with self.subTest(engine=engine):
                io = FakeLegion()
                io.procs = dict.fromkeys(io.procs, [])
                io.models = []
                with patch.object(io, "record", wraps=io.record) as record:
                    profile.warm_selected(io, engine)
                sequence = [("start", engine), ("listener-up", engine)]
                if engine == "ollama":
                    sequence.append(("generate", "qwen3.5:9b", "30m"))
                sequence += [("model-ready", engine), ("smoke", engine), ("first-completion", engine)]
                self.assertEqual([event for event in io.events if event[0] != "admission"], sequence)
                phases = [call.kwargs for call in record.call_args_list if "timestamp" in call.kwargs]
                self.assertEqual(len(phases), 3)
                self.assertTrue(all(phase["timestamp"].endswith("+00:00") for phase in phases))
                self.assertEqual([phase["elapsed_ms"] for phase in phases],
                                 sorted(phase["elapsed_ms"] for phase in phases))

    def test_autostart_refuses_conflict_and_can_skip_preload(self):
        io = FakeLegion()
        with self.assertRaisesRegex(profile.SwitchError, "conflicting engine"):
            profile.warm_selected(io, "basalt")
        self.assertEqual(io.events, [])
        profile.warm_selected(io, "ollama", skip_preload=True)
        self.assertEqual(io.events, [("listener-up", "ollama")])

    def test_cold_basalt_admission_refusal_still_triggers_rollback(self):
        io = FakeLegion()
        io.procs = {"basalt": [], "ollama": [], "whisper": []}
        io.free = 8000
        self.assertEqual(profile.switch(io, "basalt"), 2)
        self.assertEqual(io.events[:3], [
            ("before", None), ("admission", "basalt"), ("rollback", "ollama"),
        ])
        self.assertNotIn(("start", "basalt"), io.events)
        self.assertEqual(io.events[-1], ("active", "ollama"))
        self.assertTrue(io.procs["whisper"])

    def test_interrupt_restores_ollama_and_whisper_before_propagating(self):
        io = FakeLegion()
        start = io.start

        def interrupt_basalt(engine, before_change):
            if engine == "basalt":
                self.assertFalse(any(io.procs.values()))
                raise KeyboardInterrupt
            start(engine, before_change)

        with patch.object(io, "start", side_effect=interrupt_basalt):
            with self.assertRaises(KeyboardInterrupt):
                profile.switch(io, "basalt")
        self.assertEqual(io.events[-1], ("active", "ollama"))
        self.assertTrue(io.procs["whisper"])

    def test_interrupt_in_first_transition_probe_leaves_active_basalt_alone(self):
        io = FakeLegion()
        io.procs = {"basalt": [30], "ollama": [], "whisper": []}
        snapshot = io.snapshot

        def interrupt_first_transition_probe():
            if io.events == [("before", None)]:
                raise KeyboardInterrupt
            return snapshot()

        with patch.object(io, "snapshot", side_effect=interrupt_first_transition_probe):
            with self.assertRaises(KeyboardInterrupt):
                profile.switch(io, "basalt")
        self.assertEqual(io.procs, {"basalt": [30], "ollama": [], "whisper": []})
        self.assertEqual(io.events, [("before", None)])

    def test_unknown_listener_fails_before_mutating_or_rolling_back(self):
        io = FakeLegion()
        io.unknown_listener = True
        with self.assertRaisesRegex(profile.SwitchError, "unknown listener"):
            profile.switch(io, "basalt")
        self.assertEqual(io.events, [])

    def test_both_admissions_refused_never_publishes_active(self):
        io = FakeLegion()
        io.free = 1000
        with self.assertRaisesRegex(profile.SwitchError, "whisper: need"):
            profile.switch(io, "basalt")
        self.assertFalse(any(event == "start" or event == "active" for event, *_ in io.events))


class BasaltListenerTest(unittest.TestCase):
    """The process tree seen on the Legion: basalt.exe > python > python (port 8080) > basalt.exe."""

    def setUp(self):
        self.io = object.__new__(profile.Windows)
        self.io.basalt = Path("/basalt/bin/basalt.exe")
        self.io.whisper_scripts = []
        self.data = {
            "processes": [self.process(1, 0, "basalt.exe", 100), self.process(2, 1, "python.exe", 101),
                          self.process(3, 2, "python.exe", 102), self.process(4, 3, "basalt.exe", 103),
                          self.process(9, 0, "python.exe", 90)],
            "listeners": [{"LocalPort": 8080, "LocalAddress": "127.0.0.1", "OwningProcess": 3}]}
        patcher = patch.object(profile, "command", side_effect=lambda _: json.dumps(self.data))
        patcher.start()
        self.addCleanup(patcher.stop)

    def process(self, pid, parent, name, created):
        path = str(self.io.basalt) if name == "basalt.exe" else "/python/python.exe"
        return {"Name": name, "ProcessId": pid, "ParentProcessId": parent, "ExecutablePath": path,
                "CommandLine": "", "Created": created}

    def refused(self):
        with self.assertRaisesRegex(profile.SwitchError, "unrecognized listener"):
            self.io.snapshot()

    def test_accepts_the_python_child_that_holds_the_port(self):
        self.assertEqual(self.io.snapshot()["basalt"], [1, 4, 2, 3])
        self.assertTrue(self.io.listening("basalt"))

    def test_refuses_an_unrelated_python(self):
        self.data["listeners"][0]["OwningProcess"] = 9
        self.refused()

    def test_refuses_a_child_older_than_its_parent(self):
        self.data["processes"][1]["Created"] = 50
        self.data["processes"].pop(3)
        self.refused()

    def test_refuses_a_child_without_a_start_time(self):
        self.data["processes"][1]["Created"] = None
        self.data["processes"].pop(3)
        self.refused()

    def test_refuses_a_child_listening_beyond_loopback(self):
        self.data["listeners"][0]["LocalAddress"] = "0.0.0.0"
        self.refused()

    def test_refuses_a_basalt_from_another_folder(self):
        self.data["processes"][0]["ExecutablePath"] = "/elsewhere/basalt.exe"
        with self.assertRaisesRegex(profile.SwitchError, "unrecognized Basalt process"):
            self.io.snapshot()

    def test_says_an_administrator_is_needed_when_windows_hides_the_path(self):
        self.data["processes"][0]["ExecutablePath"] = None
        with self.assertRaisesRegex(profile.SwitchError, "administrator PowerShell"):
            self.io.snapshot()

    def test_cpu_whisper_is_left_alone_and_gpu_whisper_is_found(self):
        server = self.io.basalt.parent / "server.py"
        self.io.whisper_scripts = [server]
        for pid, extra in ((20, []), (21, ["--cpu"])):
            self.data["processes"].append(self.process(pid, 0, "pythonw.exe", 90)
                                          | {"CommandLine": json.dumps(["pythonw.exe", str(server), *extra])})
        with patch.object(profile, "windows_argv", side_effect=json.loads):
            self.assertEqual(self.io.snapshot()["whisper"], [20])

    def test_gpu_whisper_is_started_with_the_argument_its_launcher_needs(self):
        self.io.launcher = Path("/startup/LegionWhisperService.cmd")
        with patch.object(profile.os, "startfile", create=True) as start:
            self.io.start("whisper", lambda: None)
        start.assert_called_once_with(self.io.launcher, arguments="gpu")

    def test_basalt_starts_from_its_config_which_names_the_model(self):
        self.io.log = Path(self.enterContext(tempfile.TemporaryDirectory())) / "evidence.jsonl"
        with (patch.object(profile.subprocess, "Popen") as popen,
              patch.object(profile.subprocess, "CREATE_NO_WINDOW", 0, create=True)):
            self.io.start("basalt", lambda: None)
        config = self.io.basalt.parents[1] / "basalt_config.json"
        self.assertEqual(popen.call_args.args[0][:4], [str(self.io.basalt), "serve", "--config", str(config)])

    def test_stop_ends_the_whole_tree_in_one_command(self):
        with patch.object(profile.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run:
            self.io.stop("basalt", lambda: None)
        self.assertEqual(run.call_count, 1)
        self.assertEqual(run.call_args.args[0], ["taskkill.exe", "/F", "/T", "/PID", "1", "/PID", "4",
                                                 "/PID", "2", "/PID", "3"])
