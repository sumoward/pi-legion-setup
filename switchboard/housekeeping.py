"""Backup and clean-up for the task ledger (SB-24, see switchboard/CONTRACT.md).

One SQLite file holds every task, event, approval, turn and cost, so losing it
would hurt. This module makes a timestamped copy with SQLite's own backup call
and verifies it with ``PRAGMA integrity_check`` before rotating; it also
deletes conversation turns older than 90 days. Tasks, events, approvals and
costs are never deleted here, whatever their age.

The ledger exposes no delete or raw API, so ``prune_turns`` uses
``Ledger._conn``/``Ledger._lock``/``Ledger._write`` privately: this module is
in the same package as ``ledger.py`` and must not open a second writer.

Only files matching ``ledger-backup-*.db`` are ever rotated away, and only
after a new copy has passed the integrity check. A failed copy removes the
partial file and keeps every old backup.
"""
import argparse
import datetime
import json
import sqlite3
import sys
import time
from pathlib import Path

BACKUP_PREFIX = "ledger-backup-"
KEEP_BACKUPS = 14
BACKUP_EVERY_SEC = 24 * 60 * 60
TURN_RETENTION_SEC = 90 * 24 * 60 * 60  # 90 days


class BackupError(Exception):
    """A backup copy could not be made or did not pass integrity_check."""


def _backup_dir_for(ledger, backup_dir):
    if backup_dir is not None:
        return Path(backup_dir)
    return Path(ledger.path).expanduser().parent / "backups"


def _copy(source, target_path):
    """SQLite's backup call, wrapped so tests can force a failure.

    The copy is switched out of WAL mode: a backup file is read-mostly, and
    WAL would leave -wal/-shm sidecars next to it on every open.
    """
    target = sqlite3.connect(str(target_path))
    try:
        source.backup(target)
        target.execute("PRAGMA journal_mode=DELETE")
    finally:
        target.close()


def _integrity_check(path):
    """Return the first integrity_check row of a copy, opened read-only."""
    conn = sqlite3.connect(Path(path).absolute().as_uri() + "?mode=ro", uri=True)
    try:
        return conn.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        conn.close()


def _rotate(backup_dir, new):
    """Keep ``new`` and the newest others, KEEP_BACKUPS in all.

    ``new`` is named because its stamp sorts early if the clock went back.
    Only backup-pattern files go.
    """
    copies = sorted(p for p in backup_dir.glob(f"{BACKUP_PREFIX}*.db")
                    if p.is_file() and p != new)
    for stale in copies[:-(KEEP_BACKUPS - 1)]:
        stale.unlink()


def backup(ledger, backup_dir=None, now=None):
    """Copy the ledger db to a new timestamped file and verify the copy.

    Returns the path of the verified copy. Raises ``BackupError`` on any
    failure: the partial/new file is removed, every old backup is kept and
    rotation does not run.
    """
    if ledger.path == ":memory:":
        raise BackupError("cannot back up an in-memory ledger")
    now = time.time() if now is None else now
    backup_dir = _backup_dir_for(ledger, backup_dir)
    try:
        backup_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise BackupError(f"cannot use {backup_dir}: {exc}") from exc
    stamp = datetime.datetime.fromtimestamp(
        now, datetime.timezone.utc).strftime("%Y%m%d-%H%M%S")
    dest = backup_dir / f"{BACKUP_PREFIX}{stamp}.db"
    # Not named like a backup until it is checked, so a copy cut short by a
    # crash is never counted, and one made in the same second is not lost.
    partial = backup_dir / f"{BACKUP_PREFIX}partial"
    try:
        _remove_partial(partial)
        with ledger._lock:
            _copy(ledger._conn, partial)
        result = _integrity_check(partial)
        if result != "ok":
            raise BackupError(
                f"integrity_check on the copy returned {result!r}")
        partial.replace(dest)
    except BackupError:
        _remove_partial(partial)
        raise
    except Exception as exc:
        _remove_partial(partial)
        raise BackupError(f"backup of {ledger.path} failed: {exc}") from exc
    _rotate(backup_dir, dest)
    return dest


def _remove_partial(partial):
    """Delete a failed copy and any journal sidecars, keep everything old."""
    for suffix in ("", "-journal", "-wal", "-shm"):
        Path(str(partial) + suffix).unlink(missing_ok=True)


def prune_turns(ledger, now=None):
    """Delete turns older than 90 days; only turns are ever touched.

    Uses the ledger's own lock and connection (no second writer). A turn
    exactly at the cutoff is kept (the comparison is ``<``). Returns the
    number of rows deleted; an empty or fresh ledger is a no-op.
    """
    now = time.time() if now is None else now
    cutoff = now - TURN_RETENTION_SEC
    with ledger._lock, ledger._write():
        cur = ledger._conn.execute(
            "DELETE FROM turns WHERE created < ?", (cutoff,))
        return cur.rowcount


def run(ledger, backup_dir=None, now=None):
    """Back up and clean up. Returns a small summary dict.

    A failed backup is reported in the summary (``ok=False``, ``error``) and
    old backups are kept; turn clean-up still runs.
    """
    now = time.time() if now is None else now
    summary = {"ok": False, "backup": None, "turns_pruned": 0, "error": None}
    try:
        path = backup(ledger, backup_dir=backup_dir, now=now)
        summary["ok"] = True
        summary["backup"] = str(path)
    except BackupError as exc:
        summary["error"] = str(exc)
    summary["turns_pruned"] = prune_turns(ledger, now)
    return summary


def run_if_due(ledger, backup_dir=None, now=None):
    """``run``, unless a copy was made in the last day; then None.

    Asking the files, not a timer, keeps a gateway that restarts often
    from pushing out the older copies.
    """
    now = time.time() if now is None else now
    folder = _backup_dir_for(ledger, backup_dir)
    if any(0 <= now - path.stat().st_mtime < BACKUP_EVERY_SEC
           for path in folder.glob(f"{BACKUP_PREFIX}*.db")):
        return None
    return run(ledger, backup_dir=backup_dir, now=now)


def _is_ledger(path):
    """True for an existing ledger; looks without changing the file."""
    if not Path(path).is_file():
        return False
    conn = sqlite3.connect(Path(path).absolute().as_uri() + "?mode=ro", uri=True)
    try:
        names = {row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
    except sqlite3.DatabaseError:
        return False
    finally:
        conn.close()
    return {"tasks", "events", "approvals", "turns", "costs"} <= names


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Back up and clean up a switchboard ledger.")
    parser.add_argument("ledger_path", help="path to the ledger .db file")
    parser.add_argument("--backup-dir", default=None,
                        help="where copies go (default: <ledger-dir>/backups)")
    args = parser.parse_args(argv)
    if not _is_ledger(args.ledger_path):  # Ledger() would create or alter it
        print(json.dumps({"ok": False, "error": f"no ledger at {args.ledger_path}"}))
        return 1
    from switchboard.ledger import Ledger
    ledger = Ledger(args.ledger_path)
    try:
        summary = run(ledger, backup_dir=args.backup_dir)
    finally:
        ledger.close()
    print(json.dumps(summary))
    return 0 if summary["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())