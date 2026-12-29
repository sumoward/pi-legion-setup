"""SB-24 housekeeping: verified backups, safe rotation, turns-only clean-up."""
import contextlib
import datetime
import io
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from switchboard import housekeeping
from switchboard.housekeeping import (
    BACKUP_PREFIX, BackupError, KEEP_BACKUPS, TURN_RETENTION_SEC,
    backup, prune_turns, run,
)
from switchboard.ledger import Ledger

BASE = 1_700_000_000.0  # fixed epoch so stamp names are deterministic


def hour(n):
    """Epoch n hours after BASE, for distinct backup stamps."""
    return BASE + n * 3600.0


def row_count(ledger_path, table):
    conn = sqlite3.connect(str(ledger_path))
    try:
        return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    finally:
        conn.close()


class HousekeepingCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.ledger = Ledger(root / "ledger.db")
        self.backup_dir = root / "backups"

    def tearDown(self):
        self.ledger.close()
        self.tmp.cleanup()

    def populate(self):
        task = self.ledger.create_task("c1", "paul", "Fix the thing")
        task2 = self.ledger.create_task("c2", "claude", "Review the PR")
        self.ledger.add_event(task["id"], "progress", "Started work")
        self.ledger.add_turn("s1", "brian", "hello")
        self.ledger.add_turn("s1", "paul", "hi Brian")
        self.ledger.add_cost(task["id"], provider="basalt", model="qwen4",
                             usd=None)
        return task, task2

    def stamps(self):
        return sorted(p.name for p in self.backup_dir.glob(f"{BACKUP_PREFIX}*.db"))

    def backdate(self, table, when):
        """Set created on every row of a table (raw SQL, like the ledger tests)."""
        with self.ledger._lock:
            self.ledger._conn.execute(
                f"UPDATE {table} SET created=?", (when,))

    def backdate_turn(self, turn, when):
        with self.ledger._lock:
            self.ledger._conn.execute(
                "UPDATE turns SET created=? WHERE id=?", (when, turn["id"]))


class TestCopyPassesIntegrity(HousekeepingCase):
    def test_copy_opens_and_passes_integrity_check(self):
        self.populate()
        path = backup(self.ledger, backup_dir=self.backup_dir, now=hour(1))
        expected = (BACKUP_PREFIX + datetime.datetime.fromtimestamp(
            hour(1), datetime.timezone.utc).strftime("%Y%m%d-%H%M%S") + ".db")
        self.assertEqual(path.name, expected)
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            for table in ("tasks", "events", "turns", "costs"):
                self.assertEqual(
                    row_count(path, table),
                    row_count(self.ledger.path, table),
                    f"row count mismatch in {table}")
        finally:
            conn.close()


class TestFailedCopyKeepsOldOnes(HousekeepingCase):
    def make_good_backups(self, count=2):
        for i in range(count):
            backup(self.ledger, backup_dir=self.backup_dir, now=hour(i))
        return self.stamps()

    def test_backup_failure_keeps_old_backups_and_leaves_no_partial(self):
        old = self.make_good_backups(2)
        with mock.patch.object(housekeeping, "_copy",
                               side_effect=sqlite3.OperationalError("disk I/O error")):
            with self.assertRaises(BackupError):
                backup(self.ledger, backup_dir=self.backup_dir, now=hour(5))
        self.assertEqual(self.stamps(), old)          # both old copies intact
        self.assertEqual(len(list(self.backup_dir.iterdir())), 2)  # no partial file

    def test_integrity_failure_keeps_old_backups_and_leaves_no_partial(self):
        old = self.make_good_backups(2)
        with mock.patch.object(housekeeping, "_integrity_check",
                               return_value="corrupt"):
            with self.assertRaises(BackupError):
                backup(self.ledger, backup_dir=self.backup_dir, now=hour(5))
        self.assertEqual(self.stamps(), old)
        self.assertEqual(len(list(self.backup_dir.iterdir())), 2)

    def test_new_copy_survives_a_clock_that_went_back(self):
        for i in range(KEEP_BACKUPS):
            backup(self.ledger, backup_dir=self.backup_dir, now=hour(10 + i))
        path = backup(self.ledger, backup_dir=self.backup_dir, now=hour(1))
        self.assertTrue(path.exists())
        self.assertEqual(len(self.stamps()), KEEP_BACKUPS)

    def test_failure_in_the_same_second_keeps_the_first_copy(self):
        old = self.make_good_backups(1)
        with mock.patch.object(housekeeping, "_integrity_check",
                               return_value="corrupt"):
            with self.assertRaises(BackupError):
                backup(self.ledger, backup_dir=self.backup_dir, now=hour(0))
        self.assertEqual(self.stamps(), old)

    def test_copy_cut_short_by_a_crash_never_counts_as_a_backup(self):
        def killed(source, target):
            Path(target).write_text("half a copy")
            raise KeyboardInterrupt
        with mock.patch.object(housekeeping, "_copy", side_effect=killed):
            with self.assertRaises(KeyboardInterrupt):
                backup(self.ledger, backup_dir=self.backup_dir, now=hour(0))
        self.assertEqual(self.stamps(), [])
        backup(self.ledger, backup_dir=self.backup_dir, now=hour(1))
        self.assertEqual(len(list(self.backup_dir.iterdir())), 1)

    def test_rotation_keeps_newest_14_and_touches_nothing_else(self):
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        decoys = ["notes.txt", "ledger-backup.txt", "ledger.db"]
        for name in decoys:
            (self.backup_dir / name).write_text("keep me")
        for i in range(16):
            backup(self.ledger, backup_dir=self.backup_dir, now=hour(i))
        kept = self.stamps()
        self.assertEqual(len(kept), KEEP_BACKUPS)
        # the two oldest runs (hour 0 and 1) rotated away, newest kept
        expected = [f"{BACKUP_PREFIX}{datetime.datetime.fromtimestamp(
            hour(i), datetime.timezone.utc).strftime('%Y%m%d-%H%M%S')}.db"
            for i in range(2, 16)]
        self.assertEqual(kept, expected)
        for name in decoys:
            self.assertTrue((self.backup_dir / name).exists(),
                            f"decoy {name} was deleted")


