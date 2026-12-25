import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

from scripts import config_backup


ROOT = Path(__file__).resolve().parents[1]


class SetupTest(unittest.TestCase):
    def test_linux_check_requires_jq_and_reachable_ollama_unless_skipped(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            tools = home / "bin"
            tools.mkdir()
            for name in ("git", "tmux", "node", "npm", "bwrap", "socat", "python3", "curl"):
                tool = tools / name
                tool.write_text('#!/bin/sh\n' + ('exit "${CURL_EXIT:-0}"\n' if name == "curl" else 'exit 0\n'))
                tool.chmod(0o755)
            (tools / "dirname").symlink_to(shutil.which("dirname"))
            command = [shutil.which("bash"), ROOT / "linux/setup.sh", "--check"]

            def check(*args, curl_exit="0"):
                return subprocess.run([*command, *args], env=dict(os.environ, HOME=directory,
                                      PATH=str(tools), CURL_EXIT=curl_exit), cwd=home,
                                      capture_output=True, text=True, check=False)

            missing = check()
            self.assertEqual(missing.returncode, 1, missing.stderr)
            self.assertIn("Missing: jq", missing.stdout)
            (tools / "jq").symlink_to(tools / "git")
            unreachable = check(curl_exit="1")
            self.assertEqual(unreachable.returncode, 1, unreachable.stderr)
            self.assertIn("Ollama is not reachable", unreachable.stdout)
            self.assertEqual(check("--skip-ollama", curl_exit="1").returncode, 0)
            self.assertEqual(check().returncode, 0)

    def test_wsl_upgrade_checks_and_installs_supervisor_before_wrappers(self):
        launcher = (ROOT / "scripts/04-tmux-launcher.ps1").read_text(encoding="utf-8-sig")
        before_wrappers = launcher.split("$filesToDeploy = @(", 1)[0]
        self.assertIn("test -x /usr/bin/bwrap && test -x /usr/bin/socat", before_wrappers)
        self.assertIn('"supervisor/pi_supervisor.py"', before_wrappers)
        self.assertIn("install -m 0644", before_wrappers)
        self.assertIn("throw \"Failed to deploy $target\"", before_wrappers)

    def test_supervisor_timer_prepares_log_directory_before_systemctl(self):
        launcher = (ROOT / "scripts/04-tmux-launcher.ps1").read_text()
        match = re.search(r'(?m)bash -lc "([^"\n]+enable --now pi-supervisor\.timer)"', launcher)
        self.assertIsNotNone(match)
        command = 'systemctl() { [ -d "$HOME/pi-logs" ] || return 1; printf "%s\\n" "$*"; }; ' + match[1]
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            result = subprocess.run(["bash", "-c", command], env=dict(os.environ, HOME=directory),
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue((home / "pi-logs").is_dir())
            self.assertEqual(result.stdout.splitlines(),
                             ["--user daemon-reload", "--user enable --now pi-supervisor.timer"])
            (home / "pi-logs").rmdir()
            (home / "pi-logs").touch()
            result = subprocess.run(["bash", "-c", command], env=dict(os.environ, HOME=directory),
                                    capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, "")

    def test_linux_check_and_setup_require_python_for_backup(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            tools = home / "bin"
            tools.mkdir()
            for name in ("git", "tmux", "curl", "node", "npm"):
                (tools / name).symlink_to(shutil.which("true"))
            (tools / "dirname").symlink_to(shutil.which("dirname"))
            env = {**os.environ, "HOME": directory, "PATH": str(tools)}
            env.pop("PI_VERSION", None)
            cmd = [shutil.which("bash"), str(ROOT / "linux/setup.sh"), "--skip-ollama"]
            for args in ([*cmd, "--check"], cmd):
                result = subprocess.run(args, cwd=home, env=env, capture_output=True, text=True)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("Missing: python3", result.stdout)
                self.assertEqual(set(home.iterdir()), {tools})

    def test_role_compaction_and_read_only_reviewer_are_examples(self):
        roles = json.loads((ROOT / "config/pi-roles.example.json").read_text())
        self.assertEqual(set(roles), {"lead", "worker", "reviewer"})
        settings = [roles[role]["settings"]["compaction"] for role in ("lead", "worker", "reviewer")]
        self.assertTrue(all(item["enabled"] and item["reserveTokens"] > 0 for item in settings))
        lead, worker, reviewer = (item["keepRecentTokens"] for item in settings)
        self.assertGreater(lead, worker)
        self.assertGreater(worker, reviewer)
        self.assertEqual(roles["reviewer"]["args"], ["--tools", "read,grep,find,ls"])

    def test_linux_setup_from_clean_home(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            tools = home / "bin"
            tools.mkdir()
            for name, command in {
                "tmux": "echo tmux fixture",
                "bwrap": "exit 0",
                "socat": "exit 0",
                "jq": "exit 0",
                "pi": "echo 0.0.0",
                "npm": 'printf "%s\\n" "$*" >> "$HOME/npm.log"',
                "curl": 'touch "$HOME/unexpected-network"; exit 1',
            }.items():
                path = tools / name
                path.write_text(f"#!/bin/sh\n{command}\n")
                path.chmod(0o755)
            env = {**os.environ, "HOME": directory, "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}"}
            env.pop("PI_VERSION", None)
            cmd = ["bash", str(ROOT / "linux/setup.sh"), "--skip-ollama"]
            result = subprocess.run([*cmd, "--check"], cwd=home, env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("Check only: nothing changed.", result.stdout)
            self.assertEqual(set(home.iterdir()), {tools})
            result = subprocess.run(cmd, cwd=home, env={**env, "PI_VERSION": "latest"}, capture_output=True, text=True)
            self.assertEqual(result.returncode, 2, result.stdout)
            self.assertEqual(set(home.iterdir()), {tools})
            result = subprocess.run(cmd, cwd=home, env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertRegex((home / "npm.log").read_text(), r"install -g @earendil-works/pi-coding-agent@[0-9]+\.[0-9]+\.[0-9]+")
            self.assertFalse((home / "unexpected-network").exists())
            for name in ("pi-swarm.sh", "pi-worktree.sh"):
                self.assertTrue(os.access(home / name, os.X_OK))
                self.assertEqual((home / name).read_bytes(), (ROOT / "wsl" / name).read_bytes())
            self.assertEqual(
                (home / ".pi/damage-control-rules.yaml").read_bytes(),
                (ROOT / "config/damage-control-rules.yaml").read_bytes(),
            )
            for source in (ROOT / "extensions/local-templates").glob("*.ts"):
                self.assertEqual((home / ".pi/agent/extensions" / source.name).read_bytes(), source.read_bytes())
            self.assertEqual(
                (home / ".pi/agent/models.json").read_bytes(),
                (ROOT / "config/models.wsl.json").read_bytes(),
            )
            rules = home / ".pi/damage-control-rules.yaml"
            custom_rules = b"bashDenyPatterns:\n  - custom-operator-rule\n"
            rules.write_bytes(custom_rules)
            result = subprocess.run(cmd, cwd=home, env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(rules.read_bytes(), custom_rules)
            backups = list((home / ".pi-legion-backups").glob("wsl-*.json"))
            self.assertEqual(len(backups), 1)
            restored = home / "rehearsal"
            config_backup.restore(restored, "wsl", backups[0])
            self.assertEqual((restored / ".pi/damage-control-rules.yaml").read_bytes(), custom_rules)

    def test_linux_setup_requires_pi_under_its_own_prefix(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            tools = home / "bin"
            tools.mkdir()
            version = "1.2.3"
            for name, body in {
                "tmux": "echo tmux fixture",
                "bwrap": "exit 0",
                "socat": "exit 0",
                "pi": f"echo {version}",
                "npm": 'printf "%s\\n" "$*" >> "$HOME/npm.log"',
            }.items():
                tool = tools / name
                tool.write_text(f"#!/bin/sh\n{body}\n")
                tool.chmod(0o755)
            env = {**os.environ, "HOME": directory, "PI_VERSION": version, "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}"}
            cmd = ["bash", str(ROOT / "linux/setup.sh"), "--skip-ollama"]
            result = subprocess.run([*cmd, "--check"], cwd=home, env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(f"setup would install @earendil-works/pi-coding-agent@{version}", result.stdout)
            result = subprocess.run(cmd, cwd=home, env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            install = f"install -g @earendil-works/pi-coding-agent@{version}"
            self.assertIn(install, (home / "npm.log").read_text().splitlines())

            prefix = home / ".npm-global"
            cli = prefix / "lib/node_modules/@earendil-works/pi-coding-agent/dist/cli.js"
            cli.parent.mkdir(parents=True)
            cli.write_bytes((tools / "pi").read_bytes())
            cli.chmod(0o755)
            (prefix / "bin/pi").symlink_to(cli)
            result = subprocess.run([*cmd, "--check"], cwd=home, env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(f"pi: {version} in {prefix}", result.stdout)
            result = subprocess.run(cmd, cwd=home, env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((home / "npm.log").read_text().splitlines().count(install), 1)

    def test_direct_node_dependencies_and_ci_actions_are_exact(self):
        for path in ("package.json", "meeting-recorder/package.json", "plugins/pi-swarm-voice/package.json"):
            manifest = json.loads((ROOT / path).read_text())
            for group in ("dependencies", "devDependencies"):
                for name, version in manifest.get(group, {}).items():
                    with self.subTest(path=path, name=name):
                        self.assertRegex(version, r"^[0-9]+\.[0-9]+\.[0-9]+$")
        for workflow in (ROOT / ".github/workflows").glob("*.yml"):
            for action in re.findall(r"^\s*(?:- )?uses:\s+(\S+)", workflow.read_text(), flags=re.MULTILINE):
                if not action.startswith("./"):
                    self.assertRegex(action, r"@[0-9a-f]{40}$")

    def test_wsl_bootstrap_pins_extensions_and_does_not_enable_ssh_by_default(self):
        setup = (ROOT / "scripts/03-wsl-pi-tmux-ssh.ps1").read_text(encoding="utf-8-sig")
        template = setup.split("$wslSetupTemplate = @'\n")[1].split("\n'@", 1)[0]
        pins = re.findall(r'"(@[^" ]+)"', next(line for line in setup.splitlines() if line.startswith("$extensionPins")))
        self.assertEqual(len(pins), 2)
        for pin in pins:
            self.assertRegex(pin, r"^@[^@]+@[0-9]+\.[0-9]+\.[0-9]+$")
        version = re.search(r'\$PiVersion = "([0-9.]+)"', setup)[1]
        script = (
            template.replace("__SSH_KEY_B64__", "")
            .replace("__PI_VERSION__", version)
            .replace("__SKIP_NPM_EXT__", "0")
            .replace("__EXTENSION_PINS__", " ".join(pins))
        )
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            tools = home / ".npm-global/bin"
            tools.mkdir(parents=True)
            for name, command in {
                "sudo": 'printf "%s\\n" "$*" >> "$HOME/sudo.log"',
                "npm": "exit 0",
                "tmux": "echo tmux fixture",
                "pi": f'case "$1" in --version) echo {version};; list) :;; install) echo "$2" >> "$HOME/extensions";; esac',
            }.items():
                tool = tools / name
                tool.write_text(f"#!/bin/sh\n{command}\n")
                tool.chmod(0o755)
            env = {**os.environ, "HOME": directory, "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}"}
            result = subprocess.run(["bash", "-c", script], cwd=home, env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((home / "extensions").read_text().splitlines(), [f"npm:{pin}" for pin in pins])
            sudo_log = (home / "sudo.log").read_text()
            self.assertIn("python3 bubblewrap socat", sudo_log)
            self.assertNotIn("ssh", sudo_log)
            self.assertFalse((home / ".ssh").exists())

    def test_stock_ollama_templates_target_only_ipv4_loopback(self):
        for platform in ("windows", "wsl"):
            template = json.loads((ROOT / f"config/models.{platform}.json").read_text())
            self.assertEqual(template["providers"]["ollama"]["baseUrl"], "http://127.0.0.1:11434/v1")
