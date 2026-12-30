"""SB-01 task ledger: idempotency, durability, concurrency, unknown costs."""
import hashlib
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

from switchboard.ledger import Ledger, TASK_STATES

REPO = Path(__file__).resolve().parent.parent


class LedgerCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = str(Path(self.tmp.name) / "ledger.db")
        self.ledger = Ledger(self.path)

    def tearDown(self):
        self.ledger.close()
        self.tmp.cleanup()

    def raw(self, sql, args=()):
        conn = sqlite3.connect(self.path)
        try:
            return conn.execute(sql, args).fetchall()
        finally:
            conn.close()


class TestTasks(LedgerCase):
    def test_same_client_id_twice_returns_one_task(self):
        first = self.ledger.create_task("c1", "paul", "Fix the thing", prompt="do it")
        again = self.ledger.create_task("c1", "claude", "Different title")
        self.assertEqual(first["id"], again["id"])
        self.assertEqual(again["lane"], "paul")          # original row unchanged
        self.assertEqual(again["title"], "Fix the thing")
        self.assertEqual(self.raw("SELECT COUNT(*) FROM tasks"), [(1,)])
        other = self.ledger.create_task("c2", "paul", "Another")
        self.assertNotEqual(other["id"], first["id"])

    def test_states_and_open_tasks(self):
        ids = {}
        for i, state in enumerate(TASK_STATES):
            task = self.ledger.create_task(f"c{i}", "pi", state)
            ids[state] = self.ledger.set_state(task["id"], state)["id"]
        open_states = {t["state"] for t in self.ledger.open_tasks()}
        self.assertEqual(open_states, set(TASK_STATES) - {"done", "failed", "cancelled"})
        self.assertEqual(len(self.ledger.open_tasks(lane="pi")), len(open_states))
        self.assertEqual(self.ledger.open_tasks(lane="claude"), [])
        with self.assertRaises(ValueError):
            self.ledger.set_state(ids["queued"], "exploded")
        with self.assertRaises(ValueError):
            self.ledger.create_task("cx", "pi", "x", state="exploded")
        with self.assertRaises(KeyError):
            self.ledger.set_state(999999, "done")

    def test_set_state_records_external_id_and_keeps_it(self):
        task = self.ledger.create_task("c1", "paul", "x")
        task = self.ledger.set_state(task["id"], "running", external_id="ext-1")
        self.assertEqual(task["external_id"], "ext-1")
        task = self.ledger.set_state(task["id"], "done")
        self.assertEqual(task["external_id"], "ext-1")
        self.assertGreaterEqual(task["updated"], task["created"])

    def test_schema_wal_and_version(self):
        self.assertEqual(self.raw("PRAGMA journal_mode"), [("wal",)])
        self.assertEqual(self.raw("PRAGMA user_version"), [(2,)])
        tables = {r[0] for r in self.raw(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertTrue(
            {"tasks", "events", "approvals", "turns", "costs",
             "event_keys"} <= tables)

    def test_reopen_keeps_tasks(self):
        task = self.ledger.create_task("c1", "pi", "survive")
        self.ledger.close()
        self.ledger = Ledger(self.path)
        self.assertEqual(self.ledger.get_task(task["id"])["title"], "survive")
        self.assertEqual(self.ledger.create_task("c1", "pi", "dupe")["id"], task["id"])


class TestDurability(LedgerCase):
    def test_killed_process_loses_no_committed_task(self):
        code = (
            "import sys, time\n"
            "from switchboard.ledger import Ledger\n"
            "led = Ledger(sys.argv[1])\n"
            "led.create_task('kill-me', 'pi', 'committed before the kill')\n"
            "print('ready', flush=True)\n"
            "time.sleep(60)\n"
        )
        proc = subprocess.Popen(
            [sys.executable, "-B", "-c", code, self.path],
            cwd=REPO, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            self.assertEqual(proc.stdout.readline().strip(), "ready")
            proc.kill()                       # SIGKILL: no cleanup, no close
            proc.wait(timeout=10)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=10)
            proc.stdout.close()
            proc.stderr.close()
        self.ledger.close()
        self.ledger = Ledger(self.path)
        tasks = self.ledger.open_tasks()
        self.assertEqual([t["client_id"] for t in tasks], ["kill-me"])
        self.assertEqual(tasks[0]["title"], "committed before the kill")


class TestEvents(LedgerCase):
    def test_two_threads_writing_200_events_lose_none(self):
        task = self.ledger.create_task("c1", "pi", "busy")
        errors = []

        def write(tag):
            try:
                for i in range(100):
                    self.ledger.add_event(task["id"], "progress", f"{tag}-{i}")
            except Exception as exc:          # surfaced by the assertion below
                errors.append(exc)

        threads = [threading.Thread(target=write, args=(tag,)) for tag in "ab"]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
        self.assertEqual(errors, [])
        pending = self.ledger.pending_events()
        self.assertEqual(len(pending), 200)
        self.assertEqual(len({e["id"] for e in pending}), 200)
        self.assertEqual({e["summary"] for e in pending},
                         {f"{tag}-{i}" for tag in "ab" for i in range(100)})

    def test_pending_and_mark_spoken(self):
        task = self.ledger.create_task("c1", "claude", "chat")
        e1 = self.ledger.add_event(task["id"], "question", "which one?")
        e2 = self.ledger.add_event(task["id"], "completion", "done", link="https://x.test/1")
        pending = self.ledger.pending_events()
        self.assertEqual([e["id"] for e in pending], [e1["id"], e2["id"]])
        self.assertEqual(pending[0]["lane"], "claude")
        self.assertEqual(self.ledger.mark_spoken(e1["id"]), 1)
        self.assertEqual(self.ledger.mark_spoken(e1["id"]), 0)   # idempotent
        self.assertEqual([e["id"] for e in self.ledger.pending_events()], [e2["id"]])
        self.assertEqual(self.ledger.mark_spoken([e2["id"], 999999]), 1)
        self.assertEqual(self.ledger.pending_events(), [])
        with self.assertRaises(sqlite3.IntegrityError):
            self.ledger.add_event(999999, "progress", "no such task")


class TestTurnsCostsSummary(LedgerCase):
    def test_usd_null_when_unproven(self):
        task = self.ledger.create_task("c1", "paul", "x")
        cost = self.ledger.add_cost(task["id"], provider="devin", units=3,
                                    unit="sessions", basis="included, amount unknown")
        self.assertIsNone(cost["usd"])
        self.assertEqual(self.raw("SELECT usd IS NULL FROM costs"), [(1,)])
        summary = self.ledger.summary()
        self.assertIsNone(summary["known_usd"])   # never reported as 0
        self.assertEqual(summary["unknown_costs"], 1)

    def test_proven_costs_sum_and_unknown_counted_separately(self):
        task = self.ledger.create_task("c1", "pi", "x")
        self.ledger.add_cost(task["id"], provider="local", usd=0.0, basis="proven free")
        self.ledger.add_cost(task["id"], provider="api", usd=1.25)
        self.ledger.add_cost(task["id"], provider="api")          # unproven
        summary = self.ledger.summary()
        self.assertEqual(summary["known_usd"], 1.25)
        self.assertEqual(summary["unknown_costs"], 1)
        with self.assertRaises(ValueError):
            self.ledger.add_cost(task["id"], usd=-1)

    def test_summary_counts_and_lane_filter(self):
        a = self.ledger.create_task("a", "pi", "a")
        b = self.ledger.create_task("b", "paul", "b")
        self.ledger.set_state(b["id"], "blocked")
        self.ledger.add_event(a["id"], "progress", "working")
        summary = self.ledger.summary()
        self.assertEqual(summary["tasks"], 2)
        self.assertEqual(summary["open"], 2)
        self.assertEqual(summary["by_state"]["queued"], 1)
        self.assertEqual(summary["by_state"]["blocked"], 1)
        self.assertEqual(summary["by_state"]["done"], 0)
        self.assertEqual(summary["pending_events"], 1)
        pi_only = self.ledger.summary(lanes="pi")
        self.assertEqual((pi_only["tasks"], pi_only["pending_events"]), (1, 1))
        paul_only = self.ledger.summary(lanes=["paul"])
        self.assertEqual((paul_only["tasks"], paul_only["pending_events"]), (1, 0))

    def test_stored_text_is_redacted(self):
        fake_key = "sk-" + "x" * 24               # constructed, not a real secret
        task = self.ledger.create_task(
            "c1", "pi", f"title {fake_key}", prompt="the password is hunter2 ok")
        self.assertNotIn(fake_key, task["title"])
        self.assertNotIn("hunter2", task["prompt"])
        turn = self.ledger.add_turn("s1", "brian", f"use {fake_key} please")
        self.assertNotIn(fake_key, turn["text"])
        event = self.ledger.add_event(task["id"], "progress", f"saw {fake_key}")
        self.assertNotIn(fake_key, event["summary"])
        for table, column in (("tasks", "prompt"), ("turns", "text"),
                              ("events", "summary")):
            stored = self.raw(f"SELECT {column} FROM {table}")[0][0]
            self.assertNotIn("hunter2", stored)
            self.assertNotIn(fake_key, stored)

    def test_add_turn(self):
        turn = self.ledger.add_turn("s1", "claude", "hello", lane="claude")
        self.assertEqual((turn["session"], turn["speaker"], turn["lane"]),
                         ("s1", "claude", "claude"))
        self.assertIsNotNone(turn["created"])


class TestEventKeys(LedgerCase):
    """SB-18: repeats are recognised by (task id, key), never by words."""

    def setUp(self):
        super().setUp()
        self.task = self.ledger.create_task("c1", "pi", "watched")

    def test_same_key_twice_stores_once(self):
        first = self.ledger.add_event(self.task["id"], "progress",
                                      "working", key="k1")
        self.assertIsNotNone(first)
        self.assertIsNone(
            self.ledger.add_event(self.task["id"], "progress",
                                  "working", key="k1"))
        self.assertEqual(self.raw("SELECT COUNT(*) FROM events"), [(1,)])
        self.assertEqual(self.raw("SELECT COUNT(*) FROM event_keys"), [(1,)])

    def test_same_words_different_keys_are_both_stored(self):
        first = self.ledger.add_event(self.task["id"], "progress",
                                      "all done", key="k1")
        second = self.ledger.add_event(self.task["id"], "progress",
                                       "all done", key="k2")
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual(self.raw("SELECT COUNT(*) FROM events"), [(2,)])

    def test_key_text_is_never_stored_only_its_sha256(self):
        key = "event-key-should-never-be-stored"
        self.ledger.add_event(self.task["id"], "progress", "x", key=key)
        rows = self.raw("SELECT task_id, key_hash FROM event_keys")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], self.task["id"])
        self.assertEqual(rows[0][1],
                         hashlib.sha256(key.encode("utf-8")).hexdigest())
        for table in ("tasks", "events", "event_keys", "turns", "costs"):
            for row in self.raw(f"SELECT * FROM {table}"):
                for value in row:
                    self.assertNotIn(key, str(value))

    def test_restart_keeps_the_key_and_new_words_under_a_new_key(self):
        self.ledger.add_event(self.task["id"], "progress",
                              "all done", key="k1")
        self.ledger.close()
        self.ledger = Ledger(self.path)
        self.assertIsNone(
            self.ledger.add_event(self.task["id"], "progress",
                                  "all done", key="k1"))
        stored = self.ledger.add_event(self.task["id"], "progress",
                                       "all done", key="k2")
        self.assertIsNotNone(stored)
        self.assertEqual(self.raw("SELECT COUNT(*) FROM events"), [(2,)])

    def test_without_a_key_behaviour_is_unchanged(self):
        first = self.ledger.add_event(self.task["id"], "progress",
                                      "same words")
        second = self.ledger.add_event(self.task["id"], "progress",
                                       "same words")
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual(self.raw("SELECT COUNT(*) FROM events"), [(2,)])
        self.assertEqual(self.raw("SELECT COUNT(*) FROM event_keys"), [(0,)])

    def test_failed_write_remembers_no_key(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.ledger.add_event(999999, "progress", "no such task",
                                  key="k1")
        self.assertEqual(self.raw("SELECT COUNT(*) FROM event_keys"), [(0,)])
        # The key was not remembered, so a later valid write still works.
        stored = self.ledger.add_event(self.task["id"], "progress",
                                       "x", key="k1")
        self.assertIsNotNone(stored)

    def test_v1_file_upgrades_with_the_table_recreated(self):
        old = self.ledger.create_task("old", "pi", "from v1")
        self.ledger.add_event(old["id"], "progress", "v1 event")
        self.ledger.close()
        conn = sqlite3.connect(self.path)
        conn.execute("DROP TABLE event_keys")
        conn.execute("PRAGMA user_version=1")
        conn.commit()
        conn.close()
        self.ledger = Ledger(self.path)
        self.assertEqual(self.raw("PRAGMA user_version"), [(2,)])
        tables = {r[0] for r in self.raw(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertIn("event_keys", tables)
        self.assertEqual(self.ledger.get_task(old["id"])["title"], "from v1")
        self.assertEqual(self.raw("SELECT COUNT(*) FROM events"), [(1,)])
        self.assertIsNotNone(
            self.ledger.add_event(old["id"], "progress", "x", key="k1"))
        self.assertIsNone(
            self.ledger.add_event(old["id"], "progress", "x", key="k1"))


if __name__ == "__main__":
    unittest.main()
