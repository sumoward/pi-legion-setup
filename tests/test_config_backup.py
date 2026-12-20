import json
from pathlib import Path
import tempfile
import unittest

from scripts import config_backup


class ConfigBackupTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        self.backup = self.root / "wsl.json"
        self.models = self.write(".pi/agent/models.json", b'{"providers":{}}\r\n')

    def write(self, name, content):
        path = self.home / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return path

    def test_round_trip_excludes_runtime_and_platform_specific_files(self):
        tmux = self.write(".tmux.conf", b"old tmux")
        auth = self.write(".pi/agent/auth.json", b"not part of backup")
        self.write(".wslconfig", b"windows only")
        self.assertEqual(config_backup.snapshot(self.home, "wsl", self.backup), 2)
        self.assertEqual(self.backup.stat().st_mode & 0o777, 0o600)
        with self.assertRaises(FileExistsError):
            config_backup.snapshot(self.home, "wsl", self.backup)
        self.models.write_bytes(b"new")
        tmux.unlink()
        auth.write_bytes(b"unchanged by restore")
        self.assertEqual(config_backup.restore(self.home, "wsl", self.backup), 2)
        self.assertEqual(self.models.read_bytes(), b'{"providers":{}}\r\n')
        self.assertEqual(tmux.read_bytes(), b"old tmux")
        self.assertEqual(auth.read_bytes(), b"unchanged by restore")

    def test_rejects_platform_mismatch_traversal_and_malformed_payload_before_writes(self):
        config_backup.snapshot(self.home, "wsl", self.backup)
        with self.assertRaisesRegex(ValueError, "platform"):
            config_backup.restore(self.home, "windows", self.backup)
        document = json.loads(self.backup.read_text())
        self.models.write_bytes(b"keep")
        for name, value in [("../outside", "YQ=="), (".tmux.conf", "!")]:
            with self.subTest(name=name):
                self.backup.write_text(json.dumps({
                    **document, "files": {**document["files"], name: value}
                }))
                with self.assertRaises(ValueError):
                    config_backup.restore(self.home, "wsl", self.backup)
                self.assertEqual(self.models.read_bytes(), b"keep")

    def test_rejects_symlinks_on_backup_and_restore(self):
        config_backup.snapshot(self.home, "wsl", self.backup)
        outside = self.root / "outside"
        self.models.parent.rename(outside)
        self.models.parent.symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "linked"):
            config_backup.snapshot(self.home, "wsl", self.root / "next.json")
        with self.assertRaisesRegex(ValueError, "linked"):
            config_backup.restore(self.home, "wsl", self.backup)

    def test_windows_round_trip(self):
        basalt = self.write("basalt/basalt_config.json", b"baseline")
        self.assertEqual(config_backup.snapshot(self.home, "windows", self.backup), 2)
        basalt.write_bytes(b"replacement")
        self.assertEqual(config_backup.restore(self.home, "windows", self.backup), 2)
        self.assertEqual(basalt.read_bytes(), b"baseline")
