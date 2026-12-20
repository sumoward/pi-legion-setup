import unittest
from unittest.mock import patch

from scripts import backend_profile as profile


class FakeLegion:
    def __init__(self):
        self.procs = {"basalt": [], "ollama": [10], "whisper": [20, 21]}
        self.models = [{"name": "qwen3.8:27b", "size_vram": 5000}]
        self.events = []
        self.free = 11000
        self.fail_basalt = False
        self.unknown_listener = False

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
            return {"loaded": True} if engine == "basalt" else {"model": "large-v3-turbo"}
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
        io.fail_basalt = True
        self.assertEqual(profile.switch(io, "basalt"), 2)
        self.assertEqual(io.events[:4], [
            ("before", None), ("smoke", "basalt"), ("rollback", "ollama"), ("stop", "basalt"),
        ])
        self.assertEqual(io.events[-1], ("active", "ollama"))
        self.assertTrue(io.procs["whisper"])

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
