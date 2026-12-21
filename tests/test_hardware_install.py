import sys, unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).parents[1] / 'swarm-history'))
import hardware_install as hi


def rec(tier='gaming-12'):
    return {'tier': tier, 'contextTokens': 65536, 'parallelWorkers': 3,
            'classification': 'local', 'costClass': '$0', 'estimate': True}


DETECTED = {'gpu': 'RTX 5070 Ti Laptop', 'vramGb': 12.8, 'ramGb': 64.0}


def plan(**kw):
    kw.setdefault('ollama_present', True)
    kw.setdefault('disk_free_gb', 200.0)
    return hi.build_plan(rec(), DETECTED, **kw)


class PlanTests(unittest.TestCase):
    def test_every_tier_has_a_pullable_local_model(self):
        for tier in ('workstation-24', 'gaming-16', 'gaming-12',
                     'gaming-8', 'gaming-6', 'gaming-4', 'cpu-only'):
            p = hi.build_plan(rec(tier), DETECTED, ollama_present=True,
                              disk_free_gb=500.0)
            self.assertTrue(p['ok'], tier)
            self.assertTrue(hi.valid_model_tag(p['model']), tier)
            self.assertEqual(p['classification'], 'local')
            self.assertEqual(p['costClass'], '$0')

    def test_plan_is_dry_run_estimate_never_proven(self):
        p = plan()
        self.assertTrue(p['dryRun'])
        self.assertTrue(p['estimate'])
        self.assertFalse(p['proven'])
        ids = [s['id'] for s in p['steps']]
        self.assertEqual(ids, ['detect', 'ollama', 'disk', 'pull',
                               'smoke', 'benchmark', 'ledger'])
        # Benchmark + ledger stay manual: a plan cannot prove a tier.
        by_id = {s['id']: s for s in p['steps']}
        self.assertEqual(by_id['benchmark']['status'], 'manual')
        self.assertEqual(by_id['ledger']['status'], 'manual')
        self.assertIsNone(by_id['benchmark']['command'])

    def test_pull_is_the_only_mutating_step_and_needs_confirmation(self):
        mutating = [s for s in plan()['steps'] if s['mutating']]
        self.assertEqual([s['id'] for s in mutating], ['pull'])
        self.assertTrue(mutating[0]['requiresConfirmation'])
        self.assertEqual(mutating[0]['command'],
                         ['ollama', 'pull', 'qwen2.5-coder:14b'])

    def test_missing_ollama_blocks_without_installing_anything(self):
        p = plan(ollama_present=False)
        self.assertFalse(p['ok'])
        self.assertIn('never installs', p['blockedReason'])
        for step in p['steps']:
            cmd = ' '.join(step['command'] or [])
            self.assertNotIn('curl', cmd)
            self.assertNotIn('sudo', cmd)
            self.assertNotIn('install', cmd)

    def test_insufficient_disk_blocks_pull(self):
        p = plan(disk_free_gb=2.0)
        self.assertFalse(p['ok'])
        by_id = {s['id']: s for s in p['steps']}
        self.assertEqual(by_id['pull']['status'], 'blocked')
        self.assertIn('free', p['blockedReason'])

    def test_unknown_disk_warns_but_does_not_block(self):
        p = plan(disk_free_gb=None)
        self.assertTrue(p['ok'])
        by_id = {s['id']: s for s in p['steps']}
        self.assertEqual(by_id['disk']['status'], 'warn')
        self.assertEqual(by_id['pull']['status'], 'ready')

    def test_already_installed_skips_pull(self):
        p = plan(installed_models=('qwen2.5-coder:14b',), disk_free_gb=0.1)
        self.assertTrue(p['ok'])
        self.assertTrue(p['alreadyInstalled'])
        by_id = {s['id']: s for s in p['steps']}
        self.assertEqual(by_id['pull']['status'], 'skipped')

    def test_unknown_tier_is_an_honest_block_not_a_guess(self):
        p = hi.build_plan({'tier': 'quantum-9000'}, DETECTED,
                          ollama_present=True)
        self.assertFalse(p['ok'])
        self.assertEqual(p['steps'], [])
        self.assertFalse(p['proven'])

    def test_model_tag_allowlist(self):
        self.assertTrue(hi.valid_model_tag('qwen2.5-coder:14b'))
        for bad in ('', 'a; rm -rf /', '$(reboot)', '../etc', '-flag',
                    'model tag', 'a|b', 'a&&b'):
            self.assertFalse(hi.valid_model_tag(bad), bad)


class ExecuteTests(unittest.TestCase):
    def test_dry_run_default_runs_nothing(self):
        calls = []
        out = hi.execute_plan(plan(), lambda c: calls.append(c))
        self.assertFalse(out['executed'])
        self.assertEqual(calls, [])

    def test_apply_without_confirm_runs_nothing(self):
        calls = []
        out = hi.execute_plan(plan(), lambda c: calls.append(c),
                              apply=True, confirm=False)
        self.assertFalse(out['executed'])
        self.assertEqual(calls, [])

    def test_blocked_plan_never_executes(self):
        calls = []
        out = hi.execute_plan(plan(ollama_present=False),
                              lambda c: calls.append(c),
                              apply=True, confirm=True)
        self.assertFalse(out['executed'])
        self.assertEqual(calls, [])

    def test_apply_pulls_then_smokes_and_stays_unproven(self):
        calls = []

        def runner(cmd):
            calls.append(cmd)
            stdout = 'SWARM-OK\n' if cmd[1] == 'run' else ''
            return SimpleNamespace(returncode=0, stdout=stdout)

        out = hi.execute_plan(plan(), runner, apply=True, confirm=True)
        self.assertTrue(out['executed'])
        self.assertFalse(out['proven'])
        self.assertEqual([c[1] for c in calls], ['pull', 'run'])
        smoke = [r for r in out['results'] if r['id'] == 'smoke'][0]
        self.assertTrue(smoke['smokeOk'])

    def test_failed_pull_stops_before_smoke(self):
        calls = []

        def runner(cmd):
            calls.append(cmd)
            return SimpleNamespace(returncode=1, stdout='')

        out = hi.execute_plan(plan(), runner, apply=True, confirm=True)
        self.assertEqual(len(calls), 1)
        self.assertEqual(out['results'][-1]['status'], 'failed')

    def test_wrong_smoke_reply_is_a_failure_not_a_pass(self):
        def runner(cmd):
            return SimpleNamespace(returncode=0, stdout='sure thing!')

        out = hi.execute_plan(plan(), runner, apply=True, confirm=True)
        smoke = [r for r in out['results'] if r['id'] == 'smoke'][0]
        self.assertEqual(smoke['status'], 'failed')
        self.assertFalse(smoke['smokeOk'])

    def test_cli_apply_without_yes_refuses(self):
        self.assertEqual(hi.main(['--apply', '--no-probe']), 2)


if __name__ == '__main__':
    unittest.main()
