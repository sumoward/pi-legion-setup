"""SB-22 start-on-boot: the installer, the units and the guide.

Everything runs against a temporary HOME with a stub ``systemctl``
that fails, so the SYSTEMD_USER=UNAVAILABLE path is exercised
deterministically without real systemd. No network, no sleeping.

Machine and tailnet names are scanned for by joining fragments, so
this file itself never spells one out; the at-sign pattern is written
with ``\\x40`` for the same reason.
"""
import hashlib
import os
import re
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
INSTALLER = REPO / "switchboard" / "install.sh"
UNITS = (REPO / "supervisor" / "systemd" / "pi-switchboard.service",
         REPO / "supervisor" / "systemd" / "pi-speech.service")
GUIDE = REPO / "docs" / "SWITCHBOARD.md"
FILES = (*UNITS, INSTALLER, GUIDE, REPO / "tests" / "test_sb_install.py")


def _j(*parts):
    return "".join(parts)


# Banned machine/tailnet names, assembled so this file stays clean.
FORBIDDEN = [_j("ga", "ming"), _j("le", "gion"), _j("om", "archy"),
             _j("su", "mow"), _j("su", "mom"), _j("lati", "tude"),
             _j(".ts.", "net")]
USER_AT_HOST = re.compile(r"[A-Za-z0-9._%+-]+\x40[A-Za-z0-9.-]+")


def snapshot(root: Path):
    """rel path -> (md5, mtime_ns) for every file under root."""
    out = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            st = p.stat()
            out[p.relative_to(root).as_posix()] = (
                hashlib.md5(p.read_bytes()).hexdigest(), st.st_mtime_ns)
    return out


def run_install(home: Path, stub: Path, *args):
    """Run the installer with a stub systemctl that always fails.

    The stub lives outside ``home`` so snapshots of the home stay
    honest about what the installer itself changed.
    """
    systemctl = stub / "systemctl"
    systemctl.write_text("#!/bin/sh\nexit 1\n")
    systemctl.chmod(0o755)
    env = dict(os.environ)
    env["HOME"] = str(home)
    env.pop("XDG_CONFIG_HOME", None)
    env["PATH"] = f"{stub}{os.pathsep}{env['PATH']}"
    return subprocess.run(["bash", str(INSTALLER), *args], env=env,
                          capture_output=True, text=True, cwd=REPO)


def env_file(home: Path) -> Path:
    return home / ".config" / "switchboard" / "switchboard.env"


def token_of(home: Path) -> str:
    for line in env_file(home).read_text().splitlines():
        if line.startswith("SWITCHBOARD_DEVICE_TOKEN="):
            return line.split("=", 1)[1]
    raise AssertionError("no device token in the env file")


class TmpHomeCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name)
        self.stub = Path(tempfile.mkdtemp(prefix="sb22-stub-"))
        self.addCleanup(shutil.rmtree, self.stub, True)


class TestDryRunChangesNothing(TmpHomeCase):
    def test_dry_run_leaves_home_untouched(self):
        before = snapshot(self.home)
        proc = run_install(self.home, self.stub, "--dry-run")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("DRY_RUN=1", proc.stdout)
        self.assertEqual(snapshot(self.home), before)
        self.assertFalse(env_file(self.home).exists())

    def test_uninstall_dry_run_leaves_home_untouched(self):
        before = snapshot(self.home)
        proc = run_install(self.home, self.stub, "--uninstall", "--dry-run")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("DRY_RUN=1", proc.stdout)
        self.assertEqual(snapshot(self.home), before)


class TestSecondRunChangesNothing(TmpHomeCase):
    def test_real_run_twice(self):
        first = run_install(self.home, self.stub)
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertIn("SYSTEMD_USER=UNAVAILABLE", first.stdout)
        snap1 = snapshot(self.home)
        self.assertTrue(env_file(self.home).exists())
        token1 = token_of(self.home)
        self.assertGreater(len(token1), 10)

        second = run_install(self.home, self.stub)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(snapshot(self.home), snap1)  # md5 + mtime identical
        self.assertEqual(token_of(self.home), token1)  # token preserved
        speech = (self.home / ".config/switchboard/pi-speech.env")
        self.assertEqual(stat.S_IMODE(speech.stat().st_mode), 0o600)
        self.assertRegex(speech.read_text(), r"^VOICE_TOKEN=\S{20,}\n$")
        self.assertNotIn(token1, speech.read_text())  # two separate secrets
        for u in ("pi-switchboard.service", "pi-speech.service"):
            self.assertIn(f"UNIT={u} unchanged (skipped)", second.stdout)


