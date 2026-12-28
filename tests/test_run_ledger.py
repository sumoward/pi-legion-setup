"""Run-ledger tests: free-local default, escalation reasons, per-run metrics.

Tests first for the run ledger extension:

- the supervisor records one run-ledger row per dispatched run with the
  model/tool that ran, cost (explicit $0 only for an established free
  local run), measured latency and outcome quality;
- every run defaults to free local models and tools; a paid or remote
  escalation must carry a written reason or the row is flagged;
- ``build_ledger.py runs`` summarises the ledger (counts, escalations,
  cost, latency percentiles, quality distribution) without leaking run
  rows into build counts.

Only temporary files are touched; no real ~/pi-logs or ~/pi-queue paths.
"""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "swarm-history"))
import build_ledger as ledger
from supervisor.pi_supervisor import run_record

if __package__:
    from .test_supervisor import SupervisorFixture
else:
    from test_supervisor import SupervisorFixture

LEASE = "a" * 32


class RunRecordTest(unittest.TestCase):
    """The supervisor-side run record: default free local, reasons required."""

    def test_free_local_run_is_the_default_and_costs_zero(self):
        row = run_record("t1", LEASE, {"profile": "basalt", "provider": "basalt",
                                       "model": "qwen4",
                                       "executionMode": "herdr"},
                         "done", "success", 12.5)
        self.assertEqual(row["mode"], "free")
        self.assertEqual((row["provider"], row["model"]), ("basalt", "qwen4"))
        self.assertEqual(row["tool"], "herdr")
        self.assertEqual(row["costUsd"], 0.0)  # explicit $0, known
        self.assertEqual(row["quality"], "passed")
        self.assertEqual(row["status"], "done")
        self.assertEqual(row["latencySec"], 12.5)
        self.assertEqual(row["taskId"], "t1")
        self.assertNotIn("escalationMissingReason", row)
        self.assertNotIn("escalationReason", row)

    def test_held_before_execution_is_not_an_escalation(self):
        # Readiness lost before anything ran: no provider/model evidence,
        # no cost invented, no escalation claim.
        row = run_record("t2", LEASE, {"profile": "ollama"},
                         "held", "profile_unavailable", 0.4)
        self.assertEqual(row["mode"], "free")
        self.assertEqual((row["provider"], row["model"]), ("", ""))
        self.assertIsNone(row["costUsd"])
        self.assertEqual(row["quality"], "not-run")
        self.assertEqual(row["status"], "held")
        self.assertNotIn("escalationMissingReason", row)

    def test_paid_or_remote_escalation_without_reason_is_flagged(self):
        row = run_record("t3", LEASE, {"profile": "strata", "provider": "strata",
                                       "model": "flash-next",
                                       "executionMode": "headless"},
                         "done", "success", 3.0)
        self.assertEqual(row["mode"], "escalated")
        self.assertTrue(row["escalationMissingReason"])
        self.assertNotIn("escalationReason", row)
        self.assertIsNone(row["costUsd"])  # never invent an escalation price

    def test_escalation_with_written_reason_is_recorded(self):
        row = run_record("t4", LEASE,
                         {"profile": "strata", "provider": "strata",
                          "model": "flash-next", "executionMode": "headless",
                          "escalationReason": "Brian approved the remote "
                                              "trial for the hard review"},
                         "done", "success", 3.0)
        self.assertEqual(row["mode"], "escalated")
        self.assertEqual(row["escalationReason"],
                         "Brian approved the remote trial for the hard review")
        self.assertNotIn("escalationMissingReason", row)

    def test_quality_maps_every_terminal_state(self):
        evidence = {"provider": "basalt", "model": "qwen4"}
        quality = {state: run_record("t", LEASE, evidence, state, "r", 1.0)["quality"]
                   for state in ("done", "needs_review", "failed", "cancelled", "held", "retry")}
        self.assertEqual(quality, {"done": "passed", "failed": "failed", "needs_review": "unreviewed",
                                   "cancelled": "cancelled", "held": "not-run",
                                   "retry": "retry"})


