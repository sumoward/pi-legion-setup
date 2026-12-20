import json, subprocess, sys, tempfile, threading, unittest, urllib.error, urllib.request
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / 'swarm-history'))
import status

NOW = datetime(2026, 12, 20, 23, 5, tzinfo=timezone.utc)


def write(root, rel, obj):
    p = Path(root) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(obj if isinstance(obj, str) else json.dumps(obj))
    return p


def job(repo='', wt='', status_='done', candidate=None, review=None, test=None):
    stages = {}
    if review is not None:
        stages['review'] = review
    if test is not None:
        stages['test'] = test
    return {
        'id': 'job1', 'status': status_, 'purpose': 'Ship it api_key=leakme',
        'revision': 2, 'branch': 'swarm/job1', 'repo': str(repo),
        'worktrees': {'worker1': str(wt)}, 'branches': {'worker1': 'worker1'}, 'mode': 'free', 'cost': 0,
        'budget': 0, 'updated_at': '2026-12-20T22:00:00Z',
        'candidate': candidate, 'merge_recommendation': 'ready token=sekrit',
        'roles': {'lead': 'local/basalt', 'worker1': 'local/basalt',
                  'worker2': 'local/ollama', 'shell': 'bash'},
        'workers': {'lead': {'model': 'local/basalt', 'status': 'idle'},
                    'worker1': {'model': 'local/basalt', 'status': 'passed'}},
        'handoffs': {'2': stages},
    }


def receipt(owner, sha='abc1234', **over):
    record = {'stage': 'test' if owner == 'shell' else 'review', 'owner': owner, 'status': 'passed', 'revision': 2,
              'summary': 'ok', 'acknowledgedAt': '2026-12-20T21:00:00Z',
              'completedAt': '2026-12-20T21:30:00Z',
              'receipt': {'candidate': sha, 'owner': owner, 'exitCode': 0}}
    record.update(over)
    return record


def git_fixture(test):
    """Real repo + worker worktree with a frozen candidate."""
    tmp = tempfile.TemporaryDirectory()
    test.addCleanup(tmp.cleanup)
    repo = Path(tmp.name) / 'repo'
    repo.mkdir()
    def run(*args, cwd=repo):
        subprocess.run(['git', *args], cwd=cwd, check=True,
                       capture_output=True, text=True)
    run('init', '-b', 'main')
    run('config', 'user.email', 't@example.com')
    run('config', 'user.name', 'T')
    (repo / 'a.txt').write_text('base\n')
    run('add', '.'); run('commit', '-m', 'base')
    base = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=repo,
                          capture_output=True, text=True).stdout.strip()
    wt = Path(tmp.name) / 'wt'
    run('worktree', 'add', '-b', 'worker1', str(wt))
    (wt / 'b.txt').write_text('work\n')
    run('add', '.', cwd=wt); run('commit', '-m', 'work', cwd=wt)
    sha = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=wt,
                         capture_output=True, text=True).stdout.strip()
    candidate = {'sha': sha, 'base': base, 'baseBranch': 'refs/heads/main',
                 'revision': 2}
    return repo, wt, candidate


