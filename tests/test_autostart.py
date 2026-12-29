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
        for rel in (
            'wsl/install-systemd-autostart.sh',
            'wsl/ensure-swarm-wall.sh',
            'scripts/dell-omarchy-autostart.sh',
        ):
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

    def test_wsl_systemd_installer_rejects_check_with_uninstall(self):
        script = REPO / 'wsl' / 'install-systemd-autostart.sh'
        with tempfile.TemporaryDirectory() as tmp:
            env = {**os.environ, 'HOME': tmp, 'XDG_CONFIG_HOME': f'{tmp}/.config'}
            unit = Path(tmp) / '.config' / 'systemd' / 'user' / 'pi-swarm-dashboard.service'
            unit.parent.mkdir(parents=True)
            unit.write_text('existing dashboard unit\n')
            res = subprocess.run(['bash', str(script), '--check', '--uninstall'],
                                 env=env, capture_output=True, text=True)
            self.assertEqual(res.returncode, 2, res.stderr)
            self.assertIn('--uninstall --dry-run', res.stderr)
            self.assertEqual(unit.read_text(), 'existing dashboard unit\n')

    def test_wsl_systemd_installer_rejects_all_without_uninstall(self):
        script = REPO / 'wsl' / 'install-systemd-autostart.sh'
        with tempfile.TemporaryDirectory() as tmp:
            env = {**os.environ, 'HOME': tmp, 'XDG_CONFIG_HOME': f'{tmp}/.config'}
            res = subprocess.run(['bash', str(script), '--all'],
                                 env=env, capture_output=True, text=True)
            self.assertEqual(res.returncode, 2, res.stderr)
            self.assertIn('--all requires --uninstall', res.stderr)

    def test_wsl_systemd_installer_skips_inactive_units_on_healthy_ports(self):
        script = REPO / 'wsl' / 'install-systemd-autostart.sh'
        units = {8790: 'pi-swarm-dashboard.service', 8791: 'pi-status-api.service'}
        for port, unit in units.items():
            with self.subTest(port=port), tempfile.TemporaryDirectory() as tmp:
                bin_dir = Path(tmp) / 'bin'
                bin_dir.mkdir()
                calls = Path(tmp) / 'calls.log'
                env = {
                    **os.environ, 'HOME': tmp, 'XDG_CONFIG_HOME': f'{tmp}/.config',
                    'PATH': f'{bin_dir}:' + os.environ['PATH'],
                }
                stubs = {
                    'systemctl': f'echo "systemctl $*" >> "{calls}"\n'
                                 '[[ "$2" != is-active ]]\n',
                    'loginctl': 'echo yes\n',
                    'curl': f'[[ "$*" == "--noproxy * -fsS --max-time 2 '
                            f'http://127.0.0.1:{port}/api/health" ]]\n',
                }
                for tool, body in stubs.items():
                    path = bin_dir / tool
                    path.write_text('#!/usr/bin/env bash\n' + body)
                    path.chmod(path.stat().st_mode | stat.S_IXUSR)
                res = subprocess.run(['bash', str(script)], env=env,
                                     capture_output=True, text=True)
                self.assertEqual(res.returncode, 0, res.stderr)
                self.assertIn(f'UNIT={unit} enabled_for_boot (start skipped: port {port} '
                              'already served)', res.stdout)
                systemctl_calls = calls.read_text()
                self.assertIn(f'systemctl --user enable {unit}', systemctl_calls.splitlines())
                self.assertNotIn(f'--user enable --now {unit}', systemctl_calls)
                for other in units.values():
                    if other != unit:
                        self.assertIn(f'--user enable --now {other}', systemctl_calls)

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
        self.assertIn('wsl/ensure-swarm-wall.sh', ps1)
        self.assertIn('swarm-history/peer_link.py', ps1)
        self.assertIn('pi-swarm-dashboard.service', ps1)
        self.assertIn('pi-status-api.service', ps1)
        self.assertIn('--wall --peer-link --with-supervisor', ps1)
        # A failed model must not stop WSL, SSH, the dashboards or the queue.
        self.assertNotIn('elseif ($exitCode -eq 0)', ps1)

    def test_wsl_boot_script_continues_when_the_backend_is_down(self):
        ps1 = (REPO / 'scripts' / 'legion-autostart.ps1').read_text()
        script = ps1.split("$wslBootScript = @'\n", 1)[1].split("\n'@", 1)[0]
        script = (script.replace('@BACKEND_URL@', 'http://127.0.0.1:1/health').replace('@CURL_FLAGS@', '-fsS')
                  .replace('@BACKEND_PROFILE@', 'basalt').replace('@BACKEND_MODEL@', 'basalt/qwen4'))
        with tempfile.TemporaryDirectory() as tmp:
            wsl = Path(tmp) / 'code' / 'pi-legion-setup' / 'wsl'
            wsl.mkdir(parents=True)
            for name in ('ensure-swarm-wall.sh', 'install-systemd-autostart.sh'):
                (wsl / name).write_text(f'echo "RAN {name} $*"\n')
            result = subprocess.run(['bash', '-c', script], env={**os.environ, 'HOME': tmp},
                                    capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('WSL_BACKEND=DOWN', result.stdout)
        self.assertNotIn('RAN ensure-swarm-wall.sh', result.stdout)
        self.assertIn('RAN install-systemd-autostart.sh --wall --peer-link --with-supervisor --backend basalt',
                      result.stdout)

    def test_queue_unit_uses_the_checkout_and_the_selected_backend(self):
        unit = (REPO / 'supervisor/systemd/pi-supervisor.service').read_text()
        self.assertIn('%h/code/pi-legion-setup/supervisor/pi-supervisor.sh once', unit)
        self.assertLess(unit.index('Environment=PI_LOCAL_PROFILE'), unit.index('EnvironmentFile=-'))

    def test_wsl_keepalive_task_has_no_time_limit_and_can_be_removed(self):
        install = (REPO / 'scripts/install-wsl-keepalive.ps1').read_text()
        self.assertIn('--exec sleep infinity', install)
        self.assertIn('ExecutionTimeLimit ([TimeSpan]::Zero)', install)
        self.assertIn('PiLegionWslKeepAlive', (REPO / 'scripts/uninstall-autostart.ps1').read_text())

    def test_wall_and_peer_link_systemd_units(self):
        wall_unit = (REPO / 'supervisor' / 'systemd' / 'pi-swarm-wall.service').read_text()
        self.assertIn('ensure-swarm-wall.sh --watch', wall_unit)
        self.assertIn('KillMode=process', wall_unit)
        self.assertIn('Restart=always', wall_unit)
        self.assertIn('WantedBy=default.target', wall_unit)

        peer_svc = (REPO / 'supervisor' / 'systemd' / 'pi-peer-link.service').read_text()
        self.assertIn('swarm-history/peer_link.py probe', peer_svc)
        peer_timer = (REPO / 'supervisor' / 'systemd' / 'pi-peer-link.timer').read_text()
        self.assertIn('OnUnitActiveSec=120s', peer_timer)
        self.assertIn('WantedBy=timers.target', peer_timer)

    def test_wsl_systemd_installer_wall_peer_link_and_no_duplicate_dashboard(self):
        script = REPO / 'wsl' / 'install-systemd-autostart.sh'
        with tempfile.TemporaryDirectory() as tmp:
            user_dir = Path(tmp) / '.config' / 'systemd' / 'user'
            user_dir.mkdir(parents=True)
            # Simulate existing Legion pi-dashboard.service on :8790
            (user_dir / 'pi-dashboard.service').write_text('[Unit]\nDescription=Existing\n')

            bin_dir = Path(tmp) / 'bin'
            bin_dir.mkdir()
            calls = Path(tmp) / 'calls.log'
            for tool in ('systemctl', 'loginctl'):
                p = bin_dir / tool
                p.write_text(
                    '#!/usr/bin/env bash\n'
                    f'echo "{tool} $*" >> "{calls}"\n'
                    'if [[ "$*" == *"is-active"* ]]; then echo active; exit 0; fi\n'
                    'if [[ "$*" == *"show-user"* ]]; then echo yes; exit 0; fi\n'
                    'exit 0\n'
                )
                p.chmod(p.stat().st_mode | stat.S_IXUSR)

            env = {
                **os.environ,
                'HOME': tmp,
                'XDG_CONFIG_HOME': f'{tmp}/.config',
                'PATH': f'{bin_dir}:' + os.environ['PATH'],
            }
            res = subprocess.run(
                ['bash', str(script), '--wall', '--peer-link', '--backend', 'ollama'],
                env=env, capture_output=True, text=True,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertFalse((user_dir / 'pi-swarm-dashboard.service').exists())
            self.assertTrue((user_dir / 'pi-swarm-wall.service').is_file())
            self.assertTrue((user_dir / 'pi-peer-link.service').is_file())
            self.assertTrue((user_dir / 'pi-peer-link.timer').is_file())
            env_file = Path(tmp) / '.config' / 'pi-swarm' / 'autostart.env'
            self.assertIn('PI_LOCAL_PROFILE=ollama', env_file.read_text())
            self.assertIn('systemctl --user restart pi-swarm-wall.service', calls.read_text())

            un = subprocess.run(
                ['bash', str(script), '--uninstall', '--wall', '--peer-link'],
                env=env, capture_output=True, text=True,
            )
            self.assertEqual(un.returncode, 0, un.stderr)
            self.assertFalse((user_dir / 'pi-swarm-wall.service').exists())
            self.assertFalse((user_dir / 'pi-peer-link.timer').exists())
            self.assertTrue((user_dir / 'pi-dashboard.service').is_file())

    def test_wall_waits_for_basalt_to_load_its_model(self):
        script = REPO / 'wsl' / 'ensure-swarm-wall.sh'
        for body, state in (('{"status": "ok", "loaded": false}', 'DOWN'), ('{"status": "ok", "loaded": true}', 'OK')):
            with self.subTest(state), tempfile.TemporaryDirectory() as tmp:
                for name, code in (('curl', f"echo '{body}'"), ('tmux', 'exit 1')):
                    stub = Path(tmp) / name
                    stub.write_text(f'#!/usr/bin/env bash\n{code}\n')
                    stub.chmod(0o755)
                # The script puts ~/.local/bin and ~/.npm-global/bin first, so keep HOME empty.
                env = {**os.environ, 'HOME': tmp, 'XDG_CONFIG_HOME': f'{tmp}/.config', 'PATH': f"{tmp}:{os.environ['PATH']}"}
                result = subprocess.run(['bash', str(script), '--check', '--backend', 'basalt'], env=env,
                                        capture_output=True, text=True)
                self.assertIn(f'WALL_BACKEND={state} (basalt)', result.stdout)

    def test_ensure_swarm_wall_once_and_already_running(self):
        script = REPO / 'wsl' / 'ensure-swarm-wall.sh'
        with tempfile.TemporaryDirectory() as tmp:
            bin_dir = Path(tmp) / 'bin'
            bin_dir.mkdir()
            marker = Path(tmp) / 'tmux-running'
            started_log = Path(tmp) / 'swarm-started.log'

            tmux_stub = bin_dir / 'tmux'
            tmux_stub.write_text(
                '#!/usr/bin/env bash\n'
                f'if [[ "$1" == "has-session" ]]; then [[ -f "{marker}" ]]; exit $?; fi\n'
                f'if [[ "$1" == "list-windows" ]]; then [[ -f "{marker}" ]] && cat "{marker}"; exit 0; fi\n'
                f'if [[ "$1" == "kill-session" ]]; then rm -f "{marker}"; exit 0; fi\n'
                'exit 0\n'
            )
            tmux_stub.chmod(tmux_stub.stat().st_mode | stat.S_IXUSR)

            curl_stub = bin_dir / 'curl'
            curl_stub.write_text('#!/usr/bin/env bash\nexit 0\n')
            curl_stub.chmod(curl_stub.stat().st_mode | stat.S_IXUSR)

            swarm_stub = Path(tmp) / 'pi-swarm.sh'
            swarm_stub.write_text(
                '#!/usr/bin/env bash\n'
                f'echo "profile=${{PI_LOCAL_PROFILE}} model=${{PI_LEAD_MODEL}} args=$*" >> "{started_log}"\n'
                f'if [[ "$1" == "start" ]]; then\n'
                '  # Spawn a background child (like tmux server) to verify fd 9 is NOT inherited.\n'
                '  sleep 5 </dev/null >/dev/null 2>&1 &\n'
                f'  printf "wall\\nops\\n" > "{marker}"\n'
                'fi\n'
                'exit 0\n'
            )

            env = {
                **os.environ,
                'HOME': tmp,
                'XDG_CONFIG_HOME': f'{tmp}/.config',
                'XDG_STATE_HOME': f'{tmp}/.local/state',
                'XDG_RUNTIME_DIR': tmp,
                'PATH': f'{bin_dir}:' + os.environ['PATH'],
            }
            first = subprocess.run(
                ['bash', str(script), '--once', '--backend', 'ollama', '--wait-seconds', '1'],
                env=env, capture_output=True, text=True,
            )
            self.assertEqual(first.returncode, 0, first.stderr)
            self.assertIn('TMUX_ACTION=STARTED backend=ollama', first.stdout)
            self.assertIn('profile=ollama model=ollama/qwen3.5:9b args=start', started_log.read_text())

            second = subprocess.run(
                ['bash', str(script), '--once', '--backend', 'ollama', '--wait-seconds', '1'],
                env=env, capture_output=True, text=True, timeout=5,
            )
            self.assertEqual(second.returncode, 0, second.stderr)
            self.assertIn('TMUX_ACTION=ALREADY_RUNNING backend=ollama', second.stdout)

            # Missing wall window (only ops left) must trigger recovery.
            marker.write_text('ops\n')
            recovered = subprocess.run(
                ['bash', str(script), '--once', '--backend', 'ollama', '--wait-seconds', '1'],
                env=env, capture_output=True, text=True, timeout=5,
            )
            self.assertEqual(recovered.returncode, 0, recovered.stderr)
            self.assertIn('TMUX_ACTION=STARTED backend=ollama', recovered.stdout)

            # Explicit kill-all sentinel (scoped per session) prevents --watch from relaunching.
            marker.unlink(missing_ok=True)
            user = os.environ.get('USER') or str(os.getuid())
            sentinel = Path(tmp) / f'pi-swarm-wall-stopped-{user}-pi'
            sentinel.touch()
            watch_env = {**env, 'PI_WALL_WATCH_INTERVAL_SEC': '1'}
            proc = subprocess.Popen(
                ['bash', str(script), '--watch', '--backend', 'ollama', '--wait-seconds', '1'],
                env=watch_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            try:
                import time
                time.sleep(1.5)
                proc.terminate()
                proc.wait(timeout=5)
            finally:
                if proc.poll() is None:
                    proc.kill()
            self.assertFalse(marker.exists(), '--watch must not relaunch after explicit kill-all')

    def test_install_and_uninstall_autostart_support_unattended_mode(self):
        install_ps1 = (REPO / 'scripts' / 'install-autostart.ps1').read_text()
        self.assertIn('[switch]$Unattended', install_ps1)
        self.assertIn('New-ScheduledTaskTrigger -AtStartup', install_ps1)
        self.assertIn('tailscale set --unattended', install_ps1)
        self.assertIn('LogonType S4U', install_ps1)

        uninstall_ps1 = (REPO / 'scripts' / 'uninstall-autostart.ps1').read_text()
        self.assertIn('[switch]$DisableTailscaleUnattended', uninstall_ps1)
        self.assertIn('tailscale set --unattended=false', uninstall_ps1)


if __name__ == '__main__':
    unittest.main()