class RunLedgerSupervisorTest(SupervisorFixture, unittest.TestCase):
    """End-to-end: one queue dispatch writes exactly one run-ledger row."""

    def setUp(self):
        super().setUp()
        self.env["PI_RUN_LEDGER_PATH"] = str(self.root / "history" / "run-ledger.jsonl")

    def run_rows(self):
        path = Path(self.env["PI_RUN_LEDGER_PATH"])
        return [json.loads(line) for line in path.read_text().splitlines()] \
            if path.exists() else []

    def test_completed_run_records_model_tool_cost_latency_quality(self):
        self.submit("run-ok")
        self.command("once")
        rows = self.run_rows()
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual((row["taskId"], row["status"], row["quality"]),
                         ("run-ok", "needs_review", "unreviewed"))
        self.assertEqual(row["mode"], "free")
        self.assertEqual((row["provider"], row["model"]), ("basalt", "qwen4"))
        self.assertIn(row["tool"], ("herdr", "headless"))
        self.assertEqual(row["costUsd"], 0.0)  # free local: explicit $0
        self.assertGreaterEqual(row["latencySec"], 0)
        self.assertNotIn("escalationMissingReason", row)

    def test_held_run_records_not_run_without_cost_or_escalation(self):
        self.submit("run-held", localProfile="ollama")  # fixture: unavailable
        self.command("once")
        rows = self.run_rows()
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual((row["taskId"], row["status"], row["quality"]),
                         ("run-held", "held", "not-run"))
        self.assertEqual(row["mode"], "free")
        self.assertEqual((row["provider"], row["model"]), ("", ""))
        self.assertIsNone(row["costUsd"])
        self.assertNotIn("escalationMissingReason", row)

    def test_unwritable_run_ledger_does_not_block_queue_completion(self):
        Path(self.env["PI_RUN_LEDGER_PATH"]).parent.touch()
        self.submit("run-no-ledger")
        self.command("once")
        self.assertEqual(self.receipt("needs_review", "run-no-ledger")["result"]["status"], "needs_review")


