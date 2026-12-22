import sys, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / 'swarm-history'))
import doctor


def report(**kw):
    kw.setdefault('python_version', (3, 12, 1))
    kw.setdefault('which', lambda name: f'/usr/bin/{name}')
    kw.setdefault('disk_free_gb', 200.0)
    kw.setdefault('detected', {'gpu': 'RTX 5070 Ti Laptop',
                                'vramGb': 12.8, 'ramGb': 64.0})
    kw.setdefault('recommendation',
                  {'tier': 'gaming-12', 'model': 'qwen2.5-coder:14b',
                   'contextTokens': 65536, 'parallelWorkers': 3})
    kw.setdefault('installed_models', ('qwen2.5-coder:14b',))
    kw.setdefault('path_exists', lambda p: True)
    return doctor.run_checks(**kw)


def by_name(r):
    return {c['name']: c for c in r['checks']}


class DoctorTests(unittest.TestCase):
    def test_healthy_gaming_laptop_passes_clean(self):
        r = report()
        self.assertTrue(r['ok'])
        self.assertEqual(r['failures'], 0)
        self.assertEqual(r['warnings'], 0)
        self.assertEqual(r['tier'], 'gaming-12')
        self.assertIn('eval gate', r['nextSteps'][0])

    def test_report_is_read_only_estimate_never_proven(self):
        r = report()
        self.assertTrue(r['estimate'])
        self.assertFalse(r['proven'])
        self.assertEqual(r['costClass'], '$0')
        self.assertIn('nothing was installed', r['note'])

    def test_old_python_and_missing_git_fail_with_fixes(self):
        r = report(python_version=(3, 8, 0),
                   which=lambda name: None if name == 'git' else '/bin/x')
        self.assertFalse(r['ok'])
        checks = by_name(r)
        self.assertEqual(checks['python']['status'], 'fail')
        self.assertEqual(checks['git']['status'], 'fail')
        self.assertTrue(all(c['fix'] for c in r['checks']
                            if c['status'] == 'fail'))
        self.assertTrue(r['nextSteps'])

    def test_missing_ollama_and_pi_warn_not_fail(self):
        r = report(which=lambda name: '/usr/bin/git' if name == 'git'
                   else None)
        self.assertTrue(r['ok'])
        checks = by_name(r)
        self.assertEqual(checks['ollama']['status'], 'warn')
        self.assertIn('never installs', checks['ollama']['fix'])
        self.assertEqual(checks['pi']['status'], 'warn')

    def test_cpu_only_machine_gets_remote_worker_guidance(self):
        r = report(
            detected={'gpu': '', 'vramGb': 0, 'ramGb': 16.0},
            recommendation={'tier': 'cpu-only',
                            'model': 'qwen2.5-coder:1.5b',
                            'contextTokens': 8192, 'parallelWorkers': 1},
            installed_models=(),
            which=lambda name: None if name == 'ollama' else '/bin/x')
        self.assertTrue(r['ok'])
        checks = by_name(r)
        self.assertEqual(checks['hardware']['status'], 'warn')
        self.assertIn('Tailscale', checks['hardware']['fix'])
        self.assertIn('control plane', checks['ollama']['detail'])

    def test_low_disk_fails_unknown_disk_warns(self):
        self.assertEqual(by_name(report(disk_free_gb=1.0))['disk']['status'],
                         'fail')
        self.assertFalse(report(disk_free_gb=1.0)['ok'])
        self.assertEqual(
            by_name(report(disk_free_gb=None))['disk']['status'], 'warn')

    def test_model_not_pulled_points_at_dry_run_first(self):
        r = report(installed_models=())
        model = by_name(r)['model']
        self.assertEqual(model['status'], 'warn')
        self.assertIn('hardware_install.py', model['fix'])
        self.assertIn('--apply --yes', model['fix'])

    def test_partial_checkout_warns_and_names_missing_files(self):
        r = report(path_exists=lambda p: p != 'docs/ONBOARDING.md')
        repo = by_name(r)['repo']
        self.assertEqual(repo['status'], 'warn')
        self.assertIn('docs/ONBOARDING.md', repo['detail'])

    def test_unknown_hardware_warns_instead_of_inventing_a_tier(self):
        r = report(detected=None, recommendation=None)
        self.assertIsNone(r['tier'])
        self.assertEqual(by_name(r)['hardware']['status'], 'warn')
        self.assertNotIn('model', by_name(r))


class EvalGateTests(unittest.TestCase):
    """eval_baseline_present drives the eval-gate check (read-only)."""

    def test_true_adds_pass_check_mentioning_baseline(self):
        r = report(eval_baseline_present=True)
        gate = by_name(r)['eval-gate']
        self.assertEqual(gate['status'], 'pass')
        self.assertIn('eval baseline present', gate['detail'])

    def test_false_warns_with_exact_commands(self):
        r = report(eval_baseline_present=False)
        gate = by_name(r)['eval-gate']
        self.assertEqual(gate['status'], 'warn')
        self.assertIn('no eval baseline found yet', gate['detail'])
        self.assertIn(
            'python3 -m eval.harness run --suite eval/tasks-v2.json '
            '--agent pi:basalt:qwen4 --trials 2 --out ~/eval-results/gate',
            gate['fix'])
        self.assertIn(
            'python3 swarm-history/worker_benchmark.py '
            '--concurrency 2,3,4 --rounds 2',
            gate['fix'])
        self.assertIn(gate['fix'], r['nextSteps'])

    def test_none_adds_no_eval_gate_check(self):
        r = report()  # default: eval_baseline_present=None
        self.assertNotIn('eval-gate', by_name(r))
        self.assertNotIn('eval-gate', by_name(
            report(eval_baseline_present=None)))

    def test_warn_does_not_fail_report_and_nothing_runs(self):
        r = report(eval_baseline_present=False)
        self.assertTrue(r['ok'])  # warn, not fail
        self.assertFalse(r['proven'])
        self.assertIn('nothing was installed', r['note'])


if __name__ == '__main__':
    unittest.main()
