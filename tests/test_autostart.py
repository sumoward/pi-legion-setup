import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


class TestAutostartSetup(unittest.TestCase):
    def test_dashboard_systemd_unit_is_loopback_and_persistent(self):
        unit = (REPO / 'supervisor' / 'systemd' / 'pi-swarm-dashboard.service').read_text()
        self.assertIn('swarm-history/server.py --host 127.0.0.1 --port 8790', unit)
        self.assertIn('Restart=always', unit)
        self.assertIn('WantedBy=default.target', unit)
        self.assertNotIn('0.0.0.0', unit)

    def test_shell_scripts_pass_bash_syntax_check(self):
        for rel in ('wsl/install-systemd-autostart.sh', 'scripts/dell-omarchy-autostart.sh'):
            res = subprocess.run(['bash', '-n', str(REPO / rel)], capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, f'{rel}: {res.stderr}')

    def test_wsl_systemd_installer_dry_run_and_stubbed_install(self):
        script = REPO / 'wsl' / 'install-systemd-autostart.sh'
        with tempfile.TemporaryDirectory() as tmp:
            env = {**os.environ, 'HOME': tmp, 'XDG_CONFIG_HOME': f'{tmp}/.config'}
            dry = subprocess.run(['bash', str(script), '--dry-run'], env=env,
                                 capture_output=True, text=True)
            self.assertEqual(dry.returncode, 0, dry.stderr)
            self.assertIn('pi-swarm-dashboard.service', dry.stdout)
            self.assertIn('pi-status-api.service', dry.stdout)

            # Stub systemctl & loginctl so install runs safely off-Legion.
            bin_dir = Path(tmp) / 'bin'
            bin_dir.mkdir()
            calls_log = Path(tmp) / 'calls.log'
            for tool in ('systemctl', 'loginctl'):
                p = bin_dir / tool
                p.write_text(
                    '#!/usr/bin/env bash\n'
                    f'echo "{tool} $*" >> "{calls_log}"\n'
                    'if [[ "$*" == *"is-active"* ]]; then echo active; exit 0; fi\n'
                    'if [[ "$*" == *"show-user"* ]]; then echo yes; exit 0; fi\n'
                    'exit 0\n'
                )
                p.chmod(p.stat().st_mode | stat.S_IXUSR)

            env['PATH'] = f'{bin_dir}:' + env.get('PATH', '')
            res = subprocess.run(['bash', str(script)], env=env,
                                 capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, res.stderr)
            user_dir = Path(tmp) / '.config' / 'systemd' / 'user'
            self.assertTrue((user_dir / 'pi-swarm-dashboard.service').is_file())
            self.assertTrue((user_dir / 'pi-status-api.service').is_file())
            calls = calls_log.read_text()
            self.assertIn('systemctl --user daemon-reload', calls)
            self.assertIn('systemctl --user enable --now pi-swarm-dashboard.service', calls)
            self.assertIn('systemctl --user enable --now pi-status-api.service', calls)

            un = subprocess.run(['bash', str(script), '--uninstall'], env=env,
                                capture_output=True, text=True)
            self.assertEqual(un.returncode, 0, un.stderr)
            self.assertFalse((user_dir / 'pi-swarm-dashboard.service').exists())
            self.assertTrue((user_dir / 'pi-status-api.service').is_file())
            self.assertIn('systemctl --user disable --now pi-swarm-dashboard.service',
                          calls_log.read_text())

            un_all = subprocess.run(['bash', str(script), '--uninstall', '--all'], env=env,
                                    capture_output=True, text=True)
            self.assertEqual(un_all.returncode, 0, un_all.stderr)
            self.assertFalse((user_dir / 'pi-status-api.service').exists())

    def test_dell_omarchy_autostart_dry_run_and_verify(self):
        script = REPO / 'scripts' / 'dell-omarchy-autostart.sh'
        with tempfile.TemporaryDirectory() as tmp:
            plugin_dir = Path(tmp) / '.local' / 'share' / 'omarchy' / 'plugins' / 'omarchy-world-clock'
            plugin_dir.mkdir(parents=True)
            env = {
                **os.environ,
                'HOME': tmp,
                'XDG_CONFIG_HOME': f'{tmp}/.config',
                'XDG_DATA_HOME': f'{tmp}/.local/share',
                'XDG_STATE_HOME': f'{tmp}/.local/state',
            }
            dry = subprocess.run(['bash', str(script), '--dry-run'], env=env,
                                 capture_output=True, text=True)
            self.assertEqual(dry.returncode, 0, dry.stderr)
            self.assertIn('omarchy-world-clock', dry.stdout)
            self.assertFalse((Path(tmp) / '.local' / 'state' / 'omarchy-autostart' / 'latest.log').exists())

            ver = subprocess.run(['bash', str(script), '--verify'], env=env,
                                 capture_output=True, text=True)
            self.assertEqual(ver.returncode, 0, ver.stderr)
            self.assertTrue((Path(tmp) / '.local' / 'state' / 'omarchy-autostart' / 'latest.log').is_file())

    def test_legion_autostart_ps1_invokes_systemd_services_setup(self):
        ps1 = (REPO / 'scripts' / 'legion-autostart.ps1').read_text()
        self.assertIn('wsl/install-systemd-autostart.sh', ps1)
        self.assertIn('pi-swarm-dashboard.service', ps1)
        self.assertIn('pi-status-api.service', ps1)


if __name__ == '__main__':
    unittest.main()
