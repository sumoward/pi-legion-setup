import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import provider_registry as pr

ROOT = Path(__file__).resolve().parents[1]


class ProviderRegistryTests(unittest.TestCase):
    def setUp(self):
        self.registry = pr.load_registry(ROOT / "config" / "provider-registry.json")

    def test_all_brian_accounts_registered_free_first(self):
        ids = [p["id"] for p in sorted(self.registry["providers"], key=lambda p: p["priority"])]
        self.assertEqual(ids[:5], ["basalt", "ollama", "opencode-free", "copilot-free", "antigravity"])
        self.assertTrue({"devin", "muse", "kimi"}.issubset(ids))

    def test_free_route_never_paid_or_included(self):
        result = pr.route(self.registry, "all")
        self.assertTrue(all(e["costClass"] == "free" for e in result["chain"]))
        self.assertEqual({b["id"] for b in result["blocked"]},
                         {"devin", "muse", "kimi", "mistral-planned"})

    def test_builder_appends_kimi_only_with_allow_paid(self):
        self.assertNotIn("kimi", [e["id"] for e in pr.route(self.registry, "builder")["chain"]])
        paid = pr.route(self.registry, "builder", allow_paid=True)
        self.assertEqual(paid["chain"][-1]["id"], "kimi")
        self.assertEqual(paid["primary"]["id"], "basalt")

    def test_included_requires_explicit_flag(self):
        result = pr.route(self.registry, "review", allow_included=True)
        self.assertIn("devin", [e["id"] for e in result["chain"]])
        self.assertNotIn("kimi", [e["id"] for e in result["chain"]])

    def test_auth_detection_never_returns_secret_value(self):
        kimi = next(p for p in self.registry["providers"] if p["id"] == "kimi")
        status = pr.provider_status(kimi, environ={"MOONSHOT_API_KEY": "secret-value"},
                                    which=lambda name: None)
        self.assertEqual(status["state"], "ready")
        self.assertNotIn("secret-value", json.dumps(status))

    def test_external_agents_labelled_not_pi_models(self):
        kinds = {p["id"]: p["kind"] for p in self.registry["providers"]}
        self.assertEqual(kinds["opencode-free"], "external-agent")
        self.assertEqual(kinds["basalt"], "pi-model")

    def test_allow_paid_does_not_admit_included(self):
        result = pr.route(self.registry, "all", allow_paid=True)
        ids = [e["id"] for e in result["chain"]]
        self.assertIn("kimi", ids)
        self.assertNotIn("devin", ids)
        self.assertNotIn("muse", ids)

    def test_route_uses_configured_default_policy(self):
        registry = dict(self.registry, defaultPolicy="local-only")
        result = pr.route(registry)
        self.assertEqual(result["policy"], "local-only")
        self.assertEqual([e["id"] for e in result["chain"]], ["basalt", "ollama"])

    def test_probe_requires_loaded_model(self):
        class Response:
            status = 200
            def __init__(self, payload): self.payload = payload
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def read(self): return json.dumps(self.payload).encode()
        basalt = next(p for p in self.registry["providers"] if p["id"] == "basalt")
        ollama = next(p for p in self.registry["providers"] if p["id"] == "ollama")
        self.assertFalse(pr._probe(basalt, opener=lambda *a, **k: Response({"loaded": False})))
        self.assertTrue(pr._probe(basalt, opener=lambda *a, **k: Response({"loaded": True})))
        self.assertFalse(pr._probe(ollama, opener=lambda *a, **k: Response({"models": []})))
        self.assertTrue(pr._probe(ollama, opener=lambda *a, **k: Response(
            {"models": [{"name": "qwen3.5:9b"}]})))

    def test_config_alone_does_not_make_opencode_ready(self):
        provider = next(p for p in self.registry["providers"] if p["id"] == "opencode-free")
        provider = dict(provider, windowsPaths=[])
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / ".config" / "opencode" / "opencode.json"
            config.parent.mkdir(parents=True)
            config.write_text("{}", encoding="utf-8")
            status = pr.provider_status(provider, environ={}, which=lambda name: None, home=tmp)
        self.assertEqual(status["state"], "not-installed")
        self.assertTrue(status["configFound"])

    def test_windows_executable_outside_path_counts_as_command(self):
        provider = next(p for p in self.registry["providers"] if p["id"] == "opencode-free")
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "opencode-cli.exe"
            exe.write_text("", encoding="utf-8")
            provider = dict(provider, windowsPaths=[str(exe)])
            status = pr.provider_status(provider, environ={}, which=lambda name: None, home=tmp)
        self.assertEqual(status["state"], "ready")
        self.assertEqual(status["commandFound"], str(exe))
        self.assertFalse(status["configFound"])

    def test_cli_route_json(self):
        with patch.object(pr, "provider_status", return_value={"state": "not-installed"}):
            self.assertEqual(pr.main(["route", "--policy", "free", "--json"]), 0)


if __name__ == "__main__":
    unittest.main()
