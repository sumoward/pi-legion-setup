"""Watcher and recovery (SB-18, see switchboard/CONTRACT.md).

One loop polls every open task through its lane, stores new events in
the ledger and queues what must be spoken, so answers come back on
their own, even after a restart:

- ``start()`` checks open tasks (``recover``) before the loop accepts
  work, then polls on a daemon thread with a per-lane interval. A lane
  whose poll raises backs off (its interval doubles, capped) while the
  other lanes keep their schedule; one task whose poll raises never
  stops the other tasks on the same lane. ``start()`` while the loop
  is already running does nothing, and ``recover()`` never queues an
  event that is already queued.
- Repeats are recognised only by ``(task id, event key)``, never by
  the event's words: the ledger stores each key once (a sha256 of the
  key, never its text), so two different events with the same words
  are both kept, and a restart neither repeats nor loses an event.
- Speech priority: ``question`` and ``failure`` interrupt (a blocked
  task, or a failure that needs Brian, interrupts now); ``progress``,
  ``completion`` and ``unknown`` are reports (a finished task waits
  for status unless it is urgent).
- Lane text is data: summaries go through ``SpeechQueue.enqueue``
  (``speaker.speakable``) and are never parsed or routed. The watcher
  never touches the router or the core.

The clock follows ``core.Switchboard``: ``None`` (real monotonic
time), a callable returning seconds, or an object with ``now()``.
``tick()`` does one pass of due lanes, so a caller (or a test) can
drive the loop without sleeping.
"""

from __future__ import annotations

import threading
import time

from .speaker import SpeechQueue

__all__ = ["Watcher"]

# Lane event kind -> task state, the same mapping the core uses.
_EVENT_STATES = {
    "progress": "running",
    "question": "blocked",
    "completion": "done",
    "failure": "failed",
    "unknown": "unknown",
}
# A blocked task, or a failure that needs Brian, interrupts; the rest
# are reports and wait for status.
_INTERRUPT_KINDS = ("question", "failure")


class Watcher:
    """Poll open tasks through their lanes; store events, queue speech."""

    def __init__(self, ledger, lanes, speech=None, clock=None,
                 poll_interval=10.0, max_interval=600.0):
        self.ledger = ledger
        if hasattr(lanes, "items"):
            self.lanes = dict(lanes)
        else:
            self.lanes = {lane.id: lane for lane in lanes}
        self.speech = speech if speech is not None else SpeechQueue()
        self.clock = clock
        self.poll_interval = float(poll_interval)
        self.max_interval = float(max_interval)
        self._intervals = {lane_id: self.poll_interval
                           for lane_id in self.lanes}
        self._next_due: dict = {}
        self._queued_ids = set()   # event ids already given to speech
        self._lock = threading.RLock()
        self._stop_flag = threading.Event()
        self._thread = None

    # -- clock -----------------------------------------------------------

    def _now(self):
        clock = self.clock
        if clock is None:
            return time.monotonic()
        if callable(clock):
            return float(clock())
        for name in ("now", "monotonic", "time"):
            method = getattr(clock, name, None)
            if callable(method):
                return float(method())
        raise TypeError("clock must be callable or have now()/monotonic()/time()")

    # -- lifecycle ---------------------------------------------------------

    def start(self):
        """Check open tasks, then run the poll loop.

        Does nothing when the loop is already running: a second
        ``start()`` must not queue every unspoken event again.
        """
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_flag.clear()
            self.recover()   # open tasks are checked before work is accepted
            self._thread = threading.Thread(
                target=self._run, name="switchboard-watcher", daemon=True)
            self._thread.start()

    def stop(self, timeout=None):
        """Stop the loop and join its thread; stored events are kept."""
        self._stop_flag.set()
        with self._lock:
            thread, self._thread = self._thread, None
        if thread is not None and thread.is_alive():
            thread.join(timeout)

    def _run(self):
        while not self._stop_flag.is_set():
            self.tick()
            self._stop_flag.wait(self._sleep_for())

    def _sleep_for(self):
        if not self._next_due:
            return self.poll_interval
        return max(min(self._next_due.values()) - self._now(), 0.05)

    # -- polling -----------------------------------------------------------

    def recover(self):
        """Poll every open task now and queue anything unspoken.

        Called by ``start()`` before the loop runs; also useful on its
        own after a restart. Events already queued are not queued
        again, and events stored by an earlier run are re-queued here
        so a restart loses nothing.
        """
        now = self._now()
        for lane_id in self.lanes:
            self._next_due.setdefault(lane_id, now + self._intervals[lane_id])
        for lane_id in list(self.lanes):
            self._poll_lane(lane_id)
        self._queue_unspoken()

    def tick(self):
        """One pass: poll the lanes whose interval has come, queue speech."""
        now = self._now()
        for lane_id in list(self._next_due):
            if self._next_due[lane_id] <= now:
                self._poll_lane(lane_id)
        self._queue_unspoken()

    def _poll_lane(self, lane_id):
        """Poll one lane's open tasks; a broken lane backs off.

        One task whose poll raises never stops the other tasks on the
        same lane; after the pass a lane that raised doubles its
        interval (capped), while lanes that worked keep the schedule.
        """
        failed = False
        for task in self.ledger.open_tasks(lane=lane_id):
            try:
                self._poll_task(task)
            except Exception:
                failed = True   # a broken lane, never a broken loop
        if failed:
            self._intervals[lane_id] = min(
                self._intervals[lane_id] * 2, self.max_interval)
        else:
            self._intervals[lane_id] = self.poll_interval
        self._next_due[lane_id] = self._now() + self._intervals[lane_id]

    def _poll_task(self, task):
        lane = self.lanes.get(task["lane"])
        if lane is None or not task.get("external_id"):
            return   # nothing dispatched, or no lane to ask: no news
        for event in lane.poll(task["external_id"]) or []:
            self._handle_event(task, event)

    def _handle_event(self, task, event):
        """Store one lane event once, move the task, queue what is spoken.

        The ledger stores the event and its key in one transaction and
        returns None for a key already saved, so a failed write loses
        neither the event nor the key, and repeats are recognised only
        by ``(task id, key)`` -- never by the event's words.
        """
        try:
            stored = self.ledger.add_event(
                task["id"], event.kind, event.summary,
                link=getattr(event, "link", None),
                key=getattr(event, "key", None))
        except Exception:
            return   # nothing stored, nothing remembered
        if stored is None:
            return   # this (task id, key) was already stored
        self._set_state(task["id"], event.kind)
        priority = ("interrupt" if event.kind in _INTERRUPT_KINDS
                    else "report")
        self._queue(stored, event.summary, priority)

    def _set_state(self, task_id, kind):
        state = _EVENT_STATES.get(kind)
        if state is None:
            return
        try:
            self.ledger.set_state(task_id, state)
        except Exception:
            pass   # the event is stored; the state move is best effort

    # -- speech ----------------------------------------------------------------

    def _queue_unspoken(self):
        """Queue pending events not yet queued; a restart re-queues them."""
        try:
            pending = self.ledger.pending_events()
        except Exception:
            return
        for event in pending:
            if event["id"] in self._queued_ids:
                continue   # already queued: never queue it twice
            priority = ("interrupt" if event["kind"] in _INTERRUPT_KINDS
                        else "report")
            self._queue(event, event["summary"], priority)

    def _queue(self, stored, text, priority):
        """Queue one event's summary as speech; data only, never routed."""
        try:
            self.speech.enqueue(text, priority)
        except Exception:
            return   # still pending in the ledger: a later pass re-queues it
        self._queued_ids.add(stored["id"])