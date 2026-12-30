"""Scripted fake lanes for tests and for lanes not built yet.

No network, no sleeping by default, deterministic.  Both fakes record
what they were asked to do so tests in later jobs can assert on it:

- ``dispatch_calls``: every task handed to ``dispatch``, in order.
- ``tasks``: external id -> the first task dispatched under it.
- ``cancelled``: external ids this lane actually cancelled.
- ``conversations``: ``(session, text)`` pairs handed to ``converse``.
- ``interrupted``: sessions handed to ``interrupt``, in order.

Options shared by both fakes: ``fail`` (work fails / talk raises),
``hang`` (work never finishes / talk stalls until interrupted),
``healthy`` / ``health_detail`` / ``health_error`` for health checks,
plus the usual lane fields (``cost_class``, ``private_ok``,
``allow_paid``).  A paid fake refuses exactly like a real paid lane.
"""

from __future__ import annotations

import threading
from collections.abc import Iterable, Iterator
from typing import Any

from .base import Health, Lane, LaneError, LaneEvent, task_client_id, task_field


class _FakeLane(Lane):
    """Dispatch/poll/cancel bookkeeping shared by the two fakes."""

    def __init__(
        self,
        id: str,
        name: str | None = None,
        *,
        fail: bool = False,
        hang: bool = False,
        events: Iterable[LaneEvent] | None = None,
        healthy: bool = True,
        health_detail: str = "",
        health_error: BaseException | None = None,
        **lane_kwargs: Any,
    ) -> None:
        super().__init__(id, name, **lane_kwargs)
        if fail and hang:
            raise ValueError("a fake lane cannot both fail and hang")
        self.fail = bool(fail)
        self.hang = bool(hang)
        self.events = list(events) if events is not None else None
        if self.events is not None and not all(
            isinstance(event, LaneEvent) for event in self.events
        ):
            raise ValueError("events must be LaneEvent instances")
        self.healthy = bool(healthy)
        self.health_detail = health_detail
        self.health_error = health_error

        self.dispatch_calls: list[Any] = []
        self.tasks: dict[str, Any] = {}
        self.cancelled: list[str] = []
        self.conversations: list[tuple[Any, str]] = []
        self.interrupted: list[Any] = []

        self._by_client_id: dict[str, str] = {}
        self._finished: set[str] = set()
        self._counter = 0
        self._lock = threading.Lock()
        self._stop: dict[Any, threading.Event] = {}

    # -- health ----------------------------------------------------------

    def _check_health(self) -> Health:
        if self.health_error is not None:
            raise self.health_error
        if not self.healthy:
            return Health(False, self.health_detail or f"{self.name} is unavailable")
        return Health(True, self.health_detail or f"{self.name} is available")

    # -- dispatched work ---------------------------------------------------

    def _dispatch(self, task: Any) -> str:
        client_id = task_client_id(task)
        with self._lock:
            self.dispatch_calls.append(task)
            external_id = self._by_client_id.get(client_id)
            if external_id is None:
                self._counter += 1
                external_id = f"{self.id}-{self._counter}"
                self._by_client_id[client_id] = external_id
                self.tasks[external_id] = task
            return external_id

    def _scripted_events(self, external_id: str) -> list[LaneEvent]:
        if self.events is not None:
            return list(self.events)
        task = self.tasks[external_id]
        title = task_field(task, "title") or task_field(task, "prompt") or "the task"
        progress = LaneEvent(
            key=f"{external_id}:progress",
            kind="progress",
            summary=f"{self.name} is working on {title}",
        )
        if self.hang:
            return [progress]
        if self.fail:
            return [
                progress,
                LaneEvent(
                    key=f"{external_id}:failure",
                    kind="failure",
                    summary=f"{self.name} failed at {title}",
                ),
            ]
        return [
            progress,
            LaneEvent(
                key=f"{external_id}:completion",
                kind="completion",
                summary=f"{self.name} finished {title}",
            ),
        ]

    def _poll(self, external_id: str) -> list[LaneEvent]:
        with self._lock:
            if external_id not in self.tasks:
                return [self.unknown_event(external_id, "no such task on this lane")]
            if external_id in self.cancelled:
                return [
                    LaneEvent(
                        key=f"{external_id}:cancelled",
                        kind="failure",
                        summary=f"{self.name} cancelled {external_id}",
                    )
                ]
            events = self._scripted_events(external_id)
            if any(event.kind in ("completion", "failure") for event in events):
                self._finished.add(external_id)
            return events

    def _cancel(self, external_id: str) -> bool:
        with self._lock:
            if (
                external_id not in self.tasks
                or external_id in self.cancelled
                or external_id in self._finished
            ):
                return False
            self.cancelled.append(external_id)
            return True

    # -- interruption ------------------------------------------------------

    @staticmethod
    def _session_key(session: Any) -> Any:
        """Dict key for a session, hashable or not."""
        try:
            hash(session)
        except TypeError:
            return ("id", id(session))
        return ("value", session)

    def _interrupt(self, session: Any) -> None:
        with self._lock:
            self.interrupted.append(session)
            stop = self._stop.get(self._session_key(session))
        if stop is not None:
            stop.set()