class T(unittest.TestCase):
    def build(self, queue_files=(), job_files=()):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        q, s = Path(tmp.name) / 'queue', Path(tmp.name) / 'swarm'
        q.mkdir(); s.mkdir()
        for rel, obj in queue_files:
            write(q, rel, obj)
        for rel, obj in job_files:
            write(s, rel, obj)
        return status.build_status(q, s, now=NOW)

    def test_idle_empty(self):
        out = self.build()
        self.assertEqual(out['schemaVersion'], 1)
        self.assertEqual(out['state'], 'idle')
        self.assertIsNone(out['currentTask'])
        self.assertEqual(out['summary']['queued'], 0)

    def test_claimed_is_current_and_prompt_never_emitted(self):
        out = self.build(queue_files=[
            ('claimed/a.json', {'id': 'a', 'title': 'Build x',
                                'prompt': 'secret prompt api_key=leakme',
                                'localProfile': 'basalt'}),
            ('queued/b.json', {'id': 'b', 'title': 'Next'}),
        ])
        self.assertEqual(out['state'], 'running')
        self.assertEqual(out['currentTask']['id'], 'a')
        self.assertEqual(out['currentTask']['lane'], 'free')
        self.assertEqual(out['nextQueued']['id'], 'b')
        self.assertNotIn('leakme', json.dumps(out))
        self.assertNotIn('secret prompt', json.dumps(out))

    def test_blocked_paused_held_failed_and_malformed(self):
        out = self.build(
            queue_files=[
                ('control.json', {'mode': 'paused', 'reason': 'operator hold',
                                  'at': '2026-12-20T22:00:00Z'}),
                ('queued/held.json', {'id': 'held', 'title': 'Held',
                                      'attempts': [{'reason': 'profile_unavailable'}]}),
                ('failed/bad.json', {'id': 'bad', 'title': 'Broke',
                                     'result': {'reason': 'verify_failed'}}),
                ('rejected/junk.json', '["not", "an", "object"]'),
            ],
            job_files=[('job1.json', job(status_='blocked'))])
        self.assertEqual(out['state'], 'blocked')
        reasons = {b['id']: b['reason'] for b in out['blocked']}
        self.assertEqual(reasons['-'], 'operator hold')
        self.assertEqual(reasons['held'], 'profile_unavailable')
        self.assertEqual(reasons['bad'], 'verify_failed')
        self.assertIn('job1', reasons)
        self.assertEqual(out['summary']['blocked'], 3)
        self.assertTrue(any('junk.json' in w for w in out['warnings']))

    def test_pr_ready_requires_matching_receipts(self):
        repo, wt, candidate = git_fixture(self)
        sha = candidate['sha']
        good = self.build(job_files=[('job1.json', job(
            repo, wt, candidate=candidate,
            review=receipt('worker2', sha), test=receipt('shell', sha)))])
        self.assertTrue(good['jobs'][0]['prReady'])
        self.assertEqual(good['state'], 'pr_ready')
        self.assertEqual(good['prReady'][0]['candidateSha'], sha)
        # Drift: another commit on the worker branch invalidates readiness.
        (wt / 'c.txt').write_text('drift\n')
        subprocess.run(['git', 'add', '.'], cwd=wt, check=True)
        subprocess.run(['git', 'commit', '-m', 'drift'], cwd=wt, check=True,
                       capture_output=True)
        drifted = self.build(job_files=[('job1.json', job(
            repo, wt, candidate=candidate,
            review=receipt('worker2', sha), test=receipt('shell', sha)))])
        self.assertFalse(drifted['jobs'][0]['prReady'])
        self.assertNotIn('sekrit', json.dumps(good))
        self.assertNotIn('leakme', json.dumps(good))
        lanes = {r: v['lane'] for r, v in good['jobs'][0]['roles'].items()}
        self.assertEqual(lanes['lead'], 'free')

        for label, kwargs in (
                ('no candidate', {}),
                ('invalidated candidate',
                 {'candidate': {'sha': 'abc1234', 'invalidatedAt': 'x'},
                  'review': receipt('worker2'), 'test': receipt('shell')}),
                ('receipt sha mismatch',
                 {'candidate': {'sha': 'abc1234'},
                  'review': receipt('worker2', sha='other'),
                  'test': receipt('shell')}),
                ('missing test receipt',
                 {'candidate': {'sha': 'abc1234'}, 'review': receipt('worker2')}),
                ('wrong owner',
                 {'candidate': {'sha': 'abc1234'},
                  'review': receipt('worker1'), 'test': receipt('shell')})):
            with self.subTest(label):
                out = self.build(job_files=[('job1.json', job(**kwargs))])
                self.assertFalse(out['jobs'][0]['prReady'])
                self.assertEqual(out['prReady'], [])

    def test_queue_done_is_handoff_not_pr_ready_without_pr_url(self):
        handoff = {'task': 'q1', 'stage': 'build', 'owner': 'worker1',
                   'status': 'passed', 'summary': 'built it',
                   'acknowledgedAt': '2026-12-20T21:00:00Z',
                   'completedAt': '2026-12-20T21:10:00Z'}
        out = self.build(queue_files=[
            ('done/q1.json', {'id': 'q1', 'title': 'Queued build',
                              'attempts': [{'reason': 'success', 'handoff': handoff}]}),
            ('done/q2.json', {'id': 'q2', 'title': 'Has PR',
                              'prUrl': 'https://github.com/sumoward/pi-legion-setup/pull/99'}),
            ('done/q3.json', {'id': 'q3', 'title': 'Bad PR host',
                              'prUrl': 'https://example.com/pull/1'}),
        ])
        self.assertEqual(out['prReady'], [])
        self.assertEqual([p['id'] for p in out['pullRequests']], ['q2'])
        self.assertEqual(out['handoffs'][0]['stage'], 'build')
        self.assertNotIn('example.com', json.dumps(out))


    def test_next_queued_oldest_non_held_and_history_not_blocking(self):
        out = self.build(queue_files=[
            ('queued/new.json', {'id': 'new', 'title': 'New',
                                 'createdAt': '2026-12-20T22:00:00Z'}),
            ('queued/old.json', {'id': 'old', 'title': 'Old',
                                 'createdAt': '2026-12-20T20:00:00+00:00'}),
            ('queued/held.json', {'id': 'held', 'title': 'Held', 'held': True,
                                  'createdAt': '2026-12-20T19:00:00Z'}),
            ('failed/ancient.json', {'id': 'ancient', 'title': 'Ancient',
                                     'result': {'reason': 'old_failure'}}),
            ('claimed/run.json', {'id': 'run', 'title': 'Running'}),
        ])
        self.assertEqual(out['nextQueued']['id'], 'old')
        self.assertEqual(out['state'], 'blocked')  # held is actionable
        out2 = self.build(queue_files=[
            ('failed/ancient.json', {'id': 'ancient', 'title': 'Ancient',
                                     'result': {'reason': 'old_failure'}}),
            ('claimed/run.json', {'id': 'run', 'title': 'Running'}),
        ])
        self.assertEqual(out2['state'], 'running')
        self.assertEqual(out2['summary']['blocked'], 0)
        self.assertFalse(out2['blocked'][0]['actionable'])

    def test_missing_roots_and_corrupt_control_fail_visible(self):
        with tempfile.TemporaryDirectory() as d:
            out = status.build_status(Path(d) / 'nope', Path(d) / 'gone', now=NOW)
            self.assertEqual(out['state'], 'unknown')
            self.assertTrue(out['warnings'])
        out = self.build(queue_files=[('control.json', 'not json')])
        self.assertEqual(out['control']['mode'], 'unknown')
        self.assertEqual(out['state'], 'blocked')

    def test_malformed_queue_skipped_and_secret_variants(self):
        out = self.build(queue_files=[
            ('claimed/junk.json', '["x"]'),
            ('queued/a.json', {'id': 'a', 'title': 'x Authorization: Basic dXNlcjpwYXNz '
                               'ghp_' + '1234567890abcdefghij https://u:p@h.example/ '
                               'password hunter2'}),
        ])
        self.assertEqual(out['summary']['claimed'], 0)
        blob = json.dumps(out)
        for secret in ('dXNlcjpwYXNz', 'ghp_' + '1234567890', 'u:p@', 'hunter2'):
            self.assertNotIn(secret, blob)

    def test_pr_gate_type_holes(self):
        bad_exit = receipt('shell')
        bad_exit['receipt']['exitCode'] = False
        out = self.build(job_files=[('job1.json', job(
            candidate={'sha': 'abc1234'}, review=receipt('worker2'), test=bad_exit))])
        self.assertFalse(out['jobs'][0]['prReady'])
        wrong_stage = receipt('worker2')
        wrong_stage['stage'] = 'build'
        out = self.build(job_files=[('job1.json', job(
            candidate={'sha': 'abc1234'}, review=wrong_stage, test=receipt('shell')))])
        self.assertFalse(out['jobs'][0]['prReady'])

    def test_candidate_live_git_status_uses_no_optional_locks(self):
        # Read-only status must not rewrite the worktree index.
        calls = []
        original = status._git
        answers = iter([
            'refs/heads/worker1',      # worktree symbolic-ref
            'refs/heads/main',         # repo symbolic-ref
            'base123',                 # repo HEAD
            'abc1234',                 # worktree HEAD
            '',                        # clean status
        ])
        def scripted_git(*args, cwd):
            calls.append(args)
            return next(answers)
        status._git = scripted_git
        try:
            live = status._candidate_live(
                {'repo': '/repo', 'revision': 2,
                 'worktrees': {'worker1': '/wt'},
                 'branches': {'worker1': 'worker1'}},
                {'revision': 2, 'baseBranch': 'refs/heads/main',
                 'base': 'base123', 'sha': 'abc1234'})
        finally:
            status._git = original
        self.assertTrue(live)
        self.assertIn(('--no-optional-locks', 'status', '--porcelain'), calls)
        self.assertNotIn(('status', '--porcelain'), calls)

    def test_http_read_only_and_host_guard(self):
        with tempfile.TemporaryDirectory() as d:
            write(d, 'queue/queued/a.json', {'id': 'a', 'title': 'A'})
            server = ThreadingHTTPServer(
                ('127.0.0.1', 0),
                status.make_handler(Path(d) / 'queue', Path(d) / 'swarm'))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                base = f'http://127.0.0.1:{server.server_address[1]}'
                with urllib.request.urlopen(base + '/api/status') as r:
                    payload = json.load(r)
                    self.assertEqual(r.headers['Cache-Control'], 'no-store')
                self.assertEqual(payload['state'], 'queued')
                with urllib.request.urlopen(base + '/api/health') as r:
                    self.assertTrue(json.load(r)['ok'])
                req = urllib.request.Request(base + '/api/status', method='POST',
                                             data=b'{}')
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(req)
                self.assertEqual(ctx.exception.code, 405)
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(base + '/api/nope')
                self.assertEqual(ctx.exception.code, 404)
                req = urllib.request.Request(base + '/api/status', method='OPTIONS')
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(req)
                self.assertEqual(ctx.exception.code, 405)
                req = urllib.request.Request(base + '/api/status',
                                             headers={'Host': 'evil.example'})
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(req)
                self.assertEqual(ctx.exception.code, 403)
            finally:
                server.shutdown()
                server.server_close()
        self.assertTrue(status.host_allowed('127.0.0.1'))
        self.assertTrue(status.host_allowed('100.' + '64.0.1'))  # Tailscale CGNAT
        self.assertFalse(status.host_allowed('0.0.0.0'))
        self.assertFalse(status.host_allowed('192.168.1.10'))
        self.assertTrue(status.host_allowed('192.168.1.10', allow_remote=True))


if __name__ == '__main__':
    unittest.main()
