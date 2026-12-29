import json, socket, subprocess, sys, tempfile, threading, time, unittest, urllib.error, urllib.request
from unittest import mock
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
    if owner == 'worker2':
        record['receipt']['gate'] = {'verdict': 'ACCEPT', 'judgeLogFile': '/private/judge.log'}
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
        self.assertNotIn('/private/judge.log', json.dumps(good))
        legacy_review = receipt('worker2', sha)
        del legacy_review['receipt']['gate']
        legacy = self.build(job_files=[('job1.json', job(
            repo, wt, candidate=candidate,
            review=legacy_review, test=receipt('shell', sha)))])
        self.assertFalse(legacy['jobs'][0]['prReady'])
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

    def test_scan_beyond_500_finds_live_work_and_counts_all(self):
        queue_files = [(f'claimed/a{i:04d}.json',
                        {'id': f'a{i}', 'title': 'Old',
                         'updatedAt': '2026-12-20T20:00:00Z'})
                       for i in range(501)]
        queue_files.append(('claimed/z-live.json',
                            {'id': 'z-live', 'title': 'Live',
                             'updatedAt': '2026-12-20T22:00:00Z'}))
        job_files = []
        for i in range(501):
            old = job(status_='done')
            old['id'] = f'old{i}'
            old['updated_at'] = '2026-12-20T20:00:00Z'
            job_files.append((f'a{i:04d}.json', old))
        live = job(status_='running')
        live['id'] = 'z-live-job'
        live['updated_at'] = '2026-12-20T22:00:00Z'
        job_files.append(('z-live.json', live))
        out = self.build(queue_files=queue_files, job_files=job_files)
        self.assertEqual(out['summary']['claimed'], 502)
        self.assertEqual(out['summary']['jobs'], 502)
        self.assertEqual(out['summary']['runningJobs'], 1)
        self.assertEqual(out['currentTask']['id'], 'z-live')
        self.assertIn('z-live-job', [t['id'] for t in out['currentTasks']])
        # Output lists stay capped after sorting, newest first.
        self.assertEqual(len(out['queue']['claimed']), status.MAX_ITEMS)
        self.assertEqual(out['queue']['claimed'][0]['id'], 'z-live')
        self.assertEqual(len(out['jobs']), status.MAX_ITEMS)
        self.assertEqual(out['jobs'][0]['id'], 'z-live-job')
        self.assertTrue(out['truncated']['queue'])
        self.assertTrue(out['truncated']['jobs'])
        self.assertFalse(any('truncated at 500' in w for w in out['warnings']))

    def test_held_result_status_is_not_runnable(self):
        survivor = {'id': 'conflict', 'title': 'Conflict',
                    'createdAt': '2026-12-20T19:00:00Z',
                    'result': {'status': 'held',
                               'reason': 'conflicting_payloads'}}
        rival = {'id': 'conflict', 'title': 'Different payload',
                 'createdAt': '2026-12-20T19:30:00Z',
                 'result': {'status': 'held',
                            'reason': 'conflicting_payloads'}}
        nxt = {'id': 'next', 'title': 'Next',
               'createdAt': '2026-12-20T20:00:00Z'}
        # Both conflicting copies present: live hold, not runnable.
        out = self.build(queue_files=[('queued/conflict.json', survivor),
                                      ('queued/rival.json', rival),
                                      ('queued/next.json', nxt)])
        held = [i for i in out['queue']['queued'] if i['id'] == 'conflict']
        self.assertTrue(all(i['held'] for i in held))
        self.assertEqual(out['nextQueued']['id'], 'next')
        self.assertEqual(out['state'], 'blocked')
        entry = [b for b in out['blocked'] if b['id'] == 'conflict'][0]
        self.assertTrue(entry['actionable'])
        self.assertEqual(entry['reason'], 'conflicting_payloads')
        # Rival removed: stale receipt alone must not hide runnable work.
        out = self.build(queue_files=[('queued/conflict.json', survivor),
                                      ('queued/next.json', nxt)])
        item = [i for i in out['queue']['queued']
                if i['id'] == 'conflict'][0]
        self.assertNotIn('held', item)
        self.assertEqual(out['nextQueued']['id'], 'conflict')
        self.assertEqual(out['blocked'], [])
        self.assertEqual(out['state'], 'queued')

    def test_malformed_rival_and_completed_id_no_false_conflict(self):
        valid = {'id': 'target', 'title': 'Target',
                 'createdAt': '2026-12-20T19:00:00Z'}
        malformed = {'id': 'target', 'title': 'Other', 'result': None}
        out = self.build(queue_files=[('queued/a.json', valid),
                                      ('queued/b.json', malformed)])
        item = [i for i in out['queue']['queued']
                if i['title'] == 'Target'][0]
        self.assertNotIn('held', item)
        self.assertEqual(out['nextQueued']['title'], 'Target')
        self.assertEqual(out['blocked'], [])
        self.assertTrue(any('invalid pending' in w
                            for w in out['warnings']))
        # Older malformed rival must not be previewed as next.
        older_bad = dict(malformed, createdAt='2026-12-20T18:00:00Z')
        out = self.build(queue_files=[('queued/a.json', valid),
                                      ('queued/b.json', older_bad)])
        self.assertEqual(out['nextQueued']['title'], 'Target')
        # Completed ID: differing pending copies are duplicates, not
        # an actionable conflict.
        out = self.build(queue_files=[
            ('done/target.json', {'id': 'target', 'title': 'Done'}),
            ('queued/a.json', valid),
            ('queued/b.json', {'id': 'target', 'title': 'Other'})])
        self.assertEqual(out['blocked'], [])
        self.assertTrue(all('held' not in i
                            for i in out['queue']['queued']))
        # Older completed-ID duplicate ahead of valid work is not next.
        out = self.build(queue_files=[
            ('done/target.json', {'id': 'target', 'title': 'Done'}),
            ('queued/a.json', dict(valid, id='target',
                                   createdAt='2026-12-20T18:00:00Z')),
            ('queued/b.json', {'id': 'fresh', 'title': 'Fresh',
                               'createdAt': '2026-12-20T20:00:00Z'})])
        self.assertEqual(out['nextQueued']['id'], 'fresh')

    def test_stale_running_job_is_not_running_and_shows_age(self):
        stale = job(status_='running')
        stale['id'] = 'stale-job'
        stale['updated_at'] = '2026-12-20T10:00:00Z'  # 13h before NOW
        fresh = job(status_='running')
        fresh['id'] = 'fresh-job'
        fresh['updated_at'] = '2026-12-20T22:30:00Z'  # 35 min before NOW
        out = self.build(job_files=[('stale.json', stale), ('fresh.json', fresh)])
        self.assertEqual(out['summary']['runningJobs'], 1)
        self.assertEqual(out['summary']['stale'], 1)
        by_id = {j['id']: j for j in out['jobs']}
        self.assertTrue(by_id['stale-job']['stale'])
        self.assertGreater(by_id['stale-job']['staleMinutes'],
                           status.STALE_AFTER_MINUTES)
        self.assertNotIn('stale', by_id['fresh-job'])
        self.assertNotIn('stale-job', [t['id'] for t in out['currentTasks']])
        self.assertIn('fresh-job', [t['id'] for t in out['currentTasks']])

    def test_stale_claimed_lease_dead_is_not_current(self):
        dead = {'id': 'dead', 'title': 'Dead lease',
                'updatedAt': '2026-12-20T09:00:00Z',
                '_claim': {'lease': 'tok', 'at': '2026-12-20T09:00:00Z'}}
        alive = {'id': 'alive', 'title': 'Alive',
                 'updatedAt': '2026-12-20T22:40:00Z'}
        out = self.build(queue_files=[('claimed/dead.json', dead),
                                      ('claimed/alive.json', alive)])
        self.assertEqual(out['summary']['claimed'], 2)
        self.assertEqual(out['summary']['stale'], 1)
        self.assertEqual(out['currentTask']['id'], 'alive')
        self.assertNotIn('dead', [t['id'] for t in out['currentTasks']])
        item = [i for i in out['queue']['claimed'] if i['id'] == 'dead'][0]
        self.assertTrue(item['stale'])
        self.assertEqual(out['state'], 'blocked')
        self.assertIn('dead', [b['id'] for b in out['blocked'] if b['actionable']])
        self.assertGreater(item['staleMinutes'], status.STALE_AFTER_MINUTES)

    def test_a_job_allowed_to_run_long_is_not_stale(self):
        long = {'id': 'long', 'timeoutSec': 6 * 3600,
                '_claim': {'lease': 'tok', 'at': '2026-12-20T19:00:00Z'}}
        out = self.build(queue_files=[('claimed/long.json', long)])
        self.assertEqual(out['summary']['stale'], 0)
        self.assertEqual(out['currentTask']['id'], 'long')
        long['timeoutSec'] = str(6 * 3600)   # the supervisor takes text too
        out = self.build(queue_files=[('claimed/long.json', long)])
        self.assertEqual(out['summary']['stale'], 0)
        long['timeoutSec'] = 10 ** 400   # nonsense must not break the page
        out = self.build(queue_files=[('claimed/long.json', long)])
        self.assertEqual(out['summary']['stale'], 1)

    def test_claimed_handoff_from_claim_without_lease(self):
        claim_handoff = {'stage': 'build', 'owner': 'worker1',
                         'status': 'running',
                         'summary': 'building token=sekrit',
                         'acknowledgedAt': '2026-12-20T22:00:00Z'}
        old_handoff = {'stage': 'build', 'owner': 'worker1',
                       'status': 'stopped', 'summary': 'previous attempt',
                       'completedAt': '2026-12-20T21:00:00Z'}
        out = self.build(queue_files=[
            ('claimed/a.json',
             {'id': 'a', 'title': 'Build',
              'attempts': [{'reason': 'retry', 'handoff': old_handoff}],
              '_claim': {'lease': 'lease-token-value',
                         'at': '2026-12-20T22:00:00Z',
                         'handoff': claim_handoff}}),
        ])
        self.assertEqual(out['currentTask']['handoff']['status'], 'running')
        self.assertEqual(out['queue']['claimed'][0]['handoff']['summary'],
                         'building token=[redacted]')
        flattened = [h for h in out['handoffs'] if h['jobId'] == 'a']
        self.assertIn('running', [h['status'] for h in flattened])
        blob = json.dumps(out)
        self.assertNotIn('lease-token-value', blob)
        self.assertNotIn('_claim', blob)
        self.assertNotIn('sekrit', blob)

    def test_malformed_worktree_path_warns_and_healthy_job_ready(self):
        repo, wt, candidate = git_fixture(self)
        sha = candidate['sha']
        healthy = job(repo, wt, candidate=candidate,
                      review=receipt('worker2', sha), test=receipt('shell', sha))
        healthy['id'] = 'healthy'
        bad = job(repo, wt, candidate=candidate,
                  review=receipt('worker2', sha), test=receipt('shell', sha))
        bad['id'] = 'bad'
        bad['worktrees'] = {'worker1': '/tmp/bad\x00path'}
        out = self.build(job_files=[('bad.json', bad),
                                    ('healthy.json', healthy)])
        by_id = {j['id']: j for j in out['jobs']}
        self.assertFalse(by_id['bad']['prReady'])
        self.assertEqual(by_id['bad']['candidateState'], 'malformed')
        self.assertTrue(by_id['healthy']['prReady'])
        self.assertEqual(out['state'], 'pr_ready')
        self.assertTrue(any('bad.json' in w and 'malformed' in w
                            for w in out['warnings']))
        self.assertNotIn('\x00', json.dumps(out))
        self.assertNotIn('_warning', json.dumps(out))

    def test_candidate_base_drift_is_actionable_blocked(self):
        repo, wt, candidate = git_fixture(self)
        sha = candidate['sha']
        # Base branch moves after the candidate was frozen.
        (repo / 'base2.txt').write_text('moved\n')
        subprocess.run(['git', 'add', '.'], cwd=repo, check=True)
        subprocess.run(['git', 'commit', '-m', 'base moves'], cwd=repo,
                       check=True, capture_output=True)
        with tempfile.TemporaryDirectory() as d:
            q, s = Path(d) / 'queue', Path(d) / 'swarm'
            q.mkdir(); s.mkdir()
            path = write(s, 'job1.json', job(
                repo, wt, candidate=candidate,
                review=receipt('worker2', sha), test=receipt('shell', sha)))
            before = path.read_bytes()
            out = status.build_status(q, s, now=NOW)
            self.assertEqual(path.read_bytes(), before)
        self.assertFalse(out['jobs'][0]['prReady'])
        self.assertEqual(out['jobs'][0]['candidateState'], 'drift')
        self.assertEqual(out['state'], 'blocked')
        self.assertEqual(out['summary']['blocked'], 1)
        self.assertTrue(out['blocked'][0]['actionable'])
        self.assertTrue(out['blocked'][0]['reason'].startswith('candidate_drift'))

    def test_candidate_git_unavailable_is_warning_not_blocked(self):
        candidate = {'sha': 'abc1234', 'base': 'def5678',
                     'baseBranch': 'refs/heads/main', 'revision': 2}
        out = self.build(job_files=[('job1.json', job(
            '/nonexistent/repo', '/nonexistent/wt', candidate=candidate,
            review=receipt('worker2'), test=receipt('shell')))])
        self.assertFalse(out['jobs'][0]['prReady'])
        self.assertEqual(out['jobs'][0]['candidateState'], 'unavailable')
        self.assertEqual(out['blocked'], [])
        self.assertEqual(out['summary']['blocked'], 0)
        self.assertEqual(out['state'], 'unknown')
        self.assertTrue(any('unavailable' in w for w in out['warnings']))

    def test_detached_checkouts_are_drift_blockers(self):
        for detach in ('worker', 'base'):
            repo, wt, candidate = git_fixture(self)
            sha = candidate['sha']
            target = wt if detach == 'worker' else repo
            subprocess.run(['git', 'switch', '--detach', 'HEAD'],
                           cwd=target, check=True, capture_output=True)
            out = self.build(job_files=[('job1.json', job(
                repo, wt, candidate=candidate,
                review=receipt('worker2', sha),
                test=receipt('shell', sha)))])
            self.assertFalse(out['jobs'][0]['prReady'], detach)
            self.assertEqual(out['jobs'][0]['candidateState'], 'drift',
                             detach)
            self.assertEqual(out['state'], 'blocked', detach)
            self.assertTrue(out['blocked'][0]['actionable'], detach)

    def test_git_status_no_optional_locks_and_nul_cwd(self):
        calls = []
        candidate = {'sha': 'abc1234', 'base': 'def5678',
                     'baseBranch': 'refs/heads/main', 'revision': 2}
        record = job('/repo', '/wt', candidate=candidate)
        # Identity reads must match the candidate for the status call.
        outputs = iter(['refs/heads/worker1', 'refs/heads/main',
                        'def5678', 'abc1234', ''])

        def fake_run_seq(argv, **kwargs):
            calls.append(argv)
            return subprocess.CompletedProcess(
                argv, 0, stdout=next(outputs) + '\n', stderr='')

        with mock.patch.object(status.subprocess, 'run', fake_run_seq):
            self.assertEqual(status._candidate_live(record, candidate), 'live')
        self.assertIn(['git', '--no-optional-locks', 'status', '--porcelain'],
                      calls)
        self.assertIsNone(status._git('status', cwd='/tmp/bad\x00path'))

    def test_http_bounded_workers_and_read_timeout(self):
        with tempfile.TemporaryDirectory() as d:
            write(d, 'queue/queued/a.json', {'id': 'a', 'title': 'A'})
            server = status.make_server(
                '127.0.0.1', 0,
                status.make_handler(Path(d) / 'queue', Path(d) / 'swarm'),
                max_workers=2, read_timeout=0.3)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            partials = []
            try:
                port = server.server_address[1]
                # Occupy both workers with unfinished requests.
                for _ in range(2):
                    sock = socket.create_connection(('127.0.0.1', port),
                                                    timeout=5)
                    sock.sendall(b'GET /api/status HTTP/1.1\r\n'
                                 b'Host: 127.0.0.1\r\n')
                    partials.append(sock)
                # A third connection is refused with 503, not queued
                # behind an unbounded thread pool.
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(
                        f'http://127.0.0.1:{port}/api/health', timeout=5)
                self.assertEqual(ctx.exception.code, 503)
                # The read deadline frees the workers: partial sockets
                # are closed by the server and health answers again.
                for sock in partials:
                    sock.settimeout(5)
                    self.assertEqual(sock.recv(4096), b'')
                deadline = time.time() + 5
                while True:
                    try:
                        with urllib.request.urlopen(
                                f'http://127.0.0.1:{port}/api/health',
                                timeout=5) as r:
                            self.assertTrue(json.load(r)['ok'])
                        break
                    except urllib.error.HTTPError:
                        if time.time() > deadline:
                            raise
                        time.sleep(0.05)
            finally:
                for sock in partials:
                    sock.close()
                server.shutdown()
                server.server_close()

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

    def test_http_tailscale_serve_and_allow_hosts(self):
        with tempfile.TemporaryDirectory() as d:
            write(d, 'queue/queued/a.json', {'id': 'a', 'title': 'A'})
            server = ThreadingHTTPServer(
                ('127.0.0.1', 0),
                status.make_handler(Path(d) / 'queue', Path(d) / 'swarm',
                                    allow_hosts=('gaming', '[2001:db8::10]', '2001:db8::11')))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                base = f'http://127.0.0.1:{server.server_address[1]}'
                for ok_host in ('gaming.tail-example.ts.net',
                                'gaming.tail-example.ts.net:8791',
                                'gaming:8791',
                                '[2001:db8::10]:8791',
                                '[2001:db8::11]:8791'):
                    req = urllib.request.Request(base + '/api/health',
                                                 headers={'Host': ok_host})
                    with urllib.request.urlopen(req) as r:
                        self.assertEqual(r.status, 200, ok_host)
                for bad_host in ('ts.net', 'tail-example.ts.net',
                                 'gaming.tail-example.ts.net.evil.example'):
                    req = urllib.request.Request(base + '/api/health',
                                                 headers={'Host': bad_host})
                    with self.assertRaises(urllib.error.HTTPError) as ctx:
                        urllib.request.urlopen(req)
                    self.assertEqual(ctx.exception.code, 403, bad_host)
            finally:
                server.shutdown()
                server.server_close()


if __name__ == '__main__':
    unittest.main()
