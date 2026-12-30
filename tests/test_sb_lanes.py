"""SB-03: lane interface and fake lanes (switchboard/CONTRACT.md)."""

import threading
import unittest
from dataclasses import dataclass

from switchboard.lanes import (
    FakeTalkLane,
    FakeWorkLane,
    Health,
    Lane,
    LaneError,
    LaneEvent,
    PaidLaneRefused,
)
from switchboard.lanes.base import EVENT_KINDS


@dataclass
class Task:
    client_id: str
    title: str = "a task"
    prompt: str = "do the thing"


class ExplodingLane(Lane):
    """An adapter whose hooks all blow up; the base must stay safe."""

    def _check_health(self):
        raise RuntimeError("health exploded")

    def _poll(self, external_id):
        raise RuntimeError("poll exploded")

    def _cancel(self, external_id):
        raise RuntimeError("cancel exploded")

    def _interrupt(self, session):
        raise RuntimeError("interrupt exploded")


class TestLaneEventAndHealth(unittest.TestCase):
    def test_event_defaults_and_kinds(self):
        event = LaneEvent(key="k1", kind="progress", summary="working")
        self.assertIsNone(event.link)
        for kind in ("progress", "question", "completion", "failure", "unknown"):
            self.assertIn(kind, EVENT_KINDS)
            LaneEvent(key="k", kind=kind, summary="s")

    def test_event_rejects_bad_kind_and_empty_fields(self):
        with self.assertRaises(ValueError):
            LaneEvent(key="k", kind="success", summary="s")
        with self.assertRaises(ValueError):
            LaneEvent(key="", kind="progress", summary="s")
        with self.assertRaises(ValueError):
            LaneEvent(key="k", kind="progress", summary="")

    def test_health_shape(self):
        self.assertEqual(Health(True), Health(ok=True, detail=""))
        self.assertFalse(Health(False, "down").ok)

    def test_lane_fields_and_validation(self):
        lane = FakeWorkLane(id="pi", name="Pi", cost_class="included", private_ok=True)
        self.assertEqual((lane.id, lane.name), ("pi", "Pi"))
        self.assertFalse(lane.live)
        self.assertTrue(lane.private_ok)
        self.assertTrue(FakeTalkLane().live)
        with self.assertRaises(ValueError):
            FakeWorkLane(cost_class="cheap")
        with self.assertRaises(ValueError):
            FakeWorkLane(id="")
        with self.assertRaises(ValueError):
            FakeWorkLane(live=True)
        with self.assertRaises(ValueError):
            FakeTalkLane(live=False)


