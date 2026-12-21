"""Queue item 7: Omarchy surface (read-only bar/panel/service).

Logic lives in plugins/omarchy-pi-swarm/bin/omarchy-pi-swarm; these tests
load it directly and also guard the QML/manifest/config parity rules.
No Dell/Quickshell host here: QML checks are static, labelled UNVERIFIED
in docs/OMARCHY-SURFACE.md.
"""
import importlib.machinery
import importlib.util
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins" / "omarchy-pi-swarm"
_loader = importlib.machinery.SourceFileLoader(
    "omarchy_pi_swarm", str(PLUGIN / "bin" / "omarchy-pi-swarm"))
_spec = importlib.util.spec_from_loader("omarchy_pi_swarm", _loader)
surface = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(surface)


def payload(state="running", **over):
    base = {
        "schemaVersion": 1, "state": state,
        "generatedAt": "2026-12-21T15:00:00+00:00",
        "summary": {"queued": 2, "claimed": 1, "blocked": 0, "prReady": 1},
        "currentTask": {"kind": "job", "id": "job-1", "title": "Build surface",
                        "roles": {"lead": {"model": "local/basalt",
                                           "lane": "free"}}},
        "handoffs": [{"jobId": "job-1", "stage": "review", "status": "passed",
                      "summary": "review passed"}],
        "queue": {"queued": [{"id": "q1"}], "claimed": [{"id": "c1"}],
                  "done": [{"id": "d1"}], "failed": [], "rejected": []},
        "blocked": [], "prReady": [{"id": "job-0"}],
    }
    base.update(over)
    return base


class NormalizeTests(unittest.TestCase):
    def test_running_surface(self):
        s = surface.normalize(payload())
        self.assertEqual(s["state"], "running")
        self.assertEqual(s["queueCount"], 2)
        self.assertEqual(s["currentTask"]["model"], "local/basalt")
        self.assertEqual(s["lastHandoff"]["summary"], "review passed")
        self.assertEqual(surface.bar_text(s), "Pi running · q2")
        self.assertEqual(surface.waybar(s)["class"], "normal")

    def test_blocked_and_idle_labels(self):
        s = surface.normalize(payload(
            "blocked", summary={"queued": 0, "claimed": 0, "blocked": 3,
                                "prReady": 0}))
        self.assertEqual(surface.bar_text(s), "Pi blocked · !3")
        self.assertEqual(s["class"], "critical")
        self.assertEqual(surface.normalize(payload("idle"))["label"], "idle")

    def test_dead_api_is_unknown_never_idle(self):
        s = surface.normalize({}, "URLError: refused")
        self.assertEqual(s["state"], "unknown")
        self.assertIn("refused", surface.tooltip(s))
        self.assertEqual(surface.normalize({"state": "bogus"})["state"],
                         "unknown")
        self.assertEqual(surface.normalize(None)["queueCount"], 0)


class HostRuleTests(unittest.TestCase):
    def test_loopback_and_localhost_only_by_default(self):
        self.assertTrue(surface.host_allowed("http://127.0.0.1:8791/api/status"))
        self.assertTrue(surface.host_allowed("http://localhost:8791/"))
        self.assertFalse(surface.host_allowed("https://example.com/api/status"))
        self.assertFalse(surface.host_allowed("http://user:pw@127.0.0.1/"))
        self.assertFalse(surface.host_allowed("file:///etc/passwd"))
        with self.assertRaises(ValueError):
            surface.fetch_status("https://example.com/api/status")
        with self.assertRaises(ValueError):
            surface.open_target("dashboard", "https://example.com/",
                                print_only=True)


class TransitionTests(unittest.TestCase):
    def test_first_poll_never_notifies(self):
        self.assertEqual(surface.transitions(None, surface.normalize(payload())),
                         [])

    def test_done_blocked_pr_ready_eval_fail(self):
        prev = surface.normalize(payload())
        nxt = surface.normalize(payload(
            queue={"done": [{"id": "d1"}, {"id": "d2"}], "failed": [{"id": "f1"}],
                   "rejected": []},
            blocked=[{"id": "b1", "actionable": True},
                     {"id": "old", "actionable": False}],
            prReady=[{"id": "job-0"}, {"id": "job-9"}],
            factory={"features": [{"id": "feat-1",
                                   "eval": {"passed": 7, "total": 8,
                                            "criticalFailures": 0}}]}))
        kinds = [(e["kind"], e["id"]) for e in surface.transitions(prev, nxt)]
        self.assertIn(("done", "d2"), kinds)
        self.assertIn(("blocked", "b1"), kinds)
        self.assertIn(("blocked", "f1"), kinds)
        self.assertIn(("pr-ready", "job-9"), kinds)
        self.assertIn(("eval-fail", "feat-1"), kinds)
        self.assertNotIn(("blocked", "old"), kinds)
        self.assertEqual(surface.transitions(nxt, nxt), [])


