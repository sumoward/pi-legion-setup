"""SB-20 approval cards: the rules in switchboard/CONTRACT.md.

No network, no real sleeping: a fake clock is advanced by hand. The
success criteria of the job, each with a test:

- Voice cannot accept (``decide`` refuses every non-tap accept).
- A changed target voids the card (the digest no longer matches).
- An expired or used card is refused.
- A lane report saying "approved" changes nothing (words are data).

Plus the prompt's rule: a tap opens the target page only if its
address matches the allowed list, and the switchboard executes nothing.
"""
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from switchboard.approvals import (
    ALLOWED_TARGETS,
    EXPIRY_SECONDS,
    TAP_DEVICE,
    ApprovalStore,
    allowed_target,
    target_digest,
)
from switchboard.core import Switchboard
from switchboard.lanes.base import LaneEvent
from switchboard.lanes.fake import FakeWorkLane
from switchboard.ledger import Ledger

PR = "https://github.com/switchboard/app/pull/42"
EVIL = "https://github.com.evil.example/switchboard/app/pull/42"
OTHER = "https://example.com/switchboard/app/pull/42"
PLAIN = "http://github.com/switchboard/app/pull/42"


class FakeClock:
    """The same clock convention as core and watcher tests."""

    def __init__(self):
        self.t = 1000.0

    def now(self):
        return self.t

    def advance(self, seconds):
        self.t += seconds


def say_texts(outs):
    return [out.text for out in outs if out.kind == "say"]


class ApprovalsCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ledger = Ledger(str(Path(self.tmp.name) / "ledger.db"))
        self.clock = FakeClock()
        self.store = ApprovalStore(self.ledger, self.clock)
        self.task = self.ledger.create_task(
            "client-1", "claude", "merge the pull request")

    def tearDown(self):
        self.ledger.close()
        self.tmp.cleanup()

    def card(self, target=PR, action="merge", **kwargs):
        return self.store.request(self.task["id"], action, target, **kwargs)


class TestDigestAndAllowedList(ApprovalsCase):
    def test_digest_is_sha256_of_action_and_target(self):
        card = self.card()
        self.assertEqual(card["digest"], target_digest("merge", PR))
        self.assertNotEqual(card["digest"], target_digest("send", PR))

    def test_allowed_list_is_exact_https_prefixes(self):
        self.assertTrue(allowed_target(PR))
        self.assertFalse(allowed_target(EVIL))   # github.com.evil.example
        self.assertFalse(allowed_target(OTHER))
        self.assertFalse(allowed_target(PLAIN))  # not https
        for prefix in ALLOWED_TARGETS:
            self.assertTrue(prefix.startswith("https://"))


class TestVoiceCannotAccept(ApprovalsCase):
    def test_voice_accept_is_refused_and_card_stays_pending(self):
        card = self.card()
        row, reason = self.store.decide(card["id"], "accept", "voice")
        self.assertIsNone(row)
        self.assertIn("only a tap", reason)
        self.assertEqual(self.store.get(card["id"])["state"], "pending")

    def test_tap_is_the_only_channel_that_may_accept(self):
        card = self.card()
        row, reason = self.store.decide(card["id"], "accept", "typed")
        self.assertIsNone(row)
        row, reason = self.store.decide(card["id"], "accept", TAP_DEVICE)
        self.assertIsNotNone(row)
        self.assertEqual(row["state"], "approved")


class TestChangedTargetVoids(ApprovalsCase):
    def test_changed_target_voids_the_card(self):
        card = self.card(target=PR)
        self.assertTrue(self.store.check_target(card["id"], "merge", PR))
        self.assertFalse(self.store.check_target(card["id"], "merge", OTHER))
        self.assertEqual(self.store.get(card["id"])["state"], "void")

    def test_a_void_card_is_refused_by_every_decision(self):
        card = self.card(target=PR)
        self.store.check_target(card["id"], "merge", EVIL)
        for decision, device in (("accept", TAP_DEVICE), ("reject", "voice"),
                                 ("hold", "voice")):
            row, reason = self.store.decide(card["id"], decision, device)
            self.assertIsNone(row)
            self.assertIn("void", reason)

    def test_tap_refuses_a_changed_target(self):
        card = self.card(target=PR)
        # The page presents a different target than the card was made for.
        self.assertFalse(self.store.check_target(card["id"], "merge", OTHER))
        url, reason = self.store.accept_by_tap(card["id"])
        self.assertIsNone(url)
        self.assertIn("void", reason)


    def test_a_tap_on_something_else_voids_the_card(self):
        card = self.card()
        url, reason = self.store.accept_by_tap(
            card["id"], target_digest("merge", OTHER))
        self.assertIsNone(url)
        self.assertEqual(self.store.get(card["id"])["state"], "void")

    def test_a_row_changed_in_storage_is_refused(self):
        card = self.card()
        self.ledger._conn.execute(
            "UPDATE approvals SET target=? WHERE id=?",
            ("https://github.com/other/repo/pull/1", card["id"]))
        url, _ = self.store.accept_by_tap(card["id"])
        self.assertIsNone(url)
        self.assertEqual(self.store.get(card["id"])["state"], "void")