class TestFakeWorkLane(unittest.TestCase):
    def test_dispatch_twice_one_client_id_one_external_id(self):
        lane = FakeWorkLane()
        first = lane.dispatch(Task(client_id="c1", title="first"))
        second = lane.dispatch(Task(client_id="c1", title="retry, other words"))
        self.assertEqual(first, second)
        self.assertEqual(len(lane.tasks), 1)
        self.assertEqual(lane.tasks[first].title, "first")
        self.assertEqual(len(lane.dispatch_calls), 2)

    def test_dispatch_distinct_client_ids_distinct_external_ids(self):
        lane = FakeWorkLane()
        self.assertNotEqual(
            lane.dispatch(Task(client_id="c1")), lane.dispatch(Task(client_id="c2"))
        )

    def test_dispatch_accepts_mapping_task(self):
        lane = FakeWorkLane()
        external = lane.dispatch({"client_id": "c1", "title": "from a dict"})
        self.assertEqual(lane.dispatch({"client_id": "c1"}), external)
        kinds = [event.kind for event in lane.poll(external)]
        self.assertEqual(kinds, ["progress", "completion"])

    def test_dispatch_without_client_id_refused(self):
        lane = FakeWorkLane()
        with self.assertRaises(ValueError):
            lane.dispatch({"title": "no id"})
        with self.assertRaises(ValueError):
            lane.dispatch(Task(client_id=""))

    def test_poll_events_have_stable_keys(self):
        lane = FakeWorkLane()
        external = lane.dispatch(Task(client_id="c1"))
        first, second = lane.poll(external), lane.poll(external)
        self.assertEqual(first, second)
        self.assertEqual([event.key for event in first],
                         [f"{external}:progress", f"{external}:completion"])

    def test_poll_unknown_external_id_is_unknown_never_success(self):
        lane = FakeWorkLane()
        events = lane.poll("never-issued")
        self.assertEqual([event.kind for event in events], ["unknown"])
        self.assertNotIn("completion", [event.kind for event in events])

    def test_fail_reports_failure_not_completion(self):
        lane = FakeWorkLane(fail=True)
        external = lane.dispatch(Task(client_id="c1"))
        kinds = [event.kind for event in lane.poll(external)]
        self.assertEqual(kinds, ["progress", "failure"])

    def test_hang_never_completes(self):
        lane = FakeWorkLane(hang=True)
        external = lane.dispatch(Task(client_id="c1"))
        for _ in range(3):
            kinds = [event.kind for event in lane.poll(external)]
            self.assertEqual(kinds, ["progress"])

    def test_scripted_events_including_question(self):
        scripted = [LaneEvent(key="q1", kind="question", summary="which branch?")]
        lane = FakeWorkLane(events=scripted)
        external = lane.dispatch(Task(client_id="c1"))
        self.assertEqual(lane.poll(external), scripted)
        # An unknown id is still unknown, scripted events or not.
        self.assertEqual(lane.poll("nope")[0].kind, "unknown")

    def test_cancel(self):
        lane = FakeWorkLane()
        external = lane.dispatch(Task(client_id="c1"))
        self.assertTrue(lane.cancel(external))
        self.assertEqual(lane.cancelled, [external])
        kinds = [event.kind for event in lane.poll(external)]
        self.assertNotIn("completion", kinds)
        self.assertFalse(lane.cancel(external))  # already cancelled
        self.assertFalse(lane.cancel("never-issued"))

    def test_cancel_after_completion_is_false(self):
        lane = FakeWorkLane()
        external = lane.dispatch(Task(client_id="c1"))
        lane.poll(external)  # delivers the completion
        self.assertFalse(lane.cancel(external))

    def test_work_lane_cannot_converse(self):
        with self.assertRaises(LaneError):
            FakeWorkLane().converse("session", "hello")


