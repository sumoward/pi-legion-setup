"""Task ledger for the switchboard (SB-01, see switchboard/CONTRACT.md).

SQLite in WAL mode behind one writer lock, so tasks, events, turns and costs
survive a dropped call, a killed process or a crash. Schema version lives in
``PRAGMA user_version``; migrations run in order on open.

Rows are returned as plain dicts. Timestamps are epoch seconds (REAL), which
keeps age/week arithmetic (housekeeping, cost reports) timezone-safe at the
call site. ``usd`` is NULL when unproven, never 0; an explicit 0.0 means a
proven-free cost.

Stored free text (titles, prompts, summaries, links, turns, cost basis) is
passed through ``swarm-history/redaction.py`` before it is written. That
folder is not an importable package (hyphenated name, modules import each
other top-level), so it is loaded by file path. If it cannot be loaded the
ledger refuses to store text rather than store it unredacted.
"""
import hashlib
import importlib.util
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path

TASK_STATES = (
    "queued", "running", "blocked", "awaiting_approval",
    "done", "failed", "cancelled", "unknown",
)
TERMINAL_STATES = ("done", "failed", "cancelled")
SCHEMA_VERSION = 2

_UNSET = object()
_redact_line = None


def _redact(text):
    """Redact stored text; fail closed if the redaction module is missing."""
    global _redact_line
    if text is None:
        return None
    if _redact_line is None:
        path = Path(__file__).resolve().parent.parent / "swarm-history" / "redaction.py"
        spec = importlib.util.spec_from_file_location("switchboard_redaction", path)
        if spec is None or spec.loader is None:
            raise RuntimeError(f"cannot load redaction rules from {path}")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _redact_line = module.redact_line
    return _redact_line(str(text))


_SCHEMA_V1 = """
CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY,
    client_id TEXT NOT NULL UNIQUE,
    lane TEXT NOT NULL,
    title TEXT NOT NULL,
    prompt TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL DEFAULT 'queued'
        CHECK (state IN ('queued','running','blocked','awaiting_approval',
                         'done','failed','cancelled','unknown')),
    external_id TEXT,
    created REAL NOT NULL,
    updated REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    task_id INTEGER NOT NULL REFERENCES tasks(id),
    kind TEXT NOT NULL,
    summary TEXT NOT NULL,
    link TEXT,
    created REAL NOT NULL,
    spoken_at REAL
);
CREATE TABLE IF NOT EXISTS approvals (
    id INTEGER PRIMARY KEY,
    task_id INTEGER NOT NULL REFERENCES tasks(id),
    action TEXT NOT NULL,
    target TEXT NOT NULL,
    digest TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'pending',
    expires REAL,
    decided_by TEXT,
    decided_at REAL
);
CREATE TABLE IF NOT EXISTS turns (
    id INTEGER PRIMARY KEY,
    session TEXT NOT NULL,
    speaker TEXT NOT NULL,
    lane TEXT,
    text TEXT NOT NULL,
    created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS costs (
    id INTEGER PRIMARY KEY,
    task_id INTEGER NOT NULL REFERENCES tasks(id),
    provider TEXT,
    model TEXT,
    units REAL,
    unit TEXT,
    usd REAL,
    basis TEXT
);
CREATE INDEX IF NOT EXISTS events_pending ON events(spoken_at, id);
CREATE INDEX IF NOT EXISTS events_task ON events(task_id, id);
CREATE INDEX IF NOT EXISTS tasks_state ON tasks(state, lane);
CREATE INDEX IF NOT EXISTS turns_created ON turns(created);
"""

# v2 adds the event-key table (SB-18): a lane event is stored once per
# (task id, key). Only a sha256 of the key is stored, never its text.
_SCHEMA_V2 = """
CREATE TABLE IF NOT EXISTS event_keys (
    task_id INTEGER NOT NULL REFERENCES tasks(id),
    key_hash TEXT NOT NULL,
    PRIMARY KEY (task_id, key_hash)
);
"""

# Migration scripts keyed by the version they produce.
_MIGRATIONS = {1: _SCHEMA_V1, 2: _SCHEMA_V2}