class RunSummaryTest(unittest.TestCase):
    """build_ledger runs: summarise the ledger, never double-count builds."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "run-ledger.jsonl"

    def write(self, *rows):
        lines = [json.dumps(row) for row in rows]
        lines.append("not json at all")  # malformed rows are skipped
        self.path.write_text("\n".join(lines) + "\n")

    def local(self, task, ts, latency, quality="passed", tool="herdr"):
        return {"ts": ts, "taskId": task, "role": "supervisor",
                "event": "run_complete", "mode": "free", "profile": "basalt",
                "provider": "basalt", "model": "qwen4", "tool": tool,
                "latencySec": latency, "costUsd": 0, "quality": quality,
                "status": "done", "reason": "success"}

    def test_summary_counts_escalations_reasons_cost_latency_quality(self):
        self.write(
            self.local("r1", "2026-12-28T10:00:00Z", 2.0),
            self.local("r2", "2026-12-28T11:00:00Z", 4.0, quality="failed",
                       tool="headless"),
            {"ts": "2026-12-28T12:00:00Z", "taskId": "r3", "mode": "free",
             "provider": "", "model": "", "latencySec": 6.0,
             "status": "held", "quality": "not-run",
             "reason": "profile_unavailable"},
            {"ts": "2026-12-28T13:00:00Z", "taskId": "r4", "mode": "escalated",
             "provider": "strata", "model": "flash-next",
             "escalationReason": "operator approved the remote trial",
             "latencySec": 8.0, "status": "done"},
            {"ts": "2026-12-28T14:00:00Z", "taskId": "r5", "mode": "escalated",
             "provider": "moonshot", "model": "kimi", "costUsd": 0.25,
             "escalationMissingReason": True, "status": "done"},
        )
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = ledger.main(["runs", "--run-ledger", str(self.path)])
        self.assertEqual(code, 0)
        text = out.getvalue()
        self.assertIn("Runs recorded: 5", text)  # malformed row skipped
        self.assertIn("free/local default: 3", text)
        self.assertIn("escalations: 2", text)
        self.assertIn("with reason: 1", text)
        self.assertIn("missing: 1", text)
        self.assertIn("missing reason: r5", text)  # names the reason-less run
        self.assertIn("$0.2500", text)  # known spend includes the escalation

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            ledger.main(["runs", "--json", "--run-ledger", str(self.path)])
        summary = json.loads(out.getvalue())["summary"]
        self.assertEqual(summary["runs"], 5)
        self.assertEqual(summary["uniqueTasks"], 5)
        self.assertEqual(summary["freeLocalDefault"], 3)
        self.assertEqual(summary["escalations"], 2)
        self.assertEqual(summary["escalationsWithReason"], 1)
        self.assertEqual(summary["escalationsWithoutReason"], 1)
        self.assertEqual([row["taskId"] for row in summary["withoutReason"]],
                         ["r5"])
        self.assertAlmostEqual(summary["knownCostUsd"], 0.25)
        self.assertEqual(summary["costUnknownRuns"], 2)  # held + r4 escalation
        self.assertEqual(summary["byQuality"]["passed"], 3)
        self.assertEqual(summary["byQuality"]["failed"], 1)
        self.assertEqual(summary["byQuality"]["not-run"], 1)
        # Latency: known samples 2,4,6,8 -> nearest-rank p50=4, p95=8.
        self.assertEqual(summary["latencySec"]["p50"], 4)
        self.assertEqual(summary["latencySec"]["p95"], 8)
        self.assertEqual(summary["latencySec"]["known"], 4)
        self.assertEqual(summary["byModel"]["basalt/qwen4"]["runs"], 2)

    def test_cost_by_model_is_rounded(self):
        self.write(
            {"provider": "moonshot", "model": "kimi", "costUsd": 0.1},
            {"provider": "moonshot", "model": "kimi", "costUsd": 0.2},
        )
        entries, _ = ledger.load_run_rows(self.path)
        summary = ledger.summarize_runs(entries)
        self.assertEqual(summary["byModel"]["moonshot/kimi"]["costUsd"], 0.3)

    def test_empty_and_missing_ledger_summarise_to_zero(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            ledger.main(["runs", "--run-ledger", str(self.path)])
        self.assertIn("Runs recorded: 0", out.getvalue())
        self.assertIn("Quality: none", out.getvalue())

    def test_run_ledger_path_defaults_to_supervisor_environment(self):
        explicit = self.path.with_name("custom.jsonl")
        for path, key in ((self.path, "log-dir"), (explicit, "explicit")):
            path.write_text(json.dumps(self.local(key, "2026-12-28T10:00:00Z", 2)) + "\n")
        for override, expected in (("", "log-dir"), (str(explicit), "explicit")):
            with self.subTest(override=override), patch.dict(
                "os.environ", PI_LOG_DIR=self.tmp.name, PI_RUN_LEDGER_PATH=override
            ), contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(ledger.main(["runs", "--json"]), 0)
            self.assertEqual(json.loads(out.getvalue())["summary"]["recent"][0]["taskId"],
                             expected)

    def test_run_rows_never_leak_into_build_counts(self):
        self.write(self.local("r1", "2026-12-28T10:00:00Z", 2.0))
        data = ledger.payload(ledger=Path(self.tmp.name) / "build-ledger.jsonl",
                              cost_ledger=Path(self.tmp.name) / "cost.jsonl",
                              queue_root=Path(self.tmp.name) / "queue",
                              eval_root=Path(self.tmp.name) / "eval")
        self.assertEqual(data["summary"]["builds"], 0)
        self.assertEqual(data["entries"], [])

    def test_reasons_are_redacted_like_other_ledger_text(self):
        row = self.local("r6", "2026-12-28T10:00:00Z", 1.0)
        row["escalationReason"] = "used api_key=supersecretvalue123 anyway"
        row["reason"] = "Bearer abcdefghijklmnopQRST failed"
        self.write(row)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            ledger.main(["runs", "--json", "--run-ledger", str(self.path)])
        data = json.loads(out.getvalue())
        recent = data["summary"]["recent"][0]
        self.assertIn("[redacted]", recent["escalationReason"])
        self.assertNotIn("supersecretvalue123", json.dumps(data))
        self.assertNotIn("abcdefghijklmnopQRST", json.dumps(data))

    def test_escalation_flag_is_derived_even_when_source_omits_it(self):
        # A non-local run without a written reason is flagged at read
        # time even if the source row forgot to flag itself.
        row = {"ts": "2026-12-28T10:00:00Z", "taskId": "r7",
               "provider": "acme", "model": "mystery-1", "status": "done"}
        self.write(row)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            ledger.main(["runs", "--run-ledger", str(self.path)])
        self.assertIn("escalations: 1", out.getvalue())
        self.assertIn("missing: 1", out.getvalue())
        self.assertIn("missing reason: r7", out.getvalue())


if __name__ == "__main__":
    unittest.main()
