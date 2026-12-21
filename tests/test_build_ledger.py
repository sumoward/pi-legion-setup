import contextlib, io, json, sys, tempfile, threading, unittest, urllib.error, urllib.request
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

    def test_queue_completed_at_is_recent_timestamp_with_fallbacks(self):
        # Supervisor finish() stamps result.completedAt; without it
        # queue completions sorted as undated and vanished from recent.
        write(self.queue, 'done/recent.json',
              {'id': 'recent', 'title': 'Recent queue build',
               'localProfile': 'basalt',
               'result': {'status': 'done', 'profile': 'basalt',
                          'provider': 'basalt', 'model': 'qwen4',
                          'completedAt': '2026-12-20T12:00:00Z'}})
        write(self.queue, 'done/at.json',
              {'id': 'at', 'title': 'At fallback',
               'result': {'profile': 'basalt',
                          'at': '2026-12-20T10:00:00Z'}})
        write(self.queue, 'done/updated.json',
              {'id': 'updated', 'title': 'Updated fallback',
               'updatedAt': '2026-12-20T11:00:00Z',
               'result': {'profile': 'ollama',
                          'completedAt': 'not-a-date'}})
        write(self.queue, 'done/attempt.json',
              {'id': 'attempt', 'title': 'Attempt fallback',
               'result': {'profile': 'basalt'},
               'attempts': [{'completedAt': '2026-12-20T09:00:00Z'}]})
        data = self.payload()
        self.assertEqual([e['taskId'] for e in data['summary']['recent']],
                         ['recent', 'updated', 'at', 'attempt'])
        self.assertEqual(data['entries'][0]['timestamp'],
                         '2026-12-20T12:00:00+00:00')

    def test_queue_actual_model_evidence_and_older_receipts(self):
        receipts = {
            # Explicit evidence wins over requested/resolved profile.
            'evidence': {'localProfile': 'basalt',
                         'result': {'profile': 'basalt', 'provider': 'ollama',
                                    'model': 'qwen3.5:9b'}},
            # Older receipts: resolved profile, known local mapping.
            'older-ollama': {'localProfile': 'basalt',
                             'result': {'profile': 'ollama'}},
            'older-basalt': {'localProfile': 'ollama',
                             'result': {'profile': 'basalt'}},
            # Requested profile alone proves nothing was run.
            'requested-only': {'localProfile': 'basalt', 'result': {}},
            # New receipt, execution never started: empty evidence
            # must not be promoted via the resolved profile.
            'not-started': {'localProfile': 'basalt',
                            'result': {'profile': 'basalt', 'provider': '',
                                       'model': ''}},
            # Unknown profile/model: unknown, cost never invented.
            'unknown-profile': {'result': {'profile': 'strata'}},
            'paid-evidence': {'result': {'provider': 'moonshot',
                                         'model': 'kimi'}},
            # Bare local provider, no model: not established local.
            'bare-local': {'result': {'provider': 'basalt', 'model': ''}},
        }
        for task_id, receipt in receipts.items():
            write(self.queue, f'done/{task_id}.json',
                  {'id': task_id, 'title': task_id, **receipt})
        data = self.payload()
        by_task = {e['taskId']: e for e in data['entries']}
        self.assertEqual((by_task['evidence']['provider'],
                          by_task['evidence']['model'],
                          by_task['evidence']['costUsd']),
                         ('ollama', 'qwen3.5:9b', 0))
        self.assertEqual((by_task['older-ollama']['provider'],
                          by_task['older-ollama']['model']),
                         ('ollama', 'qwen3.5:9b'))
        self.assertEqual((by_task['older-basalt']['provider'],
                          by_task['older-basalt']['model']),
                         ('basalt', 'qwen4'))
        for task_id in ('requested-only', 'not-started'):
            self.assertEqual((by_task[task_id]['provider'],
                              by_task[task_id]['model'],
                              by_task[task_id]['classification'],
                              by_task[task_id]['costUsd']),
                             ('', '', 'unknown', None))
        self.assertIsNone(by_task['unknown-profile']['costUsd'])
        self.assertEqual(by_task['unknown-profile']['classification'],
                         'unknown')
        self.assertIsNone(by_task['paid-evidence']['costUsd'])
        self.assertEqual(by_task['paid-evidence']['classification'],
                         'unknown')
        self.assertIsNone(by_task['bare-local']['costUsd'])
        self.assertEqual(by_task['bare-local']['classification'], 'unknown')
        s = data['summary']
        self.assertEqual(s['builds'], 8)
        self.assertEqual(s['freeOrLocalBuilds'], 3)
        self.assertEqual(s['zeroCostBuilds'], 3)
        self.assertEqual(s['unknownBuilds'], 5)
        self.assertNotIn('basalt/basalt', s['byModel'])

    def test_queue_totals_include_more_than_500_receipts(self):
        for i in range(501):
            write(self.queue, f'done/q{i:04d}.json',
                  {'id': f'q{i:04d}', 'title': f'Build {i}',
                   'result': {'profile': 'basalt', 'provider': 'basalt',
                              'model': 'qwen4',
                              'completedAt': '2026-12-20T12:00:00Z'}})
        data = self.payload()
        s = data['summary']
        self.assertEqual(s['builds'], 501)
        self.assertEqual(s['zeroCostBuilds'], 501)
        self.assertEqual(s['byModel']['basalt/qwen4']['builds'], 501)
        self.assertEqual(len(s['recent']), 20)  # display cap only
        self.assertEqual(len(data['entries']), 200)  # display cap only
        self.assertEqual(data['warnings'], [])

    def test_supervisor_held_retry_markers_are_not_builds(self):
        def marker(task, status, ts):
            # Exact supervisor_complete shape: local/<profile> model,
            # no provider, no tokens, no cost.
            return {'ts': ts, 'taskId': task, 'role': 'supervisor',
                    'event': 'supervisor_complete', 'mode': 'free',
                    'exitCode': 69, 'model': 'local/basalt',
                    'lease': 'a' * 32, 'status': status,
                    'reason': 'profile_unavailable'}
        self.cost.write_text('\n'.join(json.dumps(r) for r in [
            marker('held-only', 'held', '2026-12-20T09:00:00Z'),
            marker('retry-only', 'retry', '2026-12-20T09:01:00Z'),
            {'ts': '2026-12-20T09:02:00Z', 'taskId': 'held-task',
             'role': 'worker1', 'provider': 'basalt', 'model': 'qwen4',
             'totalTokens': 10, 'costUsd': 0},
            marker('held-task', 'held', '2026-12-20T09:03:00Z'),
            {'ts': '2026-12-20T09:04:00Z', 'taskId': 'retry-task',
             'role': 'worker1', 'provider': 'basalt', 'model': 'qwen4',
             'totalTokens': 10, 'costUsd': 0},
            marker('retry-task', 'retry', '2026-12-20T09:05:00Z'),
            {'ts': '2026-12-20T09:06:00Z', 'taskId': 'done-task',
             'role': 'worker1', 'provider': 'basalt', 'model': 'qwen4',
             'totalTokens': 10, 'costUsd': 0},
            marker('done-task', 'held', '2026-12-20T09:07:00Z'),
            marker('done-task', 'done', '2026-12-20T09:08:00Z'),
        ]))
        data = self.payload()
        s = data['summary']
        # Markers alone create no entries; worker entries keep the
        # held/retry outcome evidence but are not builds.
        self.assertEqual({e['taskId'] for e in data['entries']},
                         {'held-task', 'retry-task', 'done-task'})
        outcomes = {e['taskId']: e['outcome'] for e in data['entries']}
        self.assertEqual(outcomes, {'held-task': 'held',
                                    'retry-task': 'retry',
                                    'done-task': 'done'})
        self.assertEqual(s['builds'], 1)
        self.assertEqual(s['freeOrLocalBuilds'], 1)
        self.assertEqual(s['zeroCostBuilds'], 1)
        self.assertEqual(s['heldOrRetry'], 2)

    def test_queue_terminal_receipt_supersedes_held_marker(self):
        self.cost.write_text('\n'.join(json.dumps(r) for r in [
            {'ts': '2026-12-20T09:00:00Z', 'taskId': 'q1',
             'role': 'worker1', 'provider': 'basalt', 'model': 'qwen4',
             'costUsd': 0},
            {'ts': '2026-12-20T09:01:00Z', 'taskId': 'q1',
             'role': 'supervisor', 'event': 'supervisor_complete',
             'model': 'local/basalt', 'status': 'held'},
        ]))
        write(self.queue, 'done/q1.json',
              {'id': 'q1', 'title': 'Finished later',
               'result': {'profile': 'basalt', 'provider': 'basalt',
                          'model': 'qwen4',
                          'completedAt': '2026-12-20T12:00:00Z'}})
        data = self.payload()
        self.assertEqual(data['summary']['builds'], 1)
        self.assertEqual(data['entries'][0]['outcome'], 'done')
        self.assertEqual(data['entries'][0]['timestamp'],
                         '2026-12-20T12:00:00+00:00')

    def test_failed_build_charge_in_known_spend_not_build_count(self):
        self.cost.write_text('\n'.join(json.dumps(r) for r in [
            {'ts': '2026-12-20T10:00:00Z', 'taskId': 'broke',
             'role': 'worker1', 'provider': 'moonshot', 'model': 'kimi',
             'totalTokens': 100, 'costUsd': 0.25},
            {'ts': '2026-12-20T10:01:00Z', 'taskId': 'broke',
             'role': 'supervisor', 'event': 'supervisor_complete',
             'model': 'local/basalt', 'status': 'failed'},
        ]))
        ledger.append_entry(ledger.normalize(
            {'id': 'ok', 'title': 'Local build', 'provider': 'basalt',
             'model': 'qwen4', 'classification': 'local', 'costUsd': 0,
             'outcome': 'done'}, 'manual'), self.ledger)
        data = self.payload()
        s = data['summary']
        self.assertEqual(s['builds'], 1)  # failure is not a build
        self.assertEqual(s['failedOrCancelled'], 1)
        self.assertAlmostEqual(s['knownCostUsd'], 0.25)
        self.assertAlmostEqual(s['buildKnownCostUsd'], 0)
        self.assertAlmostEqual(s['failedOrCancelledKnownCostUsd'], 0.25)
        self.assertEqual(s['byModel']['moonshot/kimi']['builds'], 0)
        self.assertAlmostEqual(
            s['byModel']['moonshot/kimi']['failedCostUsd'], 0.25)
        page = ledger.render_html(data)
        self.assertIn('failed/cancelled known cost', page)
        self.assertIn('$0.25', page)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            ledger.main(['report', '--ledger', str(self.ledger),
                         '--cost-ledger', str(self.cost),
                         '--queue', str(self.queue),
                         '--eval-root', str(self.eval)])
        self.assertIn('failed/cancelled $0.2500', out.getvalue())

    def test_http_host_guard_mirrors_status(self):
        server = ThreadingHTTPServer(('127.0.0.1', 0), ledger.make_handler(
            ledger=self.ledger, cost_ledger=self.cost,
            queue_root=self.queue, eval_root=self.eval))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            base = f'http://127.0.0.1:{server.server_address[1]}'
            for path in ('/api/ledger', '/ledger', '/api/health'):
                req = urllib.request.Request(
                    base + path, headers={'Host': 'evil.example'})
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(req)
                self.assertEqual(ctx.exception.code, 403)
            req = urllib.request.Request(base + '/api/ledger',
                                         headers={'Host': 'localhost'})
            with urllib.request.urlopen(req) as r:
                self.assertEqual(r.status, 200)
        finally:
            server.shutdown()
            server.server_close()
        # Bind-host and allow_remote semantics match status.py.
        server = ThreadingHTTPServer(('127.0.0.1', 0), ledger.make_handler(
            bind_host='100.' + '64.0.5',
            ledger=self.ledger, cost_ledger=self.cost,
            queue_root=self.queue, eval_root=self.eval))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            base = f'http://127.0.0.1:{server.server_address[1]}'
            req = urllib.request.Request(
                base + '/api/ledger',
                headers={'Host': '100.' + '64.0.5:8792'})
            with urllib.request.urlopen(req) as r:
                self.assertEqual(r.status, 200)
        finally:
            server.shutdown()
            server.server_close()
        server = ThreadingHTTPServer(('127.0.0.1', 0), ledger.make_handler(
            allow_remote=True,
            ledger=self.ledger, cost_ledger=self.cost,
            queue_root=self.queue, eval_root=self.eval))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            base = f'http://127.0.0.1:{server.server_address[1]}'
            req = urllib.request.Request(base + '/api/ledger',
                                         headers={'Host': 'evil.example'})
            with urllib.request.urlopen(req) as r:
                self.assertEqual(r.status, 200)
        finally:
            server.shutdown()
            server.server_close()
        self.assertTrue(ledger.host_allowed('127.0.0.1'))
        self.assertTrue(ledger.host_allowed('::1'))
        self.assertTrue(ledger.host_allowed('100.' + '64.0.1'))
        self.assertTrue(ledger.host_allowed('fd7a:' + '115c:a1e0::1'))
        self.assertFalse(ledger.host_allowed('0.0.0.0'))
        self.assertFalse(ledger.host_allowed('192.168.1.10'))
        self.assertTrue(ledger.host_allowed('192.168.1.10',
                                            allow_remote=True))

    def test_classification(self):
        self.assertEqual(ledger.classify('basalt', 'qwen4'), 'local')
        self.assertEqual(ledger.classify('', 'local/llama'), 'local')
        self.assertEqual(ledger.classify('opencode', 'deepseek-free'), 'free')
        self.assertEqual(ledger.classify('moonshot', 'kimi', cost=0.1), 'paid')
        self.assertEqual(ledger.classify('acme', 'qwen-hosted'), 'unknown')


if __name__ == '__main__':
    unittest.main()