class TestOnlyTurnsAreDeleted(HousekeepingCase):
    def test_old_turns_go_and_no_other_table_is_touched(self):
        _, task = self.populate()
        self.ledger.create_task("c3", "pi", "Old approved work")
        old = BASE - TURN_RETENTION_SEC - 86400  # more than 90 days old
        # tasks, events and turns have created; costs/approvals store no age,
        # so they simply must be untouched regardless.
        for table in ("tasks", "events", "turns"):
            self.backdate(table, old)
        # a recent turn and a recent cost must survive
        fresh_turn = self.ledger.add_turn("s2", "brian", "still here")
        self.backdate_turn(fresh_turn, hour(0))
        self.ledger.add_cost(task["id"], usd=0.0, basis="free tier")

        deleted = prune_turns(self.ledger, now=hour(0))
        self.assertEqual(deleted, 2)                  # both old turns went

        with self.ledger._lock:
            turns = self.ledger._conn.execute(
                "SELECT text FROM turns").fetchall()
        self.assertEqual([t["text"] for t in turns], ["still here"])
        # every other table is byte-identical regardless of age
        for table, expected in (("tasks", 3), ("events", 1),
                                ("approvals", 0), ("costs", 2)):
            self.assertEqual(row_count(self.ledger.path, table), expected,
                             f"{table} changed during clean-up")

    def test_turn_exactly_at_cutoff_is_kept(self):
        now = hour(0)
        cutoff = now - TURN_RETENTION_SEC
        at_line = self.ledger.add_turn("s", "brian", "right at the line")
        self.backdate_turn(at_line, cutoff)
        over = self.ledger.add_turn("s", "brian", "one second over")
        self.backdate_turn(over, cutoff - 1)
        deleted = prune_turns(self.ledger, now=now)
        self.assertEqual(deleted, 1)                  # only the older one went
        with self.ledger._lock:
            texts = [r["text"] for r in self.ledger._conn.execute(
                "SELECT text FROM turns")]
        self.assertEqual(texts, ["right at the line"])

    def test_empty_ledger_is_a_no_op(self):
        self.assertEqual(prune_turns(self.ledger, now=hour(0)), 0)


class TestRunSummary(HousekeepingCase):
    def test_run_backs_up_and_prunes(self):
        self.populate()
        old_turn = self.ledger.add_turn("old", "brian", "from long ago")
        self.backdate_turn(old_turn, hour(0) - TURN_RETENTION_SEC - 1)
        summary = run(self.ledger, backup_dir=self.backup_dir, now=hour(0))
        self.assertTrue(summary["ok"])
        self.assertTrue(Path(summary["backup"]).exists())
        self.assertEqual(summary["turns_pruned"], 1)
        self.assertIsNone(summary["error"])

    def test_run_reports_failed_backup_but_still_prunes(self):
        self.populate()
        with mock.patch.object(housekeeping, "_copy",
                               side_effect=sqlite3.OperationalError("boom")):
            summary = run(self.ledger, backup_dir=self.backup_dir, now=hour(0))
        self.assertFalse(summary["ok"])
        self.assertIn("boom", summary["error"])
        self.assertIsNone(summary["backup"])
        self.assertEqual(summary["turns_pruned"], 0)  # fresh turns survive


class TestCommand(HousekeepingCase):
    def call(self, *args):
        with contextlib.redirect_stdout(io.StringIO()):
            return housekeeping.main([*map(str, args), "--backup-dir",
                                      str(self.backup_dir)])

    def test_exit_code_tells_the_timer_whether_it_worked(self):
        self.assertEqual(self.call(self.ledger.path), 0)
        with mock.patch.object(housekeeping, "_copy",
                               side_effect=sqlite3.OperationalError("boom")):
            self.assertEqual(self.call(self.ledger.path), 1)

    def test_a_file_that_is_not_a_ledger_is_left_alone(self):
        other = Path(self.tmp.name) / "other.db"
        conn = sqlite3.connect(other)
        conn.execute("CREATE TABLE mine (x)")
        conn.commit()
        conn.close()
        empty = Path(self.tmp.name) / "empty.db"
        empty.touch()
        text = Path(self.tmp.name) / "notes.txt"
        text.write_text("not a database, just some longer words" * 40)
        for path in (other, empty, text):
            before = path.read_bytes()
            self.assertEqual(self.call(path), 1, path.name)
            self.assertEqual(path.read_bytes(), before)

    def test_unusable_backup_folder_is_reported_and_clean_up_still_runs(self):
        old = self.ledger.add_turn("s", "brian", "old")
        self.backdate_turn(old, hour(0) - TURN_RETENTION_SEC - 1)
        self.backup_dir.write_text("a file, not a folder")
        summary = run(self.ledger, backup_dir=self.backup_dir, now=hour(0))
        self.assertFalse(summary["ok"])
        self.assertEqual(summary["turns_pruned"], 1)

    def test_wrong_path_fails_and_creates_nothing(self):
        wrong = Path(self.tmp.name) / "typo.db"
        self.assertEqual(self.call(wrong), 1)
        self.assertFalse(wrong.exists())
        self.assertFalse(self.backup_dir.exists())


if __name__ == "__main__":
    unittest.main()