"""Proof tests: explicit $0 local builds stay $0; unknown cost never becomes $0.

Uses only the public build_ledger API (normalize/append_entry/
load_entries/payload/summarize) with temporary ledger files; no real
~/pi-logs or ~/pi-queue paths are touched.
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / 'swarm-history'))
import build_ledger as ledger


class ZeroCostProof(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.ledger = root / 'build-ledger.jsonl'
        # All import sources point inside the temp dir; none exist,
        # so nothing outside the temp file can contribute entries.
        self.sources = dict(ledger=self.ledger,
                            cost_ledger=root / 'cost-ledger.jsonl',
                            queue_root=root / 'pi-queue',
                            eval_root=root / 'eval')

    def test_explicit_zero_cost_basalt_qwen4_stays_zero(self):
        # Explicit local record with cost 0 records as known, $0.
        entry = ledger.normalize(
            {'id': 'zero-build', 'title': 'Local zero-cost build',
             'provider': 'basalt', 'model': 'qwen4',
             'classification': 'local', 'costUsd': 0,
             'outcome': 'done'}, 'manual')
        self.assertEqual(entry['costUsd'], 0)
        self.assertTrue(entry['costKnown'])
        self.assertEqual(entry['classification'], 'local')

        # Survives the append + reload round trip as 0, not null.
        ledger.append_entry(entry, self.sources['ledger'])
        entries, _ = ledger.load_entries(**self.sources)
        self.assertEqual(len(entries), 1)
        reloaded = entries[0]
        self.assertEqual(reloaded['provider'], 'basalt')
        self.assertEqual(reloaded['model'], 'qwen4')
        self.assertEqual(reloaded['costUsd'], 0)
        self.assertTrue(reloaded['costKnown'])

        # The persisted line carries numeric 0 (JSON), never null.
        line = json.loads(self.sources['ledger'].read_text())
        self.assertEqual(line['costUsd'], 0)
        self.assertIsNotNone(line['costUsd'])

        # Summary counts it as a $0 build with $0 known spend.
        summary = ledger.summarize(entries)
        self.assertEqual(summary['builds'], 1)
        self.assertEqual(summary['zeroCostBuilds'], 1)
        self.assertEqual(summary['buildKnownCostUsd'], 0)
        self.assertEqual(summary['knownCostUsd'], 0)
        self.assertEqual(summary['costUnknownBuilds'], 0)

        # Full payload path agrees end to end.
        data = ledger.payload(**self.sources)
        self.assertEqual(data['summary']['zeroCostBuilds'], 1)
        self.assertEqual(data['summary']['knownCostUsd'], 0)

    def test_unknown_cost_stays_null_not_zero(self):
        # A record with no cost evidence keeps null cost.
        entry = ledger.normalize(
            {'id': 'unknown-cost', 'title': 'Unpriced build',
             'provider': 'acme', 'model': 'mystery-1'}, 'manual')
        self.assertIsNone(entry['costUsd'])
        self.assertFalse(entry['costKnown'])
        self.assertEqual(entry['classification'], 'unknown')

        # Round trip through the ledger file keeps null (never 0).
        ledger.append_entry(entry, self.sources['ledger'])
        entries, _ = ledger.load_entries(**self.sources)
        self.assertEqual(len(entries), 1)
        self.assertIsNone(entries[0]['costUsd'])
        self.assertFalse(entries[0]['costKnown'])

        line = json.loads(self.sources['ledger'].read_text())
        self.assertIsNone(line['costUsd'])

        # Summary: not a $0 build; counted as unknown cost instead.
        summary = ledger.summarize(entries)
        self.assertEqual(summary['zeroCostBuilds'], 0)
        self.assertEqual(summary['costUnknownBuilds'], 1)
        self.assertEqual(summary['knownCostUsd'], 0)

        data = ledger.payload(**self.sources)
        self.assertEqual(data['summary']['zeroCostBuilds'], 0)
        self.assertEqual(data['summary']['costUnknownBuilds'], 1)

    def test_zero_and_unknown_mix_do_not_cross_contaminate(self):
        # One explicit-$0 local build and one unknown-cost build side
        # by side: exactly one $0 build, one unknown, total $0.
        ledger.append_entry(ledger.normalize(
            {'id': 'zero-build', 'title': 'Local zero-cost build',
             'provider': 'basalt', 'model': 'qwen4',
             'classification': 'local', 'costUsd': 0,
             'outcome': 'done'}, 'manual'), self.sources['ledger'])
        ledger.append_entry(ledger.normalize(
            {'id': 'unknown-cost', 'title': 'Unpriced build',
             'provider': 'acme', 'model': 'mystery-1'}, 'manual'),
            self.sources['ledger'])
        data = ledger.payload(**self.sources)
        summary = data['summary']
        self.assertEqual(summary['builds'], 2)
        self.assertEqual(summary['zeroCostBuilds'], 1)
        self.assertEqual(summary['costUnknownBuilds'], 1)
        self.assertEqual(summary['unknownBuilds'], 1)
        self.assertEqual(summary['knownCostUsd'], 0)


if __name__ == '__main__':
    unittest.main()