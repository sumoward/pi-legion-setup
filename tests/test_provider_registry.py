import json
from pathlib import Path
import tempfile
import unittest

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

    def test_cli_route_json(self):
        with tempfile.TemporaryDirectory():
            pass
        self.assertEqual(pr.main(["route", "--policy", "free", "--json"]), 0)


if __name__ == "__main__":
    unittest.main()
