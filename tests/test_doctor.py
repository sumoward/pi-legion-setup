import contextlib, io, json, os, subprocess, sys, tempfile, unittest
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

    def _main_checks(self, root, pi_models_path=None):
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
                doctor.main(['--json'], repo_root=root,
                            pi_models_path=None
                            if pi_models_path == 'env'
                            else pi_models_path
                            or Path(root) / 'no-models.json')
        return by_name(json.loads(out.getvalue()))

    def _main_gate(self, root):
        return self._main_checks(root)['eval-gate']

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


class PiRegistrationTests(unittest.TestCase):
    """A pulled Ollama tag is not selectable by Pi until registered."""

    def _run_registration(self, home, model='qwen2.5-coder:14b',
                          context=65536, extra_env=None, preexec=None):
        env = {k: v for k, v in os.environ.items()
               if k not in ('PI_CODING_AGENT_DIR', 'PI_BIN')}
        env.update({'HOME': str(home), 'USERPROFILE': str(home)})
        env.update(extra_env or {})
        return subprocess.run(
            ['bash', '-c',
             doctor.pi_registration_command(model, context)],
            capture_output=True, text=True, env=env, timeout=30,
            preexec_fn=preexec)

    def test_gate_fix_registers_and_verifies_before_eval(self):
        r = report(eval_baseline_present=False, eval_suite_present=True,
                   pi_registered_models=('qwen3.5:9b', 'qwen3.8:27b'))
        fix = by_name(r)['eval-gate']['fix']
        self.assertIn('register the exact tag with Pi', fix)
        self.assertIn('.pi/agent/models.json', fix)
        self.assertIn('http://127.0.0.1:11434/v1', fix)
        self.assertIn('"$PI_BIN" --list-models ollama', fix)
        self.assertIn('must list qwen2.5-coder:14b', fix)
        # Registration and verification precede the eval command.
        self.assertLess(fix.index('models.json'),
                        fix.index('"$PI_BIN" --list-models ollama'))
        self.assertLess(fix.index('"$PI_BIN" --list-models ollama'),
                        fix.index('eval.harness'))

    def test_pi_model_check_warns_unregistered_passes_registered(self):
        warn = by_name(report(
            pi_registered_models=('qwen3.5:9b',)))['pi-model']
        self.assertEqual(warn['status'], 'warn')
        self.assertIn('not registered in Pi', warn['detail'])
        self.assertIn('"$PI_BIN" --list-models ollama', warn['fix'])
        ok = report(pi_registered_models=('qwen2.5-coder:14b',))
        self.assertEqual(by_name(ok)['pi-model']['status'], 'pass')
        self.assertEqual(ok['warnings'], 0)
        # Not probed: no check, existing reports unchanged.
        self.assertNotIn('pi-model', by_name(report()))

    def test_gate_fix_omits_registration_when_already_registered(self):
        r = report(eval_baseline_present=False, eval_suite_present=True,
                   pi_registered_models=('qwen2.5-coder:14b',))
        fix = by_name(r)['eval-gate']['fix']
        self.assertNotIn('register the exact tag', fix)
        self.assertIn('"$PI_BIN" --list-models ollama', fix)
        self.assertIn('pi:ollama:qwen2.5-coder:14b', fix)

    def test_registration_creates_preserves_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            registry = home / '.pi/agent/models.json'
            registry.parent.mkdir(parents=True)
            registry.write_text(json.dumps({'providers': {
                'basalt': {'baseUrl': 'http://127.0.0.1:8080/v1',
                           'models': [{'id': 'qwen4'}]},
                'ollama': {'baseUrl': 'http://127.0.0.1:11434/v1',
                           'models': [{'id': 'qwen3.5:9b'}]}}}))
            first = self._run_registration(home)
            self.assertEqual(first.returncode, 0, first.stderr)
            self.assertIn('registered ollama/qwen2.5-coder:14b',
                          first.stdout)
            second = self._run_registration(home)
            self.assertEqual(second.returncode, 0, second.stderr)
            self.assertIn('already registered', second.stdout)
            data = json.loads(registry.read_text())
            self.assertEqual(
                data['providers']['basalt']['models'],
                [{'id': 'qwen4'}])
            models = data['providers']['ollama']['models']
            self.assertEqual([m['id'] for m in models],
                             ['qwen3.5:9b', 'qwen2.5-coder:14b'])
            entry = models[1]
            self.assertEqual(entry['contextWindow'], 65536)
            self.assertEqual(entry['cost'],
                             {'input': 0, 'output': 0,
                              'cacheRead': 0, 'cacheWrite': 0})
            self.assertEqual(data['providers']['ollama']['api'],
                             'openai-completions')
        # Fresh machine: no registry file at all.
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            result = self._run_registration(home, 'qwen3:4b', 16384)
            self.assertEqual(result.returncode, 0, result.stderr)
            data = json.loads(
                (home / '.pi/agent/models.json').read_text())
            ollama = data['providers']['ollama']
            self.assertEqual(ollama['baseUrl'],
                             'http://127.0.0.1:11434/v1')
            self.assertEqual([m['id'] for m in ollama['models']],
                             ['qwen3:4b'])

    def test_registration_refuses_wrong_endpoint_and_bad_json(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            registry = home / '.pi/agent/models.json'
            registry.parent.mkdir(parents=True)
            original = json.dumps({'providers': {'ollama': {
                'baseUrl': 'http://192.0.2.1:11434/v1',
                'models': []}}})
            registry.write_text(original)
            result = self._run_registration(home)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('nothing written', result.stderr)
            self.assertEqual(registry.read_text(), original)
            registry.write_text('{not json')
            result = self._run_registration(home)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('nothing written', result.stderr)
            self.assertEqual(registry.read_text(), '{not json')

    def test_registration_placeholder_for_unknown_or_bad_model(self):
        for model in (None, 'bad; rm -rf /'):
            cmd = doctor.pi_registration_command(model)
            self.assertIn('<tier-model-tag>', cmd)
            self.assertNotIn('rm -rf', cmd)

    def test_verify_and_gate_launch_the_same_pi_executable(self):
        # Harness: $PI_BIN else ~/.npm-global/bin/pi, never PATH pi.
        # Both commands first pin PI_BIN/PI_CODING_AGENT_DIR to
        # absolute paths (trials run from fresh directories, where
        # a relative override would point somewhere else), then
        # launch that same pinned executable.
        verify = doctor.pi_verify_command('qwen2.5-coder:14b')
        self.assertTrue(verify.startswith(doctor.PI_PIN_SHELL))
        self.assertIn('\n"$PI_BIN" --list-models ollama', verify)
        eval_cmd, _ = doctor.eval_gate_commands('qwen2.5-coder:14b')
        self.assertTrue(eval_cmd.startswith(doctor.PI_PIN_SHELL))
        self.assertIn('\npython3 -m eval.harness run ', eval_cmd)
        self.assertIn('export PI_BIN=', doctor.PI_PIN_SHELL)
        self.assertIn('export PI_CODING_AGENT_DIR=',
                      doctor.PI_PIN_SHELL)
        # A PATH-only pi must not be what either command runs.
        self.assertNotIn(' pi --list-models', verify)

    def _write_pi_fixture(self, path):
        # Lists the ollama models in the active profile's registry,
        # like `pi --list-models ollama`, and echoes the pinned env.
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            '#!/usr/bin/env python3\n'
            'import json, os, pathlib\n'
            "agent = (os.environ.get('PI_CODING_AGENT_DIR')\n"
            "         or str(pathlib.Path.home() / '.pi' / 'agent'))\n"
            "data = json.loads((pathlib.Path(agent)"
            " / 'models.json').read_text())\n"
            "print('\\n'.join(m['id'] for m in"
            " data['providers']['ollama']['models']))\n"
            "print('PI_BIN=' + os.environ.get('PI_BIN', '<unset>'))\n"
            "print('PI_CODING_AGENT_DIR='\n"
            "      + os.environ.get('PI_CODING_AGENT_DIR', '<unset>'))\n")
        path.chmod(0o755)

    def _write_stub_harness(self, checkout):
        # Simulates eval.harness run_trial: launch $PI_BIN from a
        # fresh trial directory, inheriting the exported env.
        pkg = checkout / 'eval'
        pkg.mkdir(parents=True, exist_ok=True)
        (pkg / '__init__.py').write_text('')
        (pkg / 'harness.py').write_text(
            'import os, subprocess, sys, tempfile\n'
            'with tempfile.TemporaryDirectory() as trial:\n'
            '    result = subprocess.run(\n'
            "        [os.environ['PI_BIN'], '--list-models', 'ollama'],\n"
            '        cwd=trial, env=os.environ,\n'
            '        capture_output=True, text=True)\n'
            "print(result.stdout, end='')\n"
            "print(result.stderr, end='', file=sys.stderr)\n"
            'sys.exit(result.returncode)\n')

    def _run_shell(self, script, cwd, home, extra_env=None):
        env = {k: v for k, v in os.environ.items()
               if k not in ('PI_CODING_AGENT_DIR', 'PI_BIN')}
        env.update({'HOME': str(home), 'USERPROFILE': str(home)})
        env.update(extra_env or {})
        return subprocess.run(['bash', '-c', script], cwd=cwd,
                              capture_output=True, text=True,
                              env=env, timeout=30)

    def test_relative_pi_bin_and_profile_survive_trial_directory(self):
        # Devin: PI_BIN=./pi and PI_CODING_AGENT_DIR=./profile
        # verify in the checkout, but trials launch Pi from a
        # fresh directory where both relative paths miss. The
        # printed registration -> verify -> gate sequence must pin
        # both absolute so the trial finds executable + registry.
        with tempfile.TemporaryDirectory() as td:
            checkout = Path(td).resolve() / 'checkout'
            home = Path(td).resolve() / 'home'
            checkout.mkdir(parents=True)
            home.mkdir()
            self._write_pi_fixture(checkout / 'pi')
            self._write_stub_harness(checkout)
            eval_cmd, _ = doctor.eval_gate_commands(
                'qwen2.5-coder:14b')
            script = '\n'.join([
                doctor.pi_registration_command(
                    'qwen2.5-coder:14b', 65536),
                doctor.pi_verify_command('qwen2.5-coder:14b'),
                eval_cmd])
            result = self._run_shell(
                script, checkout, home,
                {'PI_BIN': './pi',
                 'PI_CODING_AGENT_DIR': './profile'})
            self.assertEqual(result.returncode, 0,
                             result.stdout + result.stderr)
            # Registered in the checkout profile, reported absolute.
            self.assertIn(
                'registered ollama/qwen2.5-coder:14b in '
                f'{checkout}/profile/models.json', result.stdout)
            self.assertTrue(
                (checkout / 'profile/models.json').exists())
            # Verify and the trial (fresh cwd) both list the tag
            # via the pinned absolute executable and profile.
            self.assertGreaterEqual(
                result.stdout.count('qwen2.5-coder:14b'), 3)
            self.assertIn(f'PI_BIN={checkout}/pi', result.stdout)
            self.assertIn(
                f'PI_CODING_AGENT_DIR={checkout}/profile',
                result.stdout)
        # The doctor's own probe resolves a relative profile the
        # same way, against its working directory.
        self.assertEqual(
            doctor.resolve_pi_models_path(
                {'PI_CODING_AGENT_DIR': './profile'}),
            Path.cwd() / 'profile/models.json')

    def test_bare_pi_bin_resolved_via_path_and_pinned_absolute(self):
        # A bare PI_BIN name keeps PATH lookup, but is exported
        # absolute so the trial directory cannot lose it.
        with tempfile.TemporaryDirectory() as td:
            checkout = Path(td).resolve() / 'checkout'
            home = Path(td).resolve() / 'home'
            checkout.mkdir(parents=True)
            home.mkdir()
            self._write_pi_fixture(checkout / 'bin/pi-fixture')
            self._write_stub_harness(checkout)
            profile = checkout / 'profile'
            profile.mkdir()
            (profile / 'models.json').write_text(json.dumps(
                {'providers': {'ollama': {
                    'models': [{'id': 'qwen2.5-coder:14b'}]}}}))
            eval_cmd, _ = doctor.eval_gate_commands(
                'qwen2.5-coder:14b')
            script = '\n'.join([
                doctor.pi_verify_command('qwen2.5-coder:14b'),
                eval_cmd])
            result = self._run_shell(
                script, checkout, home,
                {'PI_BIN': 'pi-fixture',
                 'PI_CODING_AGENT_DIR': 'profile',
                 'PATH': f"{checkout}/bin:{os.environ['PATH']}"})
            self.assertEqual(result.returncode, 0,
                             result.stdout + result.stderr)
            self.assertIn(f'PI_BIN={checkout}/bin/pi-fixture',
                          result.stdout)
            self.assertIn(
                f'PI_CODING_AGENT_DIR={checkout}/profile',
                result.stdout)

    def test_unset_overrides_default_pi_and_leave_profile_unset(self):
        with tempfile.TemporaryDirectory() as td:
            checkout = Path(td).resolve() / 'checkout'
            home = Path(td).resolve() / 'home'
            checkout.mkdir(parents=True)
            self._write_pi_fixture(home / '.npm-global/bin/pi')
            registry = home / '.pi/agent/models.json'
            registry.parent.mkdir(parents=True)
            registry.write_text(json.dumps({'providers': {'ollama': {
                'models': [{'id': 'qwen2.5-coder:14b'}]}}}))
            result = self._run_shell(
                doctor.pi_verify_command('qwen2.5-coder:14b'),
                checkout, home)
            self.assertEqual(result.returncode, 0,
                             result.stdout + result.stderr)
            self.assertIn('qwen2.5-coder:14b', result.stdout)
            self.assertIn(f'PI_BIN={home}/.npm-global/bin/pi',
                          result.stdout)
            self.assertIn('PI_CODING_AGENT_DIR=<unset>',
                          result.stdout)

    def test_registration_uses_pi_coding_agent_dir_profile(self):
        with tempfile.TemporaryDirectory() as td:
            home, profile = Path(td) / 'home', Path(td) / 'profile'
            result = self._run_registration(
                home, extra_env={'PI_CODING_AGENT_DIR': str(profile)})
            self.assertEqual(result.returncode, 0, result.stderr)
            data = json.loads((profile / 'models.json').read_text())
            self.assertEqual(
                [m['id'] for m in
                 data['providers']['ollama']['models']],
                ['qwen2.5-coder:14b'])
            # The inactive default profile is not created.
            self.assertFalse((home / '.pi/agent/models.json').exists())
        self.assertEqual(
            doctor.resolve_pi_models_path(
                {'PI_CODING_AGENT_DIR': '/tmp/profile'}),
            Path('/tmp/profile/models.json'))
        self.assertEqual(
            doctor.resolve_pi_models_path({'PI_CODING_AGENT_DIR': ''}),
            Path.home() / '.pi/agent/models.json')

    def test_main_probe_reads_pi_coding_agent_dir_profile(self):
        with tempfile.TemporaryDirectory() as td:
            root, profile = Path(td) / 'repo', Path(td) / 'profile'
            (root / 'eval').mkdir(parents=True)
            (root / doctor.EVAL_SUITE_PATH).write_text('{}')
            profile.mkdir()
            (profile / 'models.json').write_text(json.dumps(
                {'providers': {'ollama': {
                    'models': [{'id': 'qwen2.5-coder:14b'}]}}}))
            with mock.patch.dict(
                    os.environ,
                    {'PI_CODING_AGENT_DIR': str(profile)}):
                checks = EvalGateTests()._main_checks(
                    root, pi_models_path='env')
            self.assertEqual(checks['pi-model']['status'], 'pass')
            self.assertIn(str(profile / 'models.json'),
                          checks['pi-model']['detail'])

    def test_registration_accepts_loopback_spellings_preserving_url(self):
        for base in ('http://localhost:11434/v1',
                     'http://localhost:11434/v1/',
                     'http://[::1]:11434/v1'):
            with tempfile.TemporaryDirectory() as td:
                home = Path(td)
                registry = home / '.pi/agent/models.json'
                registry.parent.mkdir(parents=True)
                registry.write_text(json.dumps({'providers': {
                    'ollama': {'baseUrl': base,
                               'models': [{'id': 'qwen3.5:9b'}]}}}))
                result = self._run_registration(home)
                self.assertEqual(result.returncode, 0,
                                 (base, result.stderr))
                ollama = json.loads(
                    registry.read_text())['providers']['ollama']
                self.assertEqual(ollama['baseUrl'], base)
                self.assertEqual([m['id'] for m in ollama['models']],
                                 ['qwen3.5:9b', 'qwen2.5-coder:14b'])

    def test_registration_rejects_non_local_or_malformed_endpoints(self):
        for base in ('http://localhost:9999/v1',
                     'http://localhost:11434/api',
                     'https://localhost:11434/v1',
                     'http://user@localhost:11434/v1',
                     'http://localhost:11434/v1?x=1',
                     'http://127.0.0.1.evil.example:11434/v1',
                     11434):
            with tempfile.TemporaryDirectory() as td:
                home = Path(td)
                registry = home / '.pi/agent/models.json'
                registry.parent.mkdir(parents=True)
                original = json.dumps({'providers': {'ollama': {
                    'baseUrl': base, 'models': []}}})
                registry.write_text(original)
                result = self._run_registration(home)
                self.assertNotEqual(result.returncode, 0, base)
                self.assertIn('nothing written', result.stderr)
                self.assertEqual(registry.read_text(), original)

    def test_failed_registration_write_leaves_registry_intact(self):
        # Devin's repro: a file-size limit just above the original
        # registry must not truncate it into invalid JSON.
        try:
            import resource, signal
        except ImportError:
            self.skipTest('resource limits unavailable')
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            registry = home / '.pi/agent/models.json'
            registry.parent.mkdir(parents=True)
            original = json.dumps({'providers': {'ollama': {
                'baseUrl': 'http://localhost:11434/v1',
                'models': [{'id': 'qwen3.5:9b',
                            'name': 'x' * 3000}]}}}, indent=2)
            registry.write_text(original)
            limit = len(original.encode()) + 32

            def cap_file_size():
                signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
                resource.setrlimit(resource.RLIMIT_FSIZE,
                                   (limit, limit))
            result = self._run_registration(home,
                                            preexec=cap_file_size)
            self.assertNotEqual(result.returncode, 0, result.stdout)
            self.assertIn('original registry unchanged',
                          result.stderr)
            self.assertEqual(registry.read_text(), original)
            json.loads(registry.read_text())  # still valid JSON
            self.assertEqual(
                [p.name for p in registry.parent.iterdir()],
                ['models.json'])  # no temp file left behind

    def test_registration_follows_symlink_and_preserves_mode(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            shared = home / 'shared' / 'models.json'
            shared.parent.mkdir(parents=True)
            shared.write_text(json.dumps({'providers': {'ollama': {
                'baseUrl': 'http://127.0.0.1:11434/v1',
                'models': [{'id': 'qwen3.5:9b'}]}}}))
            os.chmod(shared, 0o640)
            registry = home / '.pi/agent/models.json'
            registry.parent.mkdir(parents=True)
            registry.symlink_to(shared)
            result = self._run_registration(home)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(registry.is_symlink())
            self.assertEqual(os.stat(shared).st_mode & 0o777, 0o640)
            models = json.loads(
                shared.read_text())['providers']['ollama']['models']
            self.assertEqual([m['id'] for m in models],
                             ['qwen3.5:9b', 'qwen2.5-coder:14b'])

    def test_main_reads_pi_registry(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / 'eval').mkdir()
            (root / doctor.EVAL_SUITE_PATH).write_text('{}')
            registry = root / 'models.json'
            registry.write_text(json.dumps({'providers': {'ollama': {
                'models': [{'id': 'qwen3.5:9b'}]}}}))
            checks = EvalGateTests()._main_checks(
                root, pi_models_path=registry)
            self.assertEqual(checks['pi-model']['status'], 'warn')
            self.assertIn('register the exact tag',
                          checks['eval-gate']['fix'])
            registry.write_text(json.dumps({'providers': {'ollama': {
                'models': [{'id': 'qwen2.5-coder:14b'}]}}}))
            checks = EvalGateTests()._main_checks(
                root, pi_models_path=registry)
            self.assertEqual(checks['pi-model']['status'], 'pass')
            self.assertNotIn('register the exact tag',
                             checks['eval-gate']['fix'])


if __name__ == '__main__':
    unittest.main()
