import contextlib, io, json, sys, tempfile, unittest
from unittest import mock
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
        self.assertIn('baseline present', gate['detail'])

    def test_false_warns_with_exact_commands(self):
        # Commands target the exact Ollama tag installed for the
        # tier (gaming-12 -> qwen2.5-coder:14b), never Basalt.
        r = report(eval_baseline_present=False, eval_suite_present=True)
        gate = by_name(r)['eval-gate']
        self.assertEqual(gate['status'], 'warn')
        self.assertIn('no eval baseline found yet', gate['detail'])
        self.assertIn(
            'python3 -m eval.harness run --suite eval/tasks-v2.json '
            '--agent pi:ollama:qwen2.5-coder:14b --trials 2 '
            '--out ~/eval-results/gate-$(date +%Y%m%d%H%M%S)-$$',
            gate['fix'])
        self.assertIn(
            'python3 swarm-history/worker_benchmark.py '
            '--base-url http://127.0.0.1:11434 '
            '--model qwen2.5-coder:14b '
            '--concurrency 2,3,4 --rounds 2',
            gate['fix'])
        self.assertNotIn('basalt', gate['fix'])
        self.assertNotIn('qwen4', gate['fix'])
        self.assertNotIn('8080', gate['fix'])
        self.assertIn(gate['fix'], r['nextSteps'])

    def test_commands_follow_tier_tag_and_unique_out_dir(self):
        r = report(
            recommendation={'tier': 'gaming-8',
                            'model': 'qwen2.5-coder:7b',
                            'contextTokens': 32768,
                            'parallelWorkers': 2},
            installed_models=('qwen2.5-coder:7b',),
            eval_baseline_present=False, eval_suite_present=True)
        fix = by_name(r)['eval-gate']['fix']
        self.assertIn('--agent pi:ollama:qwen2.5-coder:7b', fix)
        self.assertIn('--model qwen2.5-coder:7b', fix)
        # Per-invocation output dir: reruns cannot erase prior runs.
        self.assertIn('gate-$(date +%Y%m%d%H%M%S)-$$', fix)
        self.assertNotIn('--out ~/eval-results/gate ', fix)
        self.assertFalse(fix.rstrip().endswith('eval-results/gate'))

    def test_eval_gate_commands_placeholder_for_unknown_model(self):
        eval_cmd, bench_cmd = doctor.eval_gate_commands()
        self.assertIn('pi:ollama:<tier-model-tag>', eval_cmd)
        self.assertIn('--model <tier-model-tag>', bench_cmd)
        eval_cmd, _ = doctor.eval_gate_commands('bad; rm -rf /')
        self.assertIn('<tier-model-tag>', eval_cmd)
        self.assertNotIn('rm -rf', eval_cmd)

    def test_missing_suite_warns_even_with_baseline(self):
        r = report(eval_baseline_present=True, eval_suite_present=False)
        gate = by_name(r)['eval-gate']
        self.assertEqual(gate['status'], 'warn')
        self.assertIn('eval/tasks-v2.json is missing', gate['detail'])
        self.assertIn('not a substitute', gate['detail'])
        self.assertIn('Restore eval/tasks-v2.json', gate['fix'])
        # No unusable eval command is suggested before restoring.
        self.assertNotIn('eval.harness', gate['fix'])
        self.assertIn(gate['fix'], r['nextSteps'])

    def test_missing_suite_and_baseline_warns_to_restore(self):
        r = report(eval_baseline_present=False, eval_suite_present=False)
        gate = by_name(r)['eval-gate']
        self.assertEqual(gate['status'], 'warn')
        self.assertIn('Restore eval/tasks-v2.json', gate['fix'])
        self.assertNotIn('eval.harness', gate['fix'])

    def test_suite_and_baseline_present_passes(self):
        r = report(eval_baseline_present=True, eval_suite_present=True)
        gate = by_name(r)['eval-gate']
        self.assertEqual(gate['status'], 'pass')
        self.assertIn('suite and baseline present', gate['detail'])

    def _main_gate(self, root):
        probes = {
            'which': lambda name: f'/usr/bin/{name}',
            'disk_free_gb': 200.0,
            'detected': {'gpu': 'RTX', 'vramGb': 12.8, 'ramGb': 64.0},
            'recommendation': {'tier': 'gaming-12',
                               'model': 'qwen2.5-coder:14b',
                               'contextTokens': 65536,
                               'parallelWorkers': 3},
            'installed_models': ('qwen2.5-coder:14b',),
            'repo_root': root,
        }
        out = io.StringIO()
        with mock.patch.object(doctor, '_live_probes',
                               return_value=probes):
            with contextlib.redirect_stdout(out):
                doctor.main(['--json'], repo_root=root)
        return by_name(json.loads(out.getvalue()))['eval-gate']

    def test_main_baseline_only_does_not_pass(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / 'eval').mkdir()
            (root / doctor.EVAL_BASELINE_PATH).write_text('baseline')
            gate = self._main_gate(root)
        self.assertEqual(gate['status'], 'warn')
        self.assertIn('Restore eval/tasks-v2.json', gate['fix'])
        self.assertNotIn('eval.harness', gate['fix'])

    def test_main_neither_file_warns_to_restore_suite(self):
        with tempfile.TemporaryDirectory() as td:
            gate = self._main_gate(Path(td))
        self.assertEqual(gate['status'], 'warn')
        self.assertIn('Restore eval/tasks-v2.json', gate['fix'])
        self.assertNotIn('eval.harness', gate['fix'])

    def test_main_suite_only_warns_with_ollama_commands(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / 'eval').mkdir()
            (root / doctor.EVAL_SUITE_PATH).write_text('{}')
            gate = self._main_gate(root)
        self.assertEqual(gate['status'], 'warn')
        self.assertIn('pi:ollama:qwen2.5-coder:14b', gate['fix'])

    def test_none_adds_no_eval_gate_check(self):
        r = report()  # default: eval_baseline_present=None
        self.assertNotIn('eval-gate', by_name(r))
        self.assertNotIn('eval-gate', by_name(
            report(eval_baseline_present=None)))

    def test_warn_does_not_fail_report_and_nothing_runs(self):
        r = report(eval_baseline_present=False,
                   eval_suite_present=True)
        self.assertTrue(r['ok'])  # warn, not fail
        self.assertFalse(r['proven'])
        self.assertIn('nothing was installed', r['note'])


if __name__ == '__main__':
    unittest.main()