class Ledger:
    """One SQLite file, WAL, one writer lock. Safe to share across threads."""

    def __init__(self, path):
        self.path = str(path)
        if self.path != ":memory:":
            self.path = str(Path(self.path).expanduser())
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            self.path, check_same_thread=False, isolation_level=None, timeout=5.0)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            # FULL (not NORMAL): a committed task must survive a kill/power cut.
            self._conn.execute("PRAGMA synchronous=FULL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.execute("PRAGMA busy_timeout=5000")
            self._migrate()

    def _migrate(self):
        version = self._conn.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise RuntimeError(
                f"ledger schema v{version} is newer than this code (v{SCHEMA_VERSION})")
        while version < SCHEMA_VERSION:
            version += 1
            # Idempotent DDL, user_version set last: a crash mid-migration
            # simply re-runs it on next open. (executescript commits any
            # open transaction, so it cannot sit inside _write().)
            self._conn.executescript(_MIGRATIONS[version])
            self._conn.execute(f"PRAGMA user_version={version}")

    @contextmanager
    def _write(self):
        """Short immediate transaction; caller must hold the lock."""
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self._conn.execute("ROLLBACK")
            raise
        else:
            self._conn.execute("COMMIT")

    def close(self):
        with self._lock:
            self._conn.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # -- tasks -----------------------------------------------------------

    def create_task(self, client_id, lane, title, prompt="", state="queued",
                    external_id=None):
        """Create a task, or return the existing one for a known client_id.

        Idempotent: a repeat (reconnect, retry) returns the original row
        unchanged and creates nothing.
        """
        if state not in TASK_STATES:
            raise ValueError(f"unknown task state: {state!r}")
        if not client_id:
            raise ValueError("client_id is required")
        now = time.time()
        with self._lock, self._write():
            self._conn.execute(
                "INSERT INTO tasks (client_id, lane, title, prompt, state,"
                " external_id, created, updated) VALUES (?,?,?,?,?,?,?,?)"
                " ON CONFLICT(client_id) DO NOTHING",
                (str(client_id), str(lane), _redact(title), _redact(prompt or ""),
                 state, external_id, now, now))
            row = self._conn.execute(
                "SELECT * FROM tasks WHERE client_id=?", (str(client_id),)).fetchone()
        return dict(row)

    def get_task(self, task_id):
        if not 0 < task_id < 2 ** 63:   # more than the table can hold
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        return dict(row) if row else None

    def set_state(self, task_id, state, external_id=_UNSET):
        """Move a task to `state`; optionally record the lane's external id."""
        if state not in TASK_STATES:
            raise ValueError(f"unknown task state: {state!r}")
        with self._lock, self._write():
            if external_id is _UNSET:
                cur = self._conn.execute(
                    "UPDATE tasks SET state=?, updated=? WHERE id=?",
                    (state, time.time(), task_id))
            else:
                cur = self._conn.execute(
                    "UPDATE tasks SET state=?, external_id=?, updated=? WHERE id=?",
                    (state, external_id, time.time(), task_id))
            if cur.rowcount == 0:
                raise KeyError(f"no task {task_id!r}")
            row = self._conn.execute(
                "SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        return dict(row)

    def move_open_task(self, task_id, state):
        """``set_state`` for what a poll reported, which may be old: a
        task finished or cancelled meanwhile is never reopened."""
        with self._lock:
            now = self.get_task(task_id)["state"]
            if now != state and now not in TERMINAL_STATES:
                self.set_state(task_id, state)

    def open_tasks(self, lane=None):
        """Tasks not done/failed/cancelled (unknown counts as open), oldest first."""
        sql = ("SELECT * FROM tasks WHERE state NOT IN (?,?,?)")
        args = list(TERMINAL_STATES)
        if lane is not None:
            sql += " AND lane=?"
            args.append(str(lane))
        sql += " ORDER BY id"
        with self._lock:
            rows = self._conn.execute(sql, args).fetchall()
        return [dict(r) for r in rows]

    # -- events ----------------------------------------------------------

    def add_event(self, task_id, kind, summary, link=None, key=None):
        """Store an event; with ``key``, store it at most once per task.

        ``key`` identifies the happening (a lane event's stable key):
        its sha256 is stored, never its text, and the key row is written
        in the same transaction as the event, so a failed write leaves
        no key behind and the event is not lost. Returns None when that
        (task_id, key) was already stored. Without a key the behaviour
        is exactly as before: every call stores a row.
        """
        if not kind:
            raise ValueError("event kind is required")
        key_hash = (hashlib.sha256(str(key).encode("utf-8")).hexdigest()
                    if key is not None else None)
        with self._lock, self._write():
            if key_hash is not None:
                seen = self._conn.execute(
                    "SELECT 1 FROM event_keys WHERE task_id=? AND key_hash=?",
                    (task_id, key_hash)).fetchone()
                if seen is not None:
                    return None
            cur = self._conn.execute(
                "INSERT INTO events (task_id, kind, summary, link, created)"
                " VALUES (?,?,?,?,?)",
                (task_id, str(kind), _redact(summary), _redact(link), time.time()))
            row = self._conn.execute(
                "SELECT * FROM events WHERE id=?", (cur.lastrowid,)).fetchone()
            if key_hash is not None:
                self._conn.execute(
                    "INSERT INTO event_keys (task_id, key_hash) VALUES (?,?)",
                    (task_id, key_hash))
        return dict(row)

    def pending_events(self, limit=None):
        """Unspoken events, oldest first, with the task's lane and title."""
        sql = ("SELECT e.*, t.lane AS lane, t.title AS task_title FROM events e"
               " JOIN tasks t ON t.id = e.task_id"
               " WHERE e.spoken_at IS NULL ORDER BY e.id")
        args = []
        if limit is not None:
            sql += " LIMIT ?"
            args.append(int(limit))
        with self._lock:
            rows = self._conn.execute(sql, args).fetchall()
        return [dict(r) for r in rows]

    def last_question(self, task_id):
        """The task's newest question event, heard or not, or None."""
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM events WHERE task_id=? AND kind='question'"
                " ORDER BY id DESC LIMIT 1", (task_id,)).fetchone()
        return dict(row) if row else None

    def mark_spoken(self, event_ids):
        """Mark one event id or an iterable of them spoken. Returns rows changed.

        Already-spoken events keep their first spoken_at, so a repeat call
        changes nothing.
        """
        if isinstance(event_ids, int):
            event_ids = [event_ids]
        ids = list(event_ids)
        if not ids:
            return 0
        with self._lock, self._write():
            cur = self._conn.execute(
                "UPDATE events SET spoken_at=? WHERE spoken_at IS NULL"
                f" AND id IN ({','.join('?' * len(ids))})",
                [time.time(), *ids])
            return cur.rowcount

    # -- turns and costs ---------------------------------------------------

    def add_turn(self, session, speaker, text, lane=None):
        with self._lock, self._write():
            cur = self._conn.execute(
                "INSERT INTO turns (session, speaker, lane, text, created)"
                " VALUES (?,?,?,?,?)",
                (str(session), str(speaker), lane, _redact(text), time.time()))
            row = self._conn.execute(
                "SELECT * FROM turns WHERE id=?", (cur.lastrowid,)).fetchone()
        return dict(row)

    def add_cost(self, task_id, provider=None, model=None, units=None, unit=None,
                 usd=None, basis=None):
        """Record a cost. `usd=None` (the default) stays NULL: unproven.

        Pass an explicit 0.0 only for a proven-free cost.
        """
        if usd is not None and not 0 <= usd < float("inf"):
            raise ValueError("usd must be a real amount, not negative")
        if usd == 0 and not basis:
            raise ValueError("a zero cost needs its basis; leave it unknown")
        with self._lock, self._write():
            cur = self._conn.execute(
                "INSERT INTO costs (task_id, provider, model, units, unit, usd, basis)"
                " VALUES (?,?,?,?,?,?,?)",
                (task_id, provider, model, units, unit, usd, _redact(basis)))
            row = self._conn.execute(
                "SELECT * FROM costs WHERE id=?", (cur.lastrowid,)).fetchone()
        return dict(row)

    # -- summary -----------------------------------------------------------

    def summary(self, lanes=None):
        """Counts by state plus cost totals, optionally narrowed to lane(s).

        `known_usd` sums proven costs only and is None when none are proven;
        unproven costs are counted in `unknown_costs`, never added as zero.
        """
        if lanes is None:
            task_filter = joined_filter = ""
            args = []
        else:
            if isinstance(lanes, str):
                lanes = [lanes]
            args = [str(lane) for lane in lanes]
            marks = ",".join("?" * len(args))
            task_filter = f" WHERE lane IN ({marks})" if args else " WHERE 0"
            joined_filter = f" AND t.lane IN ({marks})" if args else " AND 0"
        with self._lock:
            by_state = {state: 0 for state in TASK_STATES}
            for row in self._conn.execute(
                    f"SELECT state, COUNT(*) AS n FROM tasks{task_filter} GROUP BY state",
                    args):
                by_state[row["state"]] = row["n"]
            pending = self._conn.execute(
                "SELECT COUNT(*) FROM events e JOIN tasks t ON t.id = e.task_id"
                f" WHERE e.spoken_at IS NULL{joined_filter}", args).fetchone()[0]
            cost = self._conn.execute(
                "SELECT SUM(c.usd) AS known,"
                " SUM(CASE WHEN c.usd IS NULL THEN 1 ELSE 0 END) AS unknown"
                " FROM costs c JOIN tasks t ON t.id = c.task_id WHERE 1"
                f"{joined_filter}", args).fetchone()
        return {
            "tasks": sum(by_state.values()),
            "by_state": by_state,
            "open": sum(n for s, n in by_state.items() if s not in TERMINAL_STATES),
            "pending_events": pending,
            "known_usd": cost["known"],          # None when nothing is proven
            "unknown_costs": cost["unknown"] or 0,
        }