class NotifyTests(unittest.TestCase):
    def test_dnd_suppresses(self):
        calls = []
        result = surface.notify(
            {"kind": "blocked", "title": "T", "body": "B"},
            runner=lambda argv, timeout=5.0: calls.append(argv), dnd=True)
        self.assertEqual(result["suppressed"], "dnd")
        self.assertEqual(calls, [])

    def test_stacked_by_sender_with_open_only_actions(self):
        seen = {}

        class R:
            returncode = 0
            stdout = "open\n"

        def runner(argv, timeout=5.0):
            seen["argv"] = argv
            return R()

        opened = []
        # notify-send may not exist in CI; stub the lookup.
        orig = surface.shutil.which
        surface.shutil.which = lambda name: "/usr/bin/" + name
        try:
            result = surface.notify(
                {"kind": "pr-ready", "title": "T", "body": "B"},
                runner=runner, dnd=False, wait=True, opener=opened.append)
        finally:
            surface.shutil.which = orig
        self.assertTrue(result["sent"])
        self.assertEqual(opened, ["open"])
        argv = seen["argv"]
        self.assertIn("--app-name=Pi Swarm", argv)
        self.assertTrue(any("x-canonical-private-synchronous:pi-swarm-pr-ready"
                            in a for a in argv))
        self.assertIn("--action=open=Open dashboard", argv)
        self.assertFalse(any("merge" in a.lower() or "approve" in a.lower()
                             for a in argv))


class ParityTests(unittest.TestCase):
    def test_no_forbidden_verbs_anywhere(self):
        for verb in surface.FORBIDDEN_VERBS:
            self.assertNotIn(verb, surface.VERBS)
        for entry in surface.MENU + surface.HOTKEYS:
            self.assertIn(entry["verb"], surface.VERBS)
            self.assertNotIn(entry["verb"], surface.FORBIDDEN_VERBS)

    def test_menu_and_bindings_files_match_cli(self):
        menu = json.loads((PLUGIN / "config/menu.json").read_text())
        self.assertEqual([e["verb"] for e in menu["menu"]],
                         [e["verb"] for e in surface.MENU])
        bindings = (PLUGIN / "config/bindings.lua").read_text()
        for hotkey in surface.HOTKEYS:
            self.assertIn(hotkey["keys"], bindings)

    def test_hotkey_audit_conflict_and_known_taken(self):
        clean = surface.audit_hotkeys(['o.bind("SUPER + CTRL + SHIFT + P", "x", "y")'])
        self.assertEqual(clean["conflicts"], [])
        self.assertIn("SUPER + CTRL + SHIFT + P", clean["superCtrlPlaneTaken"])
        self.assertIn("SUPER + CTRL + SHIFT + A", clean["superCtrlPlaneTaken"])
        clash = surface.audit_hotkeys(
            ["bindd = SUPER CTRL SHIFT, S, Existing, exec, something"])
        self.assertEqual(len(clash["conflicts"]), 1)
        self.assertEqual(clash["conflicts"][0]["verb"], "panel")

    def test_open_verbs_print_only(self):
        for verb in ("panel", "dashboard", "workspace"):
            result = surface.open_target(verb, print_only=True)
            self.assertFalse(result["ran"])
            self.assertTrue(result["argv"])
        with self.assertRaises(ValueError):
            surface.open_target("merge", print_only=True)


class FeedAndRegistrationTests(unittest.TestCase):
    def test_agent_feed_collectors_shape(self):
        feed = surface.agent_feed(surface.normalize(payload()))
        self.assertEqual(feed["collector"], "pi-swarm")
        self.assertEqual(feed["model"], "local/basalt")
        self.assertEqual(feed["data"]["lane"], "free")
        self.assertTrue(feed["data"]["readOnly"])
        self.assertIsNone(feed["error"])

    def test_default_agent_plan_never_applies_by_default(self):
        plan = surface.default_agent_plan("pi")
        self.assertEqual(plan["command"], ["omarchy", "default", "agent", "pi"])
        self.assertFalse(plan["applied"])
        self.assertIn("UNVERIFIED", plan["note"])
        with self.assertRaises(ValueError):
            surface.default_agent_plan("pi; rm -rf /")


class PluginShapeTests(unittest.TestCase):
    def test_manifest_marketplace_shape(self):
        manifest = json.loads((PLUGIN / "manifest.json").read_text())
        self.assertEqual(manifest["schemaVersion"], 1)
        self.assertEqual(manifest["id"], "io.github.sumoward.pi-swarm")
        self.assertEqual(sorted(manifest["kinds"]), ["bar-widget", "service"])
        for entry in manifest["entryPoints"].values():
            self.assertTrue((PLUGIN / entry).is_file(), entry)
        self.assertFalse(manifest["barWidget"]["allowMultiple"])
        for name in ("README.md", "LICENSE", "preview.svg",
                     "install.sh", "uninstall.sh"):
            self.assertTrue((PLUGIN / name).is_file(), name)
        self.assertIn("MIT License", (PLUGIN / "LICENSE").read_text())

    def test_qml_ft_tokens_only_and_no_write_actions(self):
        allowed = {v.lower() for v in surface.FT_TOKENS.values()
                   if v.startswith("#")}
        for name in ("BarWidget.qml", "Service.qml"):
            text = (PLUGIN / name).read_text()
            for hex_colour in re.findall(r"#[0-9a-fA-F]{6}\b", text):
                self.assertIn(hex_colour.lower(), allowed,
                              f"{name}: non-FT colour {hex_colour}")
            lowered = text.lower()
            for forbidden in ("approvemerge", "mergepull", "dispatchtask",
                              "killswitch", 'runverb("merge")',
                              'runverb("approve")', 'runverb("dispatch")'):
                self.assertNotIn(forbidden, lowered, name)

    def test_theme_tokens_match_cli(self):
        theme = json.loads((PLUGIN / "theme/financial-times.json").read_text())
        for key, value in theme["tokens"].items():
            self.assertEqual(surface.FT_TOKENS[key], value)
        herdr = (PLUGIN / "theme/herdr.toml").read_text()
        self.assertIn("#fff1e5", herdr)
        self.assertIn("UNVERIFIED", herdr)


if __name__ == "__main__":
    unittest.main()
