import json, sys, tempfile, threading, unittest, urllib.error, urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / 'swarm-history'))
import build_ledger as ledger


def write(root, rel, obj):
    p = Path(root) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(obj if isinstance(obj, str) else json.dumps(obj))
    return p


class T(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.ledger = self.root / 'build-ledger.jsonl'
        self.cost = self.root / 'cost-ledger.jsonl'
        self.queue = self.root / 'queue'
        self.eval = self.root / 'eval'

    def payload(self):
        return ledger.payload(ledger=self.ledger, cost_ledger=self.cost,
                              queue_root=self.queue, eval_root=self.eval)

    def test_imports_existing_sources_and_summarizes(self):
        self.cost.write_text('\n'.join(json.dumps(r) for r in [
            {'ts': '2026-12-20T10:00:00Z', 'taskId': 'feat1', 'role': 'worker1',
             'provider': 'basalt', 'model': 'qwen4', 'totalTokens': 100,
             'costUsd': 0},
            {'ts': '2026-12-20T10:05:00Z', 'taskId': 'feat1', 'role': 'worker1',
             'provider': 'basalt', 'model': 'qwen4', 'totalTokens': 50,
             'costUsd': 0},
            {'ts': '2026-12-20T10:06:00Z', 'taskId': 'feat1', 'role': 'supervisor',
             'status': 'done'},
            {'ts': '2026-12-20T11:00:00Z', 'taskId': 'feat2', 'role': 'lead',
             'provider': 'moonshot', 'model': 'kimi-k3.1-pro',
             'totalTokens': 1000, 'costUsd': 0.25},
        ]))
        write(self.queue, 'done/q1.json',
              {'id': 'q1', 'title': 'Local queue build', 'localProfile': 'basalt',
               'result': {'at': '2026-12-20T12:00:00Z'}})
        write(self.eval, 'run1/results.json',
              {'agent': 'pi:basalt/qwen4', 'totals': {'passed': 8, 'trials': 8,
                                                      'cost_usd': 0}})
        data = self.payload()
        s = data['summary']
        self.assertEqual(s['builds'], 3)
        self.assertEqual(s['evalRuns'], 1)
        self.assertEqual(s['zeroCostBuilds'], 1)
        self.assertEqual(s['paidBuilds'], 1)
        self.assertAlmostEqual(s['knownCostUsd'], 0.25)
        feat1 = [e for e in data['entries'] if e['taskId'] == 'feat1'][0]
        self.assertEqual(feat1['tokens'], 150)
        self.assertEqual(feat1['outcome'], 'done')
        self.assertEqual(feat1['classification'], 'local')
        self.assertEqual(s['byModel']['moonshot/kimi-k3.1-pro']['builds'], 1)
        # queue q1 is separate; cost feat1 counted once
        self.assertEqual(s['uniqueTasks'], 3)

    def test_unknown_cost_never_invented(self):
        entry = ledger.normalize({'id': 'x', 'title': 'Mystery',
                                  'provider': 'acme', 'model': 'mystery-1'},
                                 'manual')
        self.assertIsNone(entry['costUsd'])
        self.assertFalse(entry['costKnown'])
        self.assertEqual(entry['classification'], 'unknown')
        s = ledger.summarize([entry])
        self.assertEqual(s['zeroCostBuilds'], 0)
        self.assertEqual(s['knownCostUsd'], 0)
        self.assertEqual(s['costUnknownBuilds'], 1)

    def test_record_append_only_and_dedupe(self):
        entry = ledger.normalize(
            {'id': 'pr26', 'title': 'Status API', 'provider': 'meta',
             'model': 'muse-spark', 'classification': 'subscription',
             'prUrl': 'https://github.com/sumoward/pi-legion-setup/pull/26',
             'outcome': 'pr_open', 'tests': '10/10'}, 'github-pr')
        ledger.append_entry(entry, self.ledger)
        with self.assertRaises(ValueError):
            ledger.append_entry(entry, self.ledger)
        data = self.payload()
        self.assertEqual(data['summary']['subscriptionBuilds'], 1)
        self.assertEqual(data['entries'][0]['prUrl'],
                         'https://github.com/sumoward/pi-legion-setup/pull/26')
        self.assertIsNone(data['entries'][0]['costUsd'])

    def test_explicit_record_wins_over_import(self):
        self.cost.write_text(json.dumps(
            {'taskId': 'feat1', 'role': 'worker1', 'provider': 'basalt',
             'model': 'qwen4', 'costUsd': 0}) + '\n')
        ledger.append_entry(ledger.normalize(
            {'id': 'cost:feat1:worker1:basalt:qwen4', 'title': 'Corrected title',
             'provider': 'basalt', 'model': 'qwen4', 'classification': 'local',
             'costUsd': 0, 'outcome': 'merged'}, 'verified-backfill'),
            self.ledger)
        data = self.payload()
        self.assertEqual(data['summary']['builds'], 1)
        self.assertEqual(data['entries'][0]['title'], 'Corrected title')
        self.assertEqual(data['entries'][0]['provenance'], 'verified-backfill')

    def test_html_and_http_read_only(self):
        ledger.append_entry(ledger.normalize(
            {'id': 'a', 'title': '<script>alert(1)</script>', 'provider': 'basalt',
             'model': 'qwen4', 'classification': 'local', 'costUsd': 0,
             'outcome': 'done'}, 'manual'), self.ledger)
        page = ledger.render_html(self.payload())
        self.assertIn('Build Ledger', page)
        self.assertNotIn('<script>alert', page)
        self.assertIn('$0 builds', page)
        server = ThreadingHTTPServer(('127.0.0.1', 0), ledger.make_handler(
            ledger=self.ledger, cost_ledger=self.cost,
            queue_root=self.queue, eval_root=self.eval))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            base = f'http://127.0.0.1:{server.server_address[1]}'
            with urllib.request.urlopen(base + '/api/ledger') as r:
                self.assertEqual(json.load(r)['summary']['builds'], 1)
            with urllib.request.urlopen(base + '/ledger') as r:
                self.assertIn(b'free / local', r.read())
            req = urllib.request.Request(base + '/api/ledger', method='POST',
                                         data=b'{}')
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req)
            self.assertEqual(ctx.exception.code, 405)
        finally:
            server.shutdown()
            server.server_close()


    def test_queue_and_cost_same_task_not_double_counted(self):
        self.cost.write_text(json.dumps(
            {'taskId': 'q1', 'role': 'worker1', 'provider': 'basalt',
             'model': 'qwen4', 'costUsd': 0}) + '\n')
        write(self.queue, 'done/q1.json',
              {'id': 'q1', 'title': 'Merged build', 'localProfile': 'basalt',
               'prUrl': 'https://github.com/sumoward/pi-legion-setup/pull/9'})
        data = self.payload()
        self.assertEqual(data['summary']['builds'], 1)
        self.assertEqual(data['entries'][0]['title'], 'Merged build')
        self.assertTrue(data['entries'][0]['prUrl'].endswith('/pull/9'))
        self.assertEqual(data['entries'][0]['outcome'], 'done')

    def test_positive_cost_overrides_free_label(self):
        entry = ledger.normalize({'id': 'y', 'title': 'Sneaky',
                                  'classification': 'free', 'costUsd': 1.5},
                                 'manual')
        self.assertEqual(entry['classification'], 'paid')


    def test_partial_cost_and_supervisor_cost(self):
        self.cost.write_text('\n'.join(json.dumps(r) for r in [
            {'taskId': 'p1', 'role': 'worker1', 'provider': 'basalt',
             'model': 'qwen4', 'costUsd': 0},
            {'taskId': 'p1', 'role': 'worker1', 'provider': 'basalt',
             'model': 'qwen4'},  # unknown turn cost
            {'taskId': 'p2', 'role': 'supervisor', 'provider': 'moonshot',
             'model': 'kimi', 'costUsd': 2.5, 'status': 'done'},
        ]))
        data = self.payload()
        p1 = [e for e in data['entries'] if e['taskId'] == 'p1'][0]
        self.assertIsNone(p1['costUsd'])
        self.assertEqual(data['summary']['zeroCostBuilds'], 0)
        self.assertAlmostEqual(data['summary']['knownCostUsd'], 2.5)

    def test_failed_not_a_build_and_supersede(self):
        write(self.queue, 'failed/f1.json',
              {'id': 'f1', 'title': 'Broke', 'localProfile': 'basalt'})
        ledger.append_entry(ledger.normalize(
            {'id': 'pr:x', 'title': 'Old outcome', 'outcome': 'pr_open'},
            'manual'), self.ledger)
        ledger.append_entry(ledger.normalize(
            {'id': 'pr:x:v2', 'title': 'Merged outcome', 'outcome': 'merged',
             'supersedes': 'pr:x'}, 'manual'), self.ledger)
        s = self.payload()['summary']
        self.assertEqual(s['failedOrCancelled'], 1)
        self.assertEqual(s['builds'], 1)

    def test_classification(self):
        self.assertEqual(ledger.classify('basalt', 'qwen4'), 'local')
        self.assertEqual(ledger.classify('', 'local/llama'), 'local')
        self.assertEqual(ledger.classify('opencode', 'deepseek-free'), 'free')
        self.assertEqual(ledger.classify('moonshot', 'kimi', cost=0.1), 'paid')
        self.assertEqual(ledger.classify('acme', 'qwen-hosted'), 'unknown')


if __name__ == '__main__':
    unittest.main()
