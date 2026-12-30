"""SB-23 cost and use report: Dublin weeks, unknown costs, spoken sentences."""
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from switchboard.costs import report, week_start
from switchboard.ledger import Ledger
from switchboard.speaker import MAX_CHARS, speakable


def utc(text):
    """Epoch seconds of an ISO UTC instant, e.g. "2026-01-14T12:00:00"."""
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc).timestamp()


JAN_NOW = utc("2026-01-14T12:00:00")     # Wednesday, GMT week
JUL_NOW = utc("2026-07-15T12:00:00")     # Wednesday, IST week


class CostsCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = str(Path(self.tmp.name) / "ledger.db")
        self.ledger = Ledger(self.path)

    def tearDown(self):
        self.ledger.close()
        self.tmp.cleanup()

    def raw(self, sql, args=()):
        """The ledger writes time.time() internally, so week windows are
        pinned with a raw UPDATE, the same trick as tests/test_sb_ledger.py."""
        conn = sqlite3.connect(self.path)
        try:
            conn.execute(sql, args)
            conn.commit()
        finally:
            conn.close()

    def task(self, client_id, lane="paul", title="t", created=None):
        row = self.ledger.create_task(client_id, lane, title)
        if created is not None:
            self.raw("UPDATE tasks SET created=?, updated=? WHERE id=?",
                     (created, created, row["id"]))
        return row


class TestWeekStart(unittest.TestCase):
    def test_week_start_is_dublin_monday_midnight(self):
        # January (GMT): Monday 00:00 Dublin is Monday 00:00 UTC.
        self.assertEqual(week_start(JAN_NOW), utc("2026-01-12T00:00:00"))
        # July (IST): Monday 00:00 Dublin is Sunday 23:00 UTC.
        self.assertEqual(week_start(JUL_NOW), utc("2026-07-12T23:00:00"))

    def test_week_start_pinned_across_the_spring_transition(self):
        # 2026-03-29 is the Sunday the clocks go forward (GMT -> IST).
        self.assertEqual(week_start(utc("2026-03-29T12:00:00")),
                         utc("2026-03-23T00:00:00"))      # still a GMT week
        self.assertEqual(week_start(utc("2026-04-08T12:00:00")),
                         utc("2026-04-05T23:00:00"))      # next week is IST

    def test_week_start_pinned_across_the_autumn_transition(self):
        # 2026-10-25 is the Sunday the clocks go back (IST -> GMT).
        self.assertEqual(week_start(utc("2026-10-25T12:00:00")),
                         utc("2026-10-18T23:00:00"))      # still an IST week
        self.assertEqual(week_start(utc("2026-10-28T12:00:00")),
                         utc("2026-10-26T00:00:00"))      # next week is GMT

    def test_sunday_now_belongs_to_that_weeks_monday(self):
        sunday = utc("2026-12-27T10:00:00")               # a Sunday
        self.assertEqual(week_start(sunday), utc("2026-12-21T00:00:00"))

    def test_default_now_is_recent(self):
        start = week_start()
        self.assertLessEqual(start, datetime.now().timestamp())
        self.assertGreater(start, datetime.now().timestamp() - 8 * 86400)


class TestWeekWindow(CostsCase):
    def test_task_exactly_at_week_start_counts_one_second_before_does_not(self):
        start = week_start(JAN_NOW)
        self.task("at-start", created=start)              # boundary: included
        self.task("before-start", created=start - 1)     # 1 s before: excluded
        self.task("inside", created=start + 3600)
        out = report(self.ledger, "paul", now=JAN_NOW)
        self.assertEqual(out["tasks"], 2)

    def test_sunday_task_is_in_week_in_july_ist(self):
        # The same wall-clock instant lands on different sides of a Dublin
        # week because the week start moves with the clock change.
        sunday_utc = utc("2026-07-12T23:30:00")           # Sunday, IST week
        self.task("sunday", created=sunday_utc)
        self.assertEqual(report(self.ledger, "paul",
                                now=JUL_NOW)["tasks"], 1)   # in-week (IST)

    def test_sunday_task_is_out_of_week_in_january_gmt(self):
        sunday_utc = utc("2026-01-11T23:30:00")           # Sunday, GMT week
        self.task("sunday", created=sunday_utc)
        out = report(self.ledger, "paul", now=JAN_NOW)
        self.assertEqual(out["tasks"], 0)                   # out-of-week (GMT)
        self.assertIsNone(out["known_usd"])

    def test_other_lanes_and_other_weeks_are_excluded(self):
        start = week_start(JAN_NOW)
        self.task("paul-in", lane="paul", created=start + 10)
        self.task("claude-in", lane="claude", created=start + 10)
        self.task("pi-in", lane="pi", created=start + 10)
        self.task("paul-old", lane="paul", created=start - 1)
        out = report(self.ledger, "paul", now=JAN_NOW)
        self.assertEqual(out["tasks"], 1)
        self.assertEqual(out["by_state"]["queued"], 1)

    def test_empty_week_reports_honestly(self):
        out = report(self.ledger, "paul", now=JAN_NOW)
        self.assertEqual(out["tasks"], 0)
        self.assertIsNone(out["known_usd"])
        self.assertEqual(out["unknown_costs"], 0)
        self.assertEqual(out["tasks_without_cost"], 0)
        self.assertEqual(len(out["sentences"]), 1)
        self.assertIn("no tasks", out["sentences"][0].lower())


