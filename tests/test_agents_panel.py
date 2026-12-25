import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from scripts import agents_panel


CONFIG = json.loads(agents_panel.CONFIG.read_text(encoding="utf-8"))
AGENTS = ("devin", "gemini", "muse", "pi", "kimi")


class AgentsPanelTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.collectors = self.root / "collectors"
        self.collectors.mkdir()

    def write_json(self, name, data):
        path = self.collectors / name
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def collector(self, name, data, error=None):
        return self.write_json(f"{name}.json", {
            "collector": name,
            "model": None,
            "endpoint": None,
            "collected_at": "2026-12-25T00:00:00+00:00",
            "data": data,
            "error": error,
        })

    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, "-B", str(agents_panel.ROOT / "scripts/agents_panel.py"),
             "--collectors-dir", str(self.collectors), *map(str, args)],
            capture_output=True, text=True, cwd=self.root,
        )

    def test_five_agents_and_threshold_boundaries(self):
        usage = (79.99, 80, 94.99, 95, 120)
        self.write_json("subscriptions.json", {"agents": {
            agent: {"usage": used, "limit": 100, "credits": 0, "reset_at": "2026-12-26T00:00:00Z"}
            for agent, used in zip(AGENTS, usage)
        }})
        rows = agents_panel.build_panel(CONFIG, self.collectors)["agents"]
        self.assertEqual(tuple(rows), AGENTS)
        self.assertEqual([row["status"] for row in rows.values()],
                         ["ok", "warning", "warning", "critical", "critical"])
        self.assertEqual(rows["pi"], {
            "usage": 95, "limit": 100, "remaining": 5, "utilization_pct": 95,
            "reset_at": "2026-12-26T00:00:00+00:00", "credits": 0, "status": "critical",
            "source": "snapshot:subscriptions.json",
        })
        self.assertEqual(rows["kimi"]["remaining"], 0)
        self.assertEqual(rows["kimi"]["utilization_pct"], 120)

    def test_reset_timestamp_accepts_utc_suffix(self):
        self.write_json("subscriptions.json", {"agents": {
            "devin": {"reset_at": "2026-12-26T10:30:00Z"},
            "gemini": {"reset_at": "2026-12-26T10:30:00z"},
        }})
        rows = agents_panel.build_panel(CONFIG, self.collectors)["agents"]
        for agent in ("devin", "gemini"):
            with self.subTest(agent=agent):
                self.assertEqual(rows[agent]["reset_at"], "2026-12-26T10:30:00+00:00")

    def test_decimal_utilization_at_warning_threshold(self):
        self.write_json("subscriptions.json", {"agents": {"devin": {"usage": 9.04, "limit": 11.3}}})
        row = agents_panel.build_panel(CONFIG, self.collectors)["agents"]["devin"]
        self.assertEqual(row["status"], "warning")
        self.assertEqual(row["utilization_pct"], 80.0)

    def test_snapshot_override_collector_fallback_and_ollama_health(self):
        self.collector("devin", {"usage": 10, "limit": 20})
        self.collector("ollama", {"running": ["qwen3.5:9b"]})
        self.collector("local_usage", {"agents": {
            "devin": {"usage": 12, "limit": 20},
            "muse": {"usage": 0, "limit": 10},
            "kimi": {"usage": 0, "limit": 0},
        }})
        self.write_json("subscriptions.json", {"agents": {"muse": {"credits": 8}}})
        snapshot = self.write_json("custom.json", {"agents": {"devin": {"usage": 2}}})
        rows = agents_panel.build_panel(CONFIG, self.collectors, snapshot)["agents"]
        self.assertEqual(rows["devin"]["source"], "snapshot:custom.json")
        self.assertEqual(rows["devin"]["usage"], 2)
        self.assertIsNone(rows["devin"]["limit"])
        self.assertEqual(rows["devin"]["status"], "unknown")
        self.assertEqual(rows["muse"]["source"], "collector:local_usage")
        self.assertEqual(rows["muse"]["status"], "ok")
        self.assertIsNone(rows["pi"]["source"])
        self.assertIsNone(rows["kimi"]["utilization_pct"])
        self.assertEqual(rows["kimi"]["status"], "unknown")
        snapshot.unlink()
        self.assertEqual(agents_panel.build_panel(CONFIG, self.collectors, snapshot)
                         ["agents"]["devin"]["source"], "collector:devin")

    def test_missing_malformed_and_failed_sources_degrade(self):
        empty = agents_panel.build_panel(CONFIG, self.root / "missing")
        self.assertEqual(tuple(empty["agents"]), AGENTS)
        for row in empty["agents"].values():
            self.assertEqual(row["status"], "unknown")
            self.assertTrue(all(value is None for field, value in row.items() if field != "status"))
        (self.collectors / "subscriptions.json").write_bytes(b"\xff")
        self.collector("kimi", {"usage": 5, "limit": 10}, error="unavailable")
        self.collector("muse", {"usage": -1, "limit": True, "credits": float("nan"),
                                "reset_at": "not-reported"})
        self.write_json("gemini.json", [])
        self.assertEqual(agents_panel.build_panel(CONFIG, self.collectors), empty)

    def test_cli_formats_and_collector_contract(self):
        self.collector("pi", {"usage": 5, "limit": 10, "unrelated": "not for the panel"})
        result = self.run_cli("--format", "json", "--write-collector")
        self.assertEqual(result.returncode, 0, result.stderr)
        rows = json.loads(result.stdout)
        collector = json.loads((self.collectors / "agents_panel.json").read_text())
        self.assertEqual(set(collector), {"collector", "model", "endpoint", "collected_at", "data", "error"})
        self.assertEqual(collector["collector"], "agents_panel")
        self.assertIsNotNone(datetime.fromisoformat(collector["collected_at"]).tzinfo)
        self.assertIsNone(collector["model"])
        self.assertIsNone(collector["endpoint"])
        self.assertIsNone(collector["error"])
        self.assertEqual(collector["data"], rows)
        self.assertNotIn("not for the panel", result.stdout)
        (self.collectors / "pi.json").unlink()
        self.assertIsNone(agents_panel.build_panel(CONFIG, self.collectors)["agents"]["pi"]["source"])
        table = self.run_cli()
        self.assertEqual(table.returncode, 0, table.stderr)
        self.assertTrue(table.stdout.startswith("agent"))
        self.assertIn("unknown", table.stdout)
        markdown = self.run_cli("--format", "markdown")
        self.assertEqual(markdown.returncode, 0, markdown.stderr)
        self.assertTrue(markdown.stdout.startswith("| agent | usage |"))

    def test_cli_config_override_and_error(self):
        config = self.write_json("test-config.json", CONFIG | {"agents": ["pi"]})
        result = self.run_cli("--config", config, "--format", "json")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(list(json.loads(result.stdout)["agents"]), ["pi"])
        config.write_text('{"agents":[]}', encoding="utf-8")
        result = self.run_cli("--config", config)
        self.assertEqual(result.returncode, 2)
        self.assertIn("invalid agents list or usage thresholds", result.stderr)
        result = self.run_cli("--config", self.root / "missing.json")
        self.assertEqual(result.returncode, 2)
        self.assertIn("could not read a UTF-8 JSON panel config object", result.stderr)