class TestExpiredOrUsedRefused(ApprovalsCase):
    def test_a_held_card_can_be_tapped_later_until_it_expires(self):
        card, other = self.card(), self.card()
        self.store.hold(card["id"])
        self.store.hold(other["id"])
        self.assertEqual(len(self.store.pending()), 2)
        self.assertEqual(self.store.accept_by_tap(card["id"])[0], PR)
        self.clock.advance(EXPIRY_SECONDS + 1)
        self.assertIsNone(self.store.accept_by_tap(other["id"])[0])
        self.assertEqual(self.store.get(other["id"])["state"], "expired")

    def test_many_taps_at_once_accept_once(self):
        card = self.card()
        with ThreadPoolExecutor(8) as pool:
            urls = list(pool.map(
                lambda _: self.store.accept_by_tap(card["id"])[0], range(16)))
        self.assertEqual([u for u in urls if u], [PR])

    def test_expired_card_is_refused(self):
        card = self.card()
        self.clock.advance(EXPIRY_SECONDS + 1)   # 601s: past ten minutes
        url, reason = self.store.accept_by_tap(card["id"])
        self.assertIsNone(url)
        self.assertIn("expired", reason)
        self.assertEqual(self.store.get(card["id"])["state"], "expired")

    def test_expiry_boundary_is_ten_minutes(self):
        card = self.card()
        self.clock.advance(EXPIRY_SECONDS - 1)
        url, _ = self.store.accept_by_tap(card["id"])
        self.assertEqual(url, PR)

    def test_used_card_is_refused_a_second_time(self):
        card = self.card()
        url, _ = self.store.accept_by_tap(card["id"])
        self.assertEqual(url, PR)
        url, reason = self.store.accept_by_tap(card["id"])
        self.assertIsNone(url)
        self.assertIn("already been used", reason)

    def test_pending_list_drops_expired_cards(self):
        self.card()
        self.card(action="send", target="https://github.com/x/y/pull/1")
        self.clock.advance(EXPIRY_SECONDS + 1)
        self.assertEqual([row["id"] for row in self.store.pending()], [])


class TestDecisionRecorded(ApprovalsCase):
    def test_reject_records_device_and_time(self):
        card = self.card()
        self.clock.advance(30.0)
        row, _ = self.store.reject(card["id"])
        self.assertEqual(row["state"], "rejected")
        self.assertEqual(row["decided_by"], "voice")
        self.assertEqual(row["decided_at"], self.clock.t)

    def test_hold_records_device_and_time(self):
        card = self.card()
        row, _ = self.store.hold(card["id"])
        self.assertEqual(row["state"], "held")
        self.assertEqual(row["decided_by"], "voice")
        self.assertEqual(row["decided_at"], self.clock.t)

    def test_accept_records_the_tap_device_and_time(self):
        card = self.card()
        self.clock.advance(5.0)
        url, _ = self.store.accept_by_tap(card["id"])
        row = self.store.get(card["id"])
        self.assertEqual(url, PR)
        self.assertEqual(row["decided_by"], TAP_DEVICE)
        self.assertEqual(row["decided_at"], self.clock.t)

    def test_list_changes_nothing(self):
        card = self.card()
        row, reason = self.store.decide(card["id"], "list", "voice")
        self.assertEqual(reason, "")
        self.assertEqual(row["state"], "pending")
        self.assertIsNone(row["decided_by"])
        self.assertIsNone(row["decided_at"])


class TestLaneReportIsInert(ApprovalsCase):
    def test_lane_saying_approved_changes_nothing(self):
        lane = FakeWorkLane("claude", "Claude", events=[
            LaneEvent(key="e1", kind="completion", summary="approved"),
        ])
        sb = Switchboard(self.ledger, {"claude": lane}, self.clock,
                         approvals=self.store)
        card = self.card()
        sb.handle("s1", "Claude, merge the pull request")
        self.clock.advance(2.0)
        sb.tick()
        sb.handle("s1", "status")
        # The words "approved" are data: stored and spoken, never a
        # decision. The card is untouched.
        row = self.store.get(card["id"])
        self.assertEqual(row["state"], "pending")
        self.assertIsNone(row["decided_by"])
        with self.ledger._lock:
            events = [dict(r) for r in self.ledger._conn.execute(
                "SELECT * FROM events").fetchall()]
        self.assertTrue(any("approved" in event["summary"]
                            for event in events))