class FakeWorkLane(_FakeLane):
    """Async work only: dispatch now, poll for the result later.

    ``live`` is False, so ``converse`` refuses.  By default a task
    reports progress then completion on the first poll, and the same
    events (same keys) on every later poll.  ``fail=True`` reports a
    failure instead; ``hang=True`` reports progress for ever;
    ``events=[...]`` scripts the exact events a known task reports.
    Polling an external id this lane never issued reports ``unknown``,
    never success.
    """

    def __init__(self, id: str = "fake-work", name: str | None = "Fake Work", **kwargs: Any) -> None:
        if kwargs.pop("live", False):
            raise ValueError("FakeWorkLane is async work; use FakeTalkLane for live")
        kwargs["live"] = False
        super().__init__(id, name, **kwargs)


class FakeTalkLane(_FakeLane):
    """A live lane: ``converse`` streams a scripted reply word by word.

    The reply is ``reply`` (or ``pieces``, streamed verbatim); by
    default it echoes what it heard.  ``interrupt(session)`` stops the
    stream for that session between pieces, and wakes a hanging one.
    ``fail=True`` raises :class:`LaneError` when the reply is read;
    ``hang=True`` streams the first piece then stalls until
    interrupted.  ``delay`` pauses between pieces (interrupt wakes it
    at once).  Dispatched work behaves as on :class:`FakeWorkLane`.
    """

    def __init__(
        self,
        id: str = "fake-talk",
        name: str | None = "Fake Talk",
        *,
        reply: str | None = None,
        pieces: Iterable[str] | None = None,
        delay: float = 0.0,
        **kwargs: Any,
    ) -> None:
        if reply is not None and pieces is not None:
            raise ValueError("give reply or pieces, not both")
        if not kwargs.pop("live", True):
            raise ValueError("FakeTalkLane is live; use FakeWorkLane for async work")
        kwargs["live"] = True
        super().__init__(id, name, **kwargs)
        self.reply = reply
        self.pieces = list(pieces) if pieces is not None else None
        self.delay = float(delay)

    def _reply_pieces(self, text: str) -> list[str]:
        if self.pieces is not None:
            return list(self.pieces)
        reply = self.reply if self.reply is not None else f"{self.name} heard: {text}"
        words = reply.split()
        return [word + " " for word in words[:-1]] + words[-1:]

    def _converse(self, session: Any, text: str) -> Iterator[str]:
        # Set up eagerly, before returning the iterator, so an
        # interrupt that lands before the first piece is read still
        # counts, and a fresh conversation is not poisoned by an
        # interrupt aimed at the previous one.
        stop = threading.Event()
        with self._lock:
            self.conversations.append((session, text))
            self._stop[self._session_key(session)] = stop
        pieces = self._reply_pieces(text)
        return self._stream(session, stop, pieces)

    def _stream(
        self, session: Any, stop: threading.Event, pieces: list[str]
    ) -> Iterator[str]:
        try:
            if self.fail:
                raise LaneError(f"{self.name} failed to answer")
            if self.hang and not pieces:
                stop.wait()  # stalls until interrupt(session)
                return
            for index, piece in enumerate(pieces):
                if stop.is_set():
                    return
                if index and self.delay > 0 and stop.wait(self.delay):
                    return
                yield piece
                if self.hang:
                    stop.wait()  # stalls until interrupt(session)
                    return
        finally:
            with self._lock:
                key = self._session_key(session)
                if self._stop.get(key) is stop:
                    del self._stop[key]
