"""Watcher and recovery (SB-18, see switchboard/CONTRACT.md).

One loop polls every open task through its lane and stores new events
in the ledger, so answers come back on their own, even after a restart.
``core.Switchboard.tick`` announces what is stored: a question or a
failure is spoken at once, a finished task is shown and waits for
"status". Nothing is spoken from here:

- ``start()`` checks open tasks (``recover``) before the loop accepts
  work, then polls on a daemon thread with a per-lane interval. A lane
  whose poll raises backs off (its interval doubles, capped) while the
  other lanes keep their schedule; one task whose poll raises never
  stops the other tasks on the same lane. ``start()`` while the loop
  is already running does nothing.
- Each lane is asked on its own thread and waited for at most
  ``LANE_WAIT`` seconds. One that hangs is left to finish and is not
  asked again until it has; the other lanes keep their schedule.
- Repeats are recognised only by ``(task id, event key)``, never by
  the event's words: the ledger stores each key once (a sha256 of the
  key, never its text), so two different events with the same words
  are both kept, and a restart neither repeats nor loses an event.
- A task that was finished or cancelled meanwhile is never reopened.
- Lane text is data: it is stored, never parsed or routed. The watcher
  never touches the router or the core.

The clock follows ``core.Switchboard``: ``None`` (real monotonic
time), a callable returning seconds, or an object with ``now()``.
``tick()`` does one pass of due lanes, so a caller (or a test) can
drive the loop without sleeping.
"""

from __future__ import annotations

import logging
import threading
import time

__all__ = ["Watcher"]

logger = logging.getLogger("switchboard.watcher")

# The longest one lane may hold up the checks on the others.
LANE_WAIT = 5.0

# Lane event kind -> task state, the same mapping the core uses.
_EVENT_STATES = {
    "progress": "running",
    "question": "blocked",
    "completion": "done",
    "failure": "failed",
    "cancelled": "cancelled",
    "unknown": "unknown",
}


class Watcher:
    """Poll open tasks through their lanes and store their events."""

    def __init__(self, ledger, lanes, clock=None,
                 poll_interval=10.0, max_interval=600.0):
        self.ledger = ledger
        if hasattr(lanes, "items"):
            self.lanes = dict(lanes)
        else:
            self.lanes = {lane.id: lane for lane in lanes}
        self.clock = clock
        self.poll_interval = float(poll_interval)
        self.max_interval = float(max_interval)
        self._intervals = {lane_id: self.poll_interval
                           for lane_id in self.lanes}
        self._next_due: dict = {}
        self._seen: dict = {}   # lane id -> open task ids at its last poll
        self._polling: dict = {}  # lane id -> its latest poll thread
        self._lock = threading.RLock()
        self._stop_flag = threading.Event()
        self._checked = threading.Event()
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

    def start(self, wait=None):
        """Check open tasks, then run the poll loop.

        Returns when the first check is done, or after ``wait`` seconds
        while it goes on. Does nothing when already running.
        """
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            # New for each start: a loop told to stop, but still waiting
            # for a slow lane, must not be revived by this one.
            stop = self._stop_flag = threading.Event()
            checked = self._checked = threading.Event()
            self._thread = threading.Thread(
                target=self._run, args=(stop, checked),
                name="switchboard-watcher", daemon=True)
            self._thread.start()
        checked.wait(wait)   # checked before work is accepted

    def stop(self, timeout=None):
        """Stop the loop and join its thread; stored events are kept."""
        self._stop_flag.set()
        with self._lock:
            thread, self._thread = self._thread, None
        if thread is not None and thread.is_alive():
            thread.join(timeout)

    def _run(self, stop, checked):
        try:
            self.recover()
        except Exception:
            logger.warning("the first check of open tasks failed")
        finally:
            checked.set()
        while not stop.is_set():
            try:
                self.tick()
            except Exception:   # a busy ledger must not end the loop
                logger.warning("watcher pass failed; trying again")
                stop.wait(1.0)
            stop.wait(self._sleep_for())

    def _sleep_for(self):
        if not self._next_due:
            return self.poll_interval
        # Never longer than the normal interval: ``tick`` looks for new
        # work on a lane that backed off.
        due = min(self._next_due.values()) - self._now()
        return max(min(due, self.poll_interval), 0.05)

    # -- polling -----------------------------------------------------------

    def recover(self):
        """Poll every open task now; ``start()`` calls this first."""
        now = self._now()
        for lane_id in self.lanes:
            self._next_due.setdefault(lane_id, now + self._intervals[lane_id])
        for lane_id in list(self.lanes):
            self._check_lane(lane_id, self._stop_flag)

    def tick(self):
        """One pass: poll the lanes whose interval has come, and any
        backed-off lane that was given a new task."""
        now = self._now()
        for lane_id in list(self._next_due):
            if self._next_due[lane_id] <= now or self._has_new_task(lane_id):
                self._check_lane(lane_id, self._stop_flag)

    def _check_lane(self, lane_id, stop):
        """Poll one lane on its own thread, unless it is still busy."""
        self._next_due[lane_id] = self._now() + self._intervals[lane_id]
        last = self._polling.get(lane_id)
        if stop.is_set() or (last is not None and last.is_alive()):
            return
        errors = []

        def work():
            try:
                self._poll_lane(lane_id, stop)
            except Exception as exc:   # the ledger, not the lane
                errors.append(exc)

        thread = self._polling[lane_id] = threading.Thread(
            target=work, name=f"switchboard-poll-{lane_id}", daemon=True)
        thread.start()
        thread.join(LANE_WAIT)
        if errors:
            raise errors[0]

    def _has_new_task(self, lane_id):
        if self._intervals[lane_id] <= self.poll_interval:
            return False   # due soon anyway
        return any(task["id"] not in self._seen.get(lane_id, ())
                   for task in self.ledger.open_tasks(lane=lane_id))

    def _poll_lane(self, lane_id, stop):
        """Poll one lane's open tasks; a broken lane backs off.

        One task whose poll raises never stops the other tasks on the
        same lane; a lane that could answer for none of its tasks
        doubles its interval (capped), the others keep the schedule.
        """
        polled = failed = 0
        tasks = self.ledger.open_tasks(lane=lane_id)
        self._seen[lane_id] = {task["id"] for task in tasks}
        for task in tasks:
            if stop.is_set():
                return
            try:
                failed += self._poll_task(task)
            except Exception:
                failed += 1   # a broken lane, never a broken loop
            polled += 1
        if polled and failed == polled:   # one lost task slows nobody else
            self._intervals[lane_id] = min(
                self._intervals[lane_id] * 2, self.max_interval)
        else:
            self._intervals[lane_id] = self.poll_interval
        self._next_due[lane_id] = self._now() + self._intervals[lane_id]

    def _poll_task(self, task):
        """Store what is new. True when the lane could not tell: a real
        lane reports its own errors as ``unknown`` and never raises."""
        lane = self.lanes.get(task["lane"])
        if lane is None or not task.get("external_id"):
            return False   # nothing dispatched, or no lane to ask
        state = None
        for event in lane.poll(task["external_id"]) or []:
            # Stored once per (task id, key), never judged by its words;
            # a write that fails leaves no key, so it is stored next time.
            self.ledger.add_event(
                task["id"], event.kind, event.summary,
                link=getattr(event, "link", None),
                key=getattr(event, "key", None))
            state = _EVENT_STATES.get(event.kind, state)
        if state is not None:   # the newest event says where it stands
            self.ledger.move_open_task(task["id"], state)
        return state == "unknown"