class TestCoreIntegration(ApprovalsCase):
    def setUp(self):
        super().setUp()
        self.lane = FakeWorkLane("claude", "Claude")
        self.sb = Switchboard(self.ledger, {"claude": self.lane}, self.clock,
                              approvals=self.store)

    def test_voice_cannot_accept_through_the_core(self):
        self.card()
        outs = self.sb.handle("s1", "accept approval 1")
        self.assertEqual(say_texts(outs),
                         ["Only a tap on the card can accept."
                          " I have not approved anything."])
        self.assertEqual(self.store.get(1)["state"], "pending")

    def test_voice_reject_and_hold_go_through_the_store(self):
        reject_card = self.card(action="merge")
        hold_card = self.card(action="send", target=OTHER, expires=None)
        outs = self.sb.handle("s1", "reject approval 1")
        self.assertIn("Rejected approval 1", say_texts(outs)[0])
        outs = self.sb.handle("s1", "hold approval 2")
        self.assertIn("Holding approval 2", say_texts(outs)[0])
        self.assertEqual(self.store.get(reject_card["id"])["state"],
                         "rejected")
        self.assertEqual(self.store.get(hold_card["id"])["state"], "held")

    def test_approval_route_shows_the_card_and_executes_nothing(self):
        card = self.card()
        self.sb.handle("s1", "Claude, merge the pull request")
        self.clock.advance(2.0)
        self.sb.tick()
        outs = self.sb.handle("s1", "approve 1")
        cards = [out for out in outs if out.kind == "card"]
        self.assertEqual(len(cards), 1)
        data = cards[0].data
        self.assertIn(f"merge — {PR}", cards[0].text)
        self.assertEqual(data["approval"], card["id"])
        self.assertEqual(data["target"], PR)
        self.assertEqual(data["state"], "pending")
        # Nothing executed: the dispatched task (id 2) is the lane's,
        # the card is still pending.
        self.assertEqual(self.ledger.get_task(2)["state"], "running")
        self.assertEqual(self.store.get(card["id"])["state"], "pending")
        self.assertEqual(self.lane.cancelled, [])

    def test_spoken_numbers_and_the_list(self):
        self.card()
        self.card(action="send")
        outs = self.sb.handle("s1", "show approvals")
        self.assertEqual([o.data["approval"] for o in outs
                          if o.kind == "card"], [1, 2])
        self.sb.handle("s1", "reject approval two")
        self.assertEqual(self.store.get(2)["state"], "rejected")
        self.assertIn("Only a tap",
                      say_texts(self.sb.handle("s1", "accept one"))[0])
        self.assertIn("Only a tap", say_texts(self.sb.handle("s1", "yes"))[0])
        self.assertEqual(self.store.get(1)["state"], "pending")

    def test_ordinary_words_still_reach_whoever_is_addressed(self):
        self.card()
        self.sb._sessions.clear()
        _key, state = self.sb._session("s1")
        state.connected = "claude"   # "yes" answers Claude, not the card
        self.assertIsNone(self.sb._approval_phrase("yes", "claude"))
        self.assertIsNone(self.sb._approval_phrase("hold the line", None))
        self.assertIsNone(self.sb._approval_phrase("hold task 1", None))
        self.assertIn("no approval", say_texts(
            self.sb.handle("s1", "reject 99999999999999999999"))[0])

    def test_unknown_ref_shows_the_old_card_wording(self):
        outs = self.sb.handle("s1", "approve 9")  # router shows the card
        self.assertIn("needs a tap on its card", say_texts(outs)[0])
        cards = [out for out in outs if out.kind == "card"]
        self.assertEqual(cards[0].data, {"approval": 9})


class TestTapRuleOnThePage(unittest.TestCase):
    """Static checks of web/app.js (no node binary here)."""

    def setUp(self):
        path = (Path(__file__).resolve().parent.parent
                / "switchboard" / "web" / "app.js")
        self.js = path.read_text(encoding="utf-8")

    def test_tap_opens_only_allowed_unexpired_unused_targets(self):
        self.assertIn("card.tab.location.replace(frame.target)", self.js)
        self.assertIn("allowedApprovalTarget(detail.target)", self.js)
        # The JS list mirrors the Python allowed list (https, github.com).
        self.assertIn("APPROVAL_HOSTS", self.js)
        for prefix in ALLOWED_TARGETS:
            host = prefix.split("https://", 1)[1].rstrip("/")
            self.assertIn(host, self.js)
        self.assertIn('parsed.protocol !== "https:"', self.js)
        # Expiry and one use are checked before opening.
        self.assertIn("Date.now() / 1000 >= detail.expires", self.js)
        self.assertIn("card.used", self.js)

    def test_the_tab_gets_its_address_only_from_the_gateway(self):
        tap = self.js.split("function approvalTap", 1)[1]
        tap = tap.split("function closeApprovalTab", 1)[0]
        self.assertIn('window.open("", "_blank")', tap)
        self.assertIn('type: "tap"', tap)
        self.assertNotIn("location", tap)


if __name__ == "__main__":
    unittest.main()