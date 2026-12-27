"""Verify launcher argument handling without starting a real Herdr or Whisper service."""
import os
import pathlib
import shutil
import struct
import subprocess
import tempfile
import unittest
import wave

ROOT = pathlib.Path(__file__).resolve().parents[1]
# Windows PowerShell from WSL treats the temporary script fixtures as remote UNC files.
POWERSHELL = shutil.which("pwsh") or (shutil.which("powershell.exe") if os.name == "nt" else None)


class TestAudioGeneratorTest(unittest.TestCase):
    def test_wav_generator_writes_valid_stereo_pcm_without_overwriting(self):
        with tempfile.TemporaryDirectory() as directory:
            output = pathlib.Path(directory) / "test clip.wav"
            command = [ROOT / "create-test-audio.sh", output]
            result = subprocess.run(command, capture_output=True, text=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)
            with wave.open(str(output), "rb") as wav:
                self.assertEqual(wav.getparams()[:5], (2, 2, 44100, 44100 * 600, "NONE"))
                first = wav.readframes(12)
                left, right = struct.unpack_from("<hh", first, 4 * 10)
                self.assertGreater(left, 0)
                self.assertEqual(left, -right)
                wav.setpos(wav.getnframes() - 1)
                self.assertEqual(len(wav.readframes(2)), 4)
                self.assertEqual(output.stat().st_size, 44 + wav.getnframes() * 4)
            result = subprocess.run(command, capture_output=True, text=True, timeout=15)
            self.assertNotEqual(result.returncode, 0)
            with wave.open(str(output), "rb") as wav:
                self.assertEqual(wav.readframes(12), first)


@unittest.skipUnless(POWERSHELL, "Native PowerShell is required (Windows interop from WSL is unsupported)")
class WindowsSetupLauncherTest(unittest.TestCase):
    def test_wsl_install_distinguishes_failure_from_manual_followup(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            installer = root / "02-install-wsl-ubuntu.ps1"
            shutil.copyfile(ROOT / "scripts" / installer.name, installer)
            (root / "lib").mkdir()
            (root / "lib/Common.ps1").write_text("""
function Refresh-SessionPath {}
function Write-StepHeader {}
function Write-CheckResult {
    param($Name, $Status, $Detail)
    Write-Host "[$Status] ${Name}: $Detail"
}
function Test-IsAdmin { $true }
function Test-WslUbuntuInstalled { $script:installed -eq $true }
function Test-WslUbuntuInitialized { $false }
function wsl {
    if ($args[0] -eq '--install') {
        $script:installed = $env:UBUNTU_REGISTERED -eq 'true'
        if ($env:WSL_INSTALL_OUTPUT) { Write-Error $env:WSL_INSTALL_OUTPUT }
        $global:LASTEXITCODE = [int]$env:WSL_INSTALL_EXIT
    }
}
""")
            cases = (
                (0, "", False, 10, "Ubuntu package installed."),
                (3010, "", False, 10, "Restart Windows to continue."),
                (1, "Changes will not be effective until the system is rebooted.",
                 False, 10, "Restart Windows to continue."),
                (23, "", True, 10, "Ubuntu is registered and awaiting first launch."),
                (23, "Download failed.", False, 1, "Exited with code 23."),
            )
            for code, message, registered, expected_exit, expected_detail in cases:
                with self.subTest(code=code, message=message, registered=registered):
                    result = subprocess.run(
                        [POWERSHELL, "-NoProfile", "-File", installer],
                        capture_output=True, text=True, timeout=15,
                        env=dict(os.environ, WSL_INSTALL_EXIT=str(code),
                                 WSL_INSTALL_OUTPUT=message, UBUNTU_REGISTERED=str(registered).lower()),
                    )
                    output = result.stdout + result.stderr
                    self.assertEqual(result.returncode, expected_exit, output)
                    self.assertIn(expected_detail, output)
                    self.assertIn(message, output)
                    self.assertEqual("MANUAL STEP REQUIRED:" in output, expected_exit == 10, output)

    def test_repo_verifier_checks_json_without_converting_keys_to_properties(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            (root / "tests").mkdir()
            (root / "scripts/lib").mkdir(parents=True)
            verifier = root / "tests/Verify-Repo.ps1"
            shutil.copyfile(ROOT / "tests" / verifier.name, verifier)
            shutil.copyfile(ROOT / "scripts/lib/Common.ps1", root / "scripts/lib/Common.ps1")
            for name in ("first.sh", "second.sh"):
                (root / name).write_bytes(b"#!/bin/sh\n")
            (root / "lock.json").write_text('{"packages":{"":{}}}')
            fixture = root / "fixture.json"
            for content, expected_exit in ((b"{}", 0), (b"", 1), (b'{"key":NaN}', 1),
                                           (b'{"key":}', 1), (b"\xef\xbb\xbf{}", 1)):
                with self.subTest(content=content):
                    fixture.write_bytes(content)
                    result = subprocess.run(
                        [POWERSHELL, "-NoProfile", "-File", verifier],
                        capture_output=True, text=True, timeout=20,
                    )
                    output = result.stdout + result.stderr
                    self.assertEqual(result.returncode, expected_exit, output)
                    self.assertRegex(output, r"\[PASS\] JSON/NoBOM: [/\\]?lock\.json")
                    status = "PASS" if expected_exit == 0 else "FAIL"
                    self.assertRegex(output, rf"\[{status}\] JSON/NoBOM: [/\\]?fixture\.json")

    def test_step_05_status_controls_setup_success(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            shutil.copyfile(ROOT / "RUN-ALL.ps1", root / "RUN-ALL.ps1")
            scripts = root / "scripts"
            (scripts / "lib").mkdir(parents=True)
            (scripts / "lib/Common.ps1").write_text("""
function Refresh-SessionPath {}
function Write-StepHeader {}
function Write-CheckResult {}
function Test-WslUbuntuInstalled { $true }
function Test-WslUbuntuInitialized { $true }
function Get-WslUbuntuName { 'Ubuntu' }
function Invoke-WslBash { $global:LASTEXITCODE = 0 }
function py.exe { $global:LASTEXITCODE = 0 }
""")
            (scripts / "config_backup.py").touch()
            for name in ("01-check", "03-wsl-pi-tmux-ssh", "04-tmux-launcher"):
                (scripts / f"{name}.ps1").write_text("exit 0\n")
            (scripts / "05-verify.ps1").write_text(
                'Write-Host "Verification fixture ran"\nexit ([int]$env:VERIFY_EXIT)\n'
            )
            for verify_exit, skip, expected_exit in ((0, False, 0), (1, False, 1), (1, True, 0)):
                with self.subTest(verify_exit=verify_exit, skip=skip):
                    command = [POWERSHELL, "-NoProfile", "-File", root / "RUN-ALL.ps1"]
                    if skip:
                        command.append("-SkipVerify")
                    result = subprocess.run(command, capture_output=True, text=True, timeout=15,
                                            env=dict(os.environ, VERIFY_EXIT=str(verify_exit)))
                    output = result.stdout + result.stderr
                    self.assertEqual(result.returncode, expected_exit, output)
                    self.assertEqual("Verification fixture ran" in output, not skip, output)
                    self.assertEqual("All steps finished!" in output, expected_exit == 0, output)


class HerdrLauncherTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = pathlib.Path(directory.name)
        self.launcher = self.path / "herdr-launch.sh"
        shutil.copy2(ROOT / "bin" / self.launcher.name, self.launcher)
        self.binary = self.path / "herdr"
        self.binary.write_text('#!/bin/bash\nprintf "%s\\n" "${HERDR_CONFIG_PATH:-}" "$@"\n')
        self.binary.chmod(0o755)
        self.env = os.environ.copy()
        self.env.pop("HERDR_CONFIG_PATH", None)

    def launch(self, *args):
        return subprocess.run([self.launcher, *args], capture_output=True, text=True,
                              env=self.env, timeout=5)

    def test_default_and_positional_session(self):
        for args, session in (([], "view-wall"), (["custom"], "custom")):
            result = self.launch(*args)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.splitlines(), ["", "--session", session])

    def test_named_session_and_config_override(self):
        config = self.path / "my config.toml"
        config.touch()
        result = self.launch("--session", "custom", "-c", str(config))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [str(config), "--session", "custom"])

    def test_missing_session_argument_is_rejected(self):
        result = self.launch("--session")
        self.assertEqual(result.returncode, 2)
        self.assertIn("needs a session name", result.stderr)

    def test_version_uses_installed_binary_and_fails_if_missing(self):
        result = self.launch("--version")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ["", "--version"])
        self.binary.unlink()
        self.assertEqual(self.launch("--version").returncode, 2)
        self.assertEqual(self.launch("--help").returncode, 0)


class WhisperLauncherTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = pathlib.Path(directory.name)
        python = path / "python3"
        python.write_text('#!/bin/bash\nprintf "%s\\n" "$@"\n')
        python.chmod(0o755)
        self.env = {"PATH": os.pathsep.join((str(path), os.defpath))}

    def launch(self, **variables):
        return subprocess.run(["bash", ROOT / "config/services/run-all.sh"],
                              capture_output=True, text=True,
                              env=self.env | variables, timeout=5)

    def test_missing_token_is_rejected(self):
        env = os.environ.copy()
        env.pop("WHISPER_AUTH_TOKEN", None)
        result = subprocess.run(["bash", ROOT / "config/services/run-all.sh"],
                                capture_output=True, text=True, env=env, timeout=5)
        self.assertEqual(result.returncode, 2)
        self.assertIn("WHISPER_AUTH_TOKEN env var must be set", result.stderr)

    def test_short_token_is_rejected_before_startup(self):
        result = self.launch(WHISPER_AUTH_TOKEN="x" * 31)
        self.assertEqual(result.returncode, 2)
        self.assertIn("WHISPER_AUTH_TOKEN env var must be set", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_disallowed_or_invalid_host_is_rejected_before_startup(self):
        outside_cgnat = [f"100.{second}.1.1" for second in (63, 128)]
        for host in ("0.0.0.0", "127.example.invalid", "127.0.0.256", *outside_cgnat):
            with self.subTest(host=host):
                result = self.launch(WHISPER_AUTH_TOKEN="x" * 32, WHISPER_PROXY_HOST=host)
                self.assertEqual(result.returncode, 2)
                self.assertIn("WHISPER_PROXY_HOST must be", result.stderr)
                self.assertEqual(result.stdout, "")

    def test_allowed_hosts_and_defaults_are_forwarded(self):
        cgnat_edges = [f"100.{second}.1.1" for second in (64, 127)]
        for host in ("", "localhost", "127.1.2.3", *cgnat_edges):
            with self.subTest(host=host):
                result = self.launch(WHISPER_AUTH_TOKEN="x" * 32, WHISPER_PROXY_HOST=host)
                self.assertEqual(result.returncode, 0, result.stderr)
                script, *args = result.stdout.splitlines()
                self.assertEqual(pathlib.Path(script).resolve(), ROOT / "scripts/whisper_proxy.py")
                self.assertEqual(args, ["--host", host or "127.0.0.1", "--port", "8766",
                                        "--upstream", "http://127.0.0.1:8765"])