class TestNoMachineOrTailnetNames(unittest.TestCase):
    def test_banned_names_absent_from_all_five_files(self):
        for path in FILES:
            text = path.read_text().lower()
            for term in FORBIDDEN:
                self.assertNotIn(term, text, f"{path.name}: {term}")
            self.assertIsNone(USER_AT_HOST.search(text), path.name)

    def test_guide_allows_only_the_prose_word(self):
        guide = GUIDE.read_text().lower()
        self.assertIn(_j("d", "ell"), guide)  # required by the job prompt
        for path in FILES:
            if path == GUIDE:
                continue
            self.assertNotIn(_j("d", "ell"), path.read_text().lower(),
                             path.name)


class TestShape(TmpHomeCase):
    def test_units_have_the_right_shape(self):
        gateway, speech = (p.read_text() for p in UNITS)
        self.assertIn("switchboard.gateway", gateway)
        self.assertIn("--host 127.0.0.1", gateway)  # loopback only
        self.assertIn("pi-speech", speech)
        for text in (gateway, speech):
            self.assertIn("WantedBy=default.target", text)
            self.assertIn("EnvironmentFile=-%h/.config/switchboard/"
                          "pi-speech.env", text)
        self.assertIn("switchboard.env", gateway)
        self.assertNotIn("switchboard.env", speech)  # not its business
        # Both sides name the same loopback port, and the engine its data.
        self.assertIn("SWITCHBOARD_SPEECH_URL=http://127.0.0.1:8794", gateway)
        self.assertIn("HOST=127.0.0.1 PORT=8794", speech)
        self.assertIn("serve --data %h/.local/share/pi-speech", speech)

    def test_dry_run_says_what_is_missing_for_voice(self):
        proc = run_install(self.home, self.stub, "--dry-run")
        self.assertIn("would not enable pi-speech.service", proc.stdout)
        binary = self.home / ".local/bin/pi-speech"
        binary.parent.mkdir(parents=True)
        binary.write_text("#!/bin/sh\n")
        binary.chmod(0o755)
        (self.home / ".local/share/pi-speech").mkdir(parents=True)
        proc = run_install(self.home, self.stub, "--dry-run")
        self.assertNotIn("would not enable pi-speech.service", proc.stdout)

    def test_env_file_is_private_and_token_stays_out_of_the_repo(self):
        proc = run_install(self.home, self.stub)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        env = env_file(self.home)
        self.assertEqual(stat.S_IMODE(env.stat().st_mode), 0o600)
        token = token_of(self.home)
        self.assertNotIn(token, proc.stdout + proc.stderr)
        for path in REPO.rglob("*"):
            if not path.is_file() or ".git" in path.parts \
                    or "node_modules" in path.parts:
                continue
            self.assertNotIn(token.encode(), path.read_bytes(), str(path))

    def test_uninstall_removes_units_keeps_token(self):
        self.assertEqual(run_install(self.home, self.stub).returncode, 0)
        unit_dst = self.home / ".config" / "systemd" / "user"
        self.assertTrue((unit_dst / "pi-switchboard.service").is_file())

        proc = run_install(self.home, self.stub, "--uninstall")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("UNINSTALLED=pi-switchboard.service", proc.stdout)
        self.assertIn("UNINSTALLED=pi-speech.service", proc.stdout)
        self.assertFalse((unit_dst / "pi-switchboard.service").exists())
        self.assertFalse((unit_dst / "pi-speech.service").exists())
        self.assertTrue(env_file(self.home).is_file())   # token kept

    def test_token_gets_its_own_line(self):
        env = env_file(self.home)
        env.parent.mkdir(parents=True)
        env.write_text("EXTRA=1")  # no newline at the end
        self.assertEqual(run_install(self.home, self.stub).returncode, 0)
        self.assertEqual(env.read_text().splitlines()[0], "EXTRA=1")
        self.assertGreater(len(token_of(self.home)), 10)

    def test_a_skipped_gateway_is_a_failure(self):
        for name, body in (("systemctl", "exit 0"), ("loginctl", "echo yes"),
                           ("curl", "exit 0")):
            (self.stub / name).write_text(f"#!/bin/sh\n{body}\n")
            (self.stub / name).chmod(0o755)
        proc = run_install(self.home, self.stub)
        if "pi-switchboard.service enable skipped" in proc.stdout:
            self.assertEqual(proc.returncode, 1)
        else:  # websockets is installed here
            self.assertNotIn("switchboard.service enable", proc.stdout)

    def test_guide_covers_the_six_things(self):
        guide = GUIDE.read_text().lower()
        for section in ("## start", "## stop", "## health",
                        "## private access through tailscale serve",
                        "## moving", "## going back"):
            self.assertIn(section, guide)
        self.assertIn("tailscale serve", guide)

    def test_installer_syntax(self):
        proc = subprocess.run(["bash", "-n", str(INSTALLER)],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)


if __name__ == "__main__":
    unittest.main()
