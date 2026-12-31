"""SB-26 pull request approval cards: the first real source.

A finished task whose completion event carries a structured pull
request link (exactly https://github.com/sumoward/<repo>/pull/<number>)
is offered a card when Brian reads its line, not when the event
arrives, because cards expire after ten minutes.  An open card for the
same target is reused.  An address found only in message text gives no
card; neither does any other owner, host, scheme, or extra path or
query text.  Voice still cannot accept and nothing is merged: a tap
only opens the page.

No network, no real sleeping: the core tests use a temp ledger and a
fake clock; the lane tests point the Devin lane at a loopback fake of
the v3 API (contract rule 2).
"""

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

from switchboard.approvals import ApprovalStore, target_digest  # noqa: E402
from switchboard.core import Switchboard  # noqa: E402
from switchboard.lanes.fake import FakeTalkLane, FakeWorkLane  # noqa: E402
from switchboard.ledger import Ledger  # noqa: E402
from test_sb_lane_devin import DevinFixture  # noqa: E402

URL = "https://github.com/sumoward/legion/pull/42"
URL2 = "https://github.com/sumoward/other/pull/7"

# Every one of these is not the exact card address (SB-26):
# another owner, another host, http, extra path, query, fragment,
# a non-number, or a host that only looks like github.com.
BAD_LINKS = [
    "https://github.com/other/x/pull/1",
    "https://gitlab.com/sumoward/x/pull/1",
    "http://github.com/sumoward/x/pull/1",
    "https://github.com/sumoward/x/pull/1/files",
    "https://github.com/sumoward/x/pull/1?x=1",
    "https://github.com/sumoward/x/pull/1#frag",
    "https://github.com/sumoward/x/pull/abc",
    "https://github.com.evil.example/sumoward/x/pull/1",
    "https://github.com/sumoward/x/pull/1\n",
    "https://github.com/sumoward/../pull/1",
    "https://github.com/sumoward/x y/pull/1",
    "https://github.com/sumoward/x\\y/pull/1",
    "https://github.com/sumoward/x/pull/\u0661",
    "https://github.com/sumoward/x/pull/0",
]


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def now(self):
        return self.t

    def advance(self, seconds):
        self.t += seconds


def say_texts(outs):
    return [out.text for out in outs if out.kind == "say"]


def cards_of(outs):
    return [out for out in outs if out.kind == "card"]