class TestCostNumbers(CostsCase):
    def setUp(self):
        super().setUp()
        self.start = week_start(JAN_NOW)

    def test_state_counts_and_cost_totals(self):
        done = self.task("d1", created=self.start + 1)
        self.ledger.set_state(done["id"], "done")
        fail = self.task("f1", created=self.start + 2)
        self.ledger.set_state(fail["id"], "failed")
        run = self.task("r1", created=self.start + 3)
        self.ledger.set_state(run["id"], "running")
        self.task("q1", created=self.start + 4)           # queued
        self.ledger.add_cost(done["id"], usd=0.30, basis="proven")
        self.ledger.add_cost(fail["id"], usd=0.20, basis="proven")
        out = report(self.ledger, "paul", now=JAN_NOW)
        self.assertEqual(out["tasks"], 4)
        self.assertEqual(out["by_state"]["done"], 1)
        self.assertEqual(out["by_state"]["failed"], 1)
        self.assertEqual(out["by_state"]["running"], 1)
        self.assertEqual(out["by_state"]["queued"], 1)
        self.assertAlmostEqual(out["known_usd"], 0.50)
        self.assertEqual(out["unknown_costs"], 0)
        self.assertEqual(out["tasks_without_cost"], 2)    # r1 and q1

    def test_unknown_cost_is_never_added_as_zero(self):
        a = self.task("a", created=self.start + 1)
        b = self.task("b", created=self.start + 2)
        c = self.task("c", created=self.start + 3)
        self.ledger.add_cost(a["id"], usd=None)           # unproven
        self.ledger.add_cost(b["id"], usd=0.40)           # proven
        self.ledger.add_cost(c["id"], usd=None)           # unproven
        out = report(self.ledger, "paul", now=JAN_NOW)
        self.assertAlmostEqual(out["known_usd"], 0.40)    # not 0.40 + 0
        self.assertEqual(out["unknown_costs"], 2)

    def test_all_costs_unknown_leaves_known_usd_none(self):
        a = self.task("a", created=self.start + 1)
        b = self.task("b", created=self.start + 2)
        self.ledger.add_cost(a["id"], usd=None)
        self.ledger.add_cost(b["id"], usd=None)
        out = report(self.ledger, "paul", now=JAN_NOW)
        self.assertIsNone(out["known_usd"])               # never 0
        self.assertEqual(out["unknown_costs"], 2)

    def test_proven_free_cost_is_zero_not_unknown(self):
        a = self.task("a", created=self.start + 1)
        self.ledger.add_cost(a["id"], usd=0.0, basis="free lane")
        out = report(self.ledger, "paul", now=JAN_NOW)
        self.assertEqual(out["known_usd"], 0.0)           # proven free
        self.assertEqual(out["unknown_costs"], 0)
        self.assertEqual(out["tasks_without_cost"], 0)

    def test_costs_outside_the_week_do_not_count(self):
        inside = self.task("in", created=self.start + 1)
        outside = self.task("out", created=self.start - 1)
        self.ledger.add_cost(inside["id"], usd=1.0)
        self.ledger.add_cost(outside["id"], usd=99.0)
        out = report(self.ledger, "paul", now=JAN_NOW)
        self.assertAlmostEqual(out["known_usd"], 1.0)


class TestSentences(CostsCase):
    def assert_spoken(self, sentences):
        self.assertTrue(2 <= len(sentences) <= 3, sentences)
        for sentence in sentences:
            self.assertLessEqual(len(sentence), MAX_CHARS)
            self.assertEqual(speakable(sentence), [sentence],  # no junk
                             f"speakable() altered {sentence!r}")

    def test_full_week_reads_as_two_or_three_sentences(self):
        start = week_start(JAN_NOW)
        done = self.task("d1", created=start + 1)
        self.ledger.set_state(done["id"], "done")
        run = self.task("r1", created=start + 2)
        self.ledger.set_state(run["id"], "running")
        self.ledger.add_cost(done["id"], usd=0.42)
        self.ledger.add_cost(run["id"], usd=None)
        out = report(self.ledger, "paul", now=JAN_NOW)
        self.assert_spoken(out["sentences"])
        self.assertIn("Paul", out["sentences"][0])
        self.assertIn("0.42", " ".join(out["sentences"]))
        self.assertIn("unknown", " ".join(out["sentences"]))

    def test_nothing_proven_reads_honestly(self):
        start = week_start(JAN_NOW)
        a = self.task("a", created=start + 1)
        self.ledger.add_cost(a["id"], usd=None)
        out = report(self.ledger, "paul", now=JAN_NOW)
        self.assert_spoken(out["sentences"])
        joined = " ".join(out["sentences"]).lower()
        self.assertIn("no cost is proven", joined)
        self.assertNotIn("0.00", joined)                  # unknown != zero

    def test_tasks_without_any_cost_row_are_named(self):
        start = week_start(JAN_NOW)
        self.task("a", created=start + 1)
        self.task("b", created=start + 2)
        out = report(self.ledger, "paul", now=JAN_NOW)
        self.assertEqual(out["tasks_without_cost"], 2)
        self.assert_spoken(out["sentences"])
        self.assertIn("2 tasks have no cost recorded",
                      " ".join(out["sentences"]))

    def test_empty_week_sentence_is_speakable(self):
        out = report(self.ledger, "paul", now=JAN_NOW)
        self.assertEqual(len(out["sentences"]), 1)
        self.assertLessEqual(len(out["sentences"][0]), MAX_CHARS)
        self.assertEqual(speakable(out["sentences"][0]), [out["sentences"][0]])


if __name__ == "__main__":
    unittest.main()