class TestFakeTalkLane(unittest.TestCase):
    def test_streams_words(self):
        lane = FakeTalkLane(reply="one two three")
        pieces = list(lane.converse("s1", "hi"))
        self.assertEqual(pieces, ["one ", "two ", "three"])
        self.assertEqual("".join(pieces), "one two three")
        self.assertEqual(lane.conversations, [("s1", "hi")])

    def test_default_reply_echoes(self):
        lane = FakeTalkLane(name="Qwen")
        self.assertEqual("".join(lane.converse("s1", "hello there")),
                         "Qwen heard: hello there")

    def test_interrupt_stops_stream(self):
        lane = FakeTalkLane(reply="one two three four five")
        stream = lane.converse("s1", "hi")
        self.assertEqual(next(stream), "one ")
        lane.interrupt("s1")
        self.assertEqual(list(stream), [])
        self.assertEqual(lane.interrupted, ["s1"])

    def test_interrupt_before_first_piece_and_next_conversation(self):
        lane = FakeTalkLane(reply="one two")
        stream = lane.converse("s1", "hi")
        lane.interrupt("s1")
        self.assertEqual(list(stream), [])
        # The interrupt was for that reply, not the session for ever.
        self.assertEqual("".join(lane.converse("s1", "again")), "one two")

    def test_interrupt_other_session_does_not_stop_stream(self):
        lane = FakeTalkLane(reply="one two")
        stream = lane.converse("s1", "hi")
        lane.interrupt("someone-else")
        self.assertEqual("".join(stream), "one two")

    def test_hang_stalls_until_interrupt(self):
        lane = FakeTalkLane(reply="one two three", hang=True)
        stream = lane.converse("s1", "hi")
        received, started = [], threading.Event()

        def consume():
            for piece in stream:
                received.append(piece)
                started.set()

        thread = threading.Thread(target=consume, daemon=True)
        thread.start()
        self.assertTrue(started.wait(2), "first piece never arrived")
        thread.join(0.2)
        self.assertTrue(thread.is_alive(), "hanging stream finished on its own")
        lane.interrupt("s1")
        thread.join(2)
        self.assertFalse(thread.is_alive(), "interrupt did not wake the stream")
        self.assertEqual(received, ["one "])

    def test_fail_raises_lane_error(self):
        lane = FakeTalkLane(fail=True)
        with self.assertRaises(LaneError):
            list(lane.converse("s1", "hi"))

    def test_unhashable_session_still_interrupts(self):
        lane = FakeTalkLane(reply="one two three")
        session = {"call": 1}
        stream = lane.converse(session, "hi")
        self.assertEqual(next(stream), "one ")
        lane.interrupt(session)
        self.assertEqual(list(stream), [])

    def test_talk_lane_also_dispatches_idempotently(self):
        lane = FakeTalkLane()
        external = lane.dispatch(Task(client_id="c1"))
        self.assertEqual(lane.dispatch(Task(client_id="c1")), external)


class TestHealthNeverRaises(unittest.TestCase):
    def test_healthy_and_unhealthy(self):
        self.assertTrue(FakeWorkLane().health().ok)
        health = FakeTalkLane(healthy=False, health_detail="engine down").health()
        self.assertEqual(health, Health(False, "engine down"))

    def test_health_error_is_reported_not_raised(self):
        lane = FakeWorkLane(health_error=RuntimeError("socket gone"))
        health = lane.health()
        self.assertFalse(health.ok)
        self.assertIn("socket gone", health.detail)

    def test_exploding_adapter_stays_safe(self):
        lane = ExplodingLane(id="boom", name="Boom", live=True)
        self.assertFalse(lane.health().ok)
        events = lane.poll("ext-1")
        self.assertEqual([event.kind for event in events], ["unknown"])
        self.assertFalse(lane.cancel("ext-1"))
        lane.interrupt("s1")  # must not raise


class TestPaidLanes(unittest.TestCase):
    def test_paid_work_lane_refuses_dispatch(self):
        lane = FakeWorkLane(cost_class="paid")
        with self.assertRaises(PaidLaneRefused):
            lane.dispatch(Task(client_id="c1"))
        self.assertEqual(lane.tasks, {})
        self.assertFalse(lane.health().ok)

    def test_paid_talk_lane_refuses_converse(self):
        lane = FakeTalkLane(cost_class="paid")
        with self.assertRaises(PaidLaneRefused):
            lane.converse("s1", "hi")
        self.assertEqual(lane.conversations, [])

    def test_allow_paid_lets_paid_lane_run(self):
        work = FakeWorkLane(cost_class="paid", allow_paid=True)
        self.assertTrue(work.health().ok)
        external = work.dispatch(Task(client_id="c1"))
        self.assertEqual(work.poll(external)[-1].kind, "completion")
        talk = FakeTalkLane(cost_class="paid", allow_paid=True, reply="ok")
        self.assertEqual("".join(talk.converse("s1", "hi")), "ok")

    def test_free_and_included_need_no_allow_paid(self):
        for cost_class in ("free", "included"):
            lane = FakeWorkLane(cost_class=cost_class)
            self.assertTrue(lane.health().ok)
            lane.dispatch(Task(client_id="c1"))


if __name__ == "__main__":
    unittest.main()