class PrCardCase(unittest.TestCase):
    """Core fixture like test_sb_catch_up: temp ledger, fake clock."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ledger = Ledger(str(Path(self.tmp.name) / "ledger.db"))
        self.clock = FakeClock()
        self.claude = FakeWorkLane("claude", "Claude")
        self.paul = FakeTalkLane("paul", "Paul")
        self.approvals = ApprovalStore(self.ledger, self.clock)
        self.sb = Switchboard(self.ledger,
                              {"claude": self.claude, "paul": self.paul},
                              self.clock, approvals=self.approvals)

    def tearDown(self):
        self.ledger.close()
        self.tmp.cleanup()

    def finished(self, link, summary="Paul finished the fix",
                 client_id="t1"):
        """One done task with a completion event carrying ``link``."""
        task = self.ledger.create_task(client_id, "paul",
                                       "fix the autostart",
                                       prompt=summary, state="done")
        self.ledger.add_event(task["id"], "completion", summary, link=link)
        return task

    def read_finished(self, session="s1"):
        """catch me up, then next: reads the finished-work line."""
        self.sb.handle(session, "catch me up")
        return self.sb.handle(session, "next")

    def read_line(self, session, needle):
        """catch me up, then next until the line with ``needle`` is read.

        An open approval card is listed before finished work, so a
        single ``next`` may read that line instead.
        """
        self.sb.handle(session, "catch me up")
        for _ in range(10):
            outs = self.sb.handle(session, "next")
            if any(needle in text for text in say_texts(outs)):
                return outs
        self.fail("the line was never offered")


class TestValidAddress(PrCardCase):
    def test_one_card_with_the_right_number(self):
        task = self.finished(URL)
        outs = self.read_finished()
        pending = self.approvals.pending()
        self.assertEqual(len(pending), 1)
        row = pending[0]
        self.assertEqual(row["action"], "Review pull request 42")
        self.assertEqual(row["target"], URL)
        self.assertEqual(row["digest"], target_digest(row["action"], URL))
        self.assertEqual(row["state"], "pending")
        self.assertEqual(row["task_id"], task["id"])
        # The read hands the card back as data, exactly like _show_approval.
        shown = cards_of(outs)
        self.assertEqual(len(shown), 1)
        self.assertEqual(shown[0].data["action"], "Review pull request 42")
        self.assertEqual(shown[0].data["target"], URL)
        self.assertEqual(shown[0].data["digest"], row["digest"])
        self.assertEqual(shown[0].data["approval"], row["id"])


class TestReuseThenRecreate(PrCardCase):
    def test_reuse_within_ten_minutes_then_recreate_after_expiry(self):
        task = self.finished(URL)
        self.read_finished()
        first = self.approvals.pending()[0]["id"]

        # Asking again within ten minutes reuses the open card.
        self.ledger.add_event(task["id"], "completion",
                              "Paul finished the fix", link=URL)
        self.sb.handle("s1", "switchboard")
        outs = self.read_line("s2", "finished the fix")
        pending = self.approvals.pending()
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["id"], first)
        self.assertEqual(len(self.approvals.list()), 1)
        self.assertEqual(cards_of(outs)[0].data["approval"], first)

        # After the ten minutes pass, the old card is expired and a
        # new one is made for the same target.
        self.clock.advance(601)
        self.ledger.add_event(task["id"], "completion",
                              "Paul finished the fix", link=URL)
        self.sb.handle("s2", "switchboard")
        self.read_line("s3", "finished the fix")
        rows = self.approvals.list()
        self.assertEqual(len(rows), 2)
        by_id = {row["id"]: row for row in rows}
        self.assertEqual(by_id[first]["state"], "expired")
        second = [row for row in rows if row["id"] != first][0]
        self.assertEqual(second["state"], "pending")
        self.assertEqual(second["target"], URL)
        self.assertEqual(second["action"], "Review pull request 42")


    def test_repeat_reuses_the_card_then_makes_a_new_one(self):
        self.finished(URL)
        first = cards_of(self.read_finished())[0].data["approval"]
        again = cards_of(self.sb.handle("s1", "repeat"))
        self.assertEqual(again[0].data["approval"], first)
        self.assertEqual(len(self.approvals.list()), 1)
        self.clock.advance(601)
        fresh = cards_of(self.sb.handle("s1", "repeat"))
        self.assertNotEqual(fresh[0].data["approval"], first)
        self.assertEqual(len(self.approvals.pending()), 1)


class TestTextIsData(PrCardCase):
    def test_address_only_in_message_text_gives_no_card(self):
        self.finished(None, summary=f"Paul finished the fix: see {URL}")
        self.read_finished()
        self.assertEqual(self.approvals.list(), [])
        self.assertEqual(self.approvals.pending(), [])


class TestStrictAddress(PrCardCase):
    def test_other_owner_host_scheme_or_extra_text_gives_no_card(self):
        for index, link in enumerate(BAD_LINKS):
            self.finished(link, client_id=f"t{index}")
        self.sb.handle("s1", "catch me up")
        for _ in range(len(BAD_LINKS) + 1):  # read every line, and the end
            self.sb.handle("s1", "next")
        self.assertEqual(self.approvals.list(), [])
        self.assertEqual(self.approvals.pending(), [])


class TestVoiceCannotAccept(PrCardCase):
    def test_accept_by_voice_is_refused_and_nothing_is_merged(self):
        task = self.finished(URL)
        self.read_finished()
        row = self.approvals.pending()[0]
        outs = self.sb.handle("s1", "accept approval 1")
        self.assertIn("Only a tap on the card can accept",
                      say_texts(outs)[0])
        # The card stays pending: voice decided nothing.
        self.assertEqual(self.approvals.get(row["id"])["state"], "pending")
        # A tap only opens the page: the target address comes back and
        # nothing else happens — no lane is asked, no task is merged.
        url, reason = self.approvals.accept_by_tap(row["id"], row["digest"])
        self.assertEqual((url, reason), (URL, ""))
        self.assertEqual(self.ledger.get_task(task["id"])["state"], "done")
        self.assertEqual(self.paul.dispatch_calls, [])
        self.assertEqual(self.paul.cancelled, [])
        self.assertEqual(self.claude.dispatch_calls, [])
        self.assertEqual(self.claude.cancelled, [])


class LanePullRequestLink(DevinFixture):
    """The lane's completion link, against the loopback v3 fake."""

    def _poll_with(self, session, external_id="sess-1"):
        self.behavior = lambda method, path, payload: (200, session, None)
        return self.lane().poll(external_id)

    def _finished_session(self, **extra):
        body = {"status": "exit", "status_detail": "finished",
                "title": "tidy"}
        body.update(extra)
        return body

    def test_exit_finished_single_pr_url_is_the_completion_link(self):
        events = self._poll_with(self._finished_session(
            pull_requests=[{"pr_url": URL, "pr_state": "open"}]))
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].kind, "completion")
        self.assertEqual(events[0].link, URL)

    def test_running_finished_single_pr_url_is_the_completion_link(self):
        events = self._poll_with({"status": "running",
                                  "status_detail": "finished",
                                  "title": "tidy",
                                  "pull_requests": [
                                      {"pr_url": URL, "pr_state": "open"}]})
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].kind, "completion")
        self.assertEqual(events[0].link, URL)

    def test_zero_or_two_pr_items_give_no_link(self):
        for index, items in enumerate(([], [
                {"pr_url": URL, "pr_state": "open"},
                {"pr_url": URL2, "pr_state": "open"}])):
            events = self._poll_with(
                self._finished_session(pull_requests=items),
                external_id=f"sess-count-{index}")
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0].kind, "completion")
            self.assertIsNone(events[0].link)

    def test_malformed_pull_requests_give_no_link(self):
        for index, bad in enumerate((
                "https://github.com/sumoward/x/pull/1",  # not a list
                [{"pr_state": "open"}],                  # no pr_url
                [{"pr_url": 42}],                        # not text
                [{"pr_url": "   "}],                     # blank
                None)):                                  # absent shape
            events = self._poll_with(
                self._finished_session(pull_requests=bad),
                external_id=f"sess-bad-{index}")
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0].kind, "completion")
            self.assertIsNone(events[0].link)

    def test_address_only_in_message_text_gives_no_link(self):
        events = self._poll_with(self._finished_session(
            message=f"Done. See {URL} for the details."))
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].kind, "completion")
        self.assertIsNone(events[0].link)


if __name__ == "__main__":
    unittest.main()
