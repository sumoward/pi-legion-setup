"""Lane interface for the switchboard (see switchboard/CONTRACT.md).

Every AI looks the same to the switchboard through :class:`Lane`.
Subclasses override the underscored hooks (``_check_health``,
``_dispatch``, ``_poll``, ``_cancel``, ``_converse``, ``_interrupt``);
the public methods wrap those hooks so the contract's safety rules hold
even when an adapter misbehaves:

- ``health()`` never raises; a broken check reports ``ok=False``.
- a ``paid`` lane refuses to dispatch or converse unless ``allow_paid``
  was set for it (the lane file sets that flag; see the registry job).
- ``poll()`` that cannot confirm what happened reports an ``unknown``
  event.  It never reports success by default.
- ``cancel()`` / ``interrupt()`` are best effort and never raise.

A task passed to ``dispatch`` is whatever the ledger hands over: an
object with a ``client_id`` attribute or a mapping with a
``"client_id"`` key.  Dispatch must be idempotent on that id.
"""

from __future__ import annotations

import abc
import os
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any

COST_CLASSES = ("free", "included", "paid")

# The contract lists progress/question/completion/failure and separately
# requires a lane that cannot confirm an outcome to report "unknown";
# "unknown" is therefore a kind too, never a success.
EVENT_KINDS = ("progress", "question", "completion", "failure", "cancelled",
               "unknown")


# What a program needs to run here, and our own settings; nothing else is
# passed on, and never a name that looks like a secret.
_PASSED_ON = re.compile(
    r"(?:HOME|PATH|USER|LOGNAME|SHELL|PWD|LANG|LANGUAGE|TZ|TERM|TMPDIR"
    r"|SSH_AUTH_SOCK|HERDR_BIN|DBUS_SESSION_BUS_ADDRESS|(?:LC|XDG|WSL|PI)_\w+"
    r"|(?:HTTPS?|ALL|NO)_PROXY)", re.IGNORECASE)
_SECRET_NAME = re.compile(r"KEY|TOKEN|SECRET|PASSW|CREDENTIAL", re.IGNORECASE)


def lane_environment(overrides: Mapping[str, str | None] | None = None) -> dict[str, str]:
    """The environment for a lane's own program, without our secrets.

    The gateway holds the device token and other lanes' keys; a lane's
    program is not handed them. What a lane does need is named in its
    ``env`` overrides, where ``None`` removes a variable.
    """
    env = {name: value for name, value in os.environ.items()
           if _PASSED_ON.fullmatch(name) and not _SECRET_NAME.search(name)}
    for name, value in (overrides or {}).items():
        if value is None:
            env.pop(name, None)
        else:
            env[name] = str(value)
    return env


class LaneError(RuntimeError):
    """A lane could not do what was asked."""


class PaidLaneRefused(LaneError):
    """A paid lane was asked to run without ``allow_paid`` set."""


@dataclass(frozen=True)
class Health:
    """Result of ``Lane.health()``: ``ok`` plus a plain-words detail."""

    ok: bool
    detail: str = ""


@dataclass(frozen=True)
class LaneEvent:
    """One thing that happened to a dispatched task.

    ``key`` is stable for the same happening, so a watcher polling
    repeatedly can drop repeats by key.  ``kind`` is one of
    :data:`EVENT_KINDS`.
    """

    key: str
    kind: str
    summary: str
    link: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.key, str) or not self.key:
            raise ValueError("LaneEvent key must be a non-empty string")
        if self.kind not in EVENT_KINDS:
            raise ValueError(
                f"LaneEvent kind must be one of {EVENT_KINDS}, got {self.kind!r}"
            )
        if not isinstance(self.summary, str) or not self.summary:
            raise ValueError("LaneEvent summary must be a non-empty string")


def task_field(task: Any, name: str, default: Any = None) -> Any:
    """Read ``name`` from a task object or mapping, else ``default``."""
    if isinstance(task, Mapping):
        return task.get(name, default)
    return getattr(task, name, default)


def task_client_id(task: Any) -> str:
    """The idempotency key of a task; raises if it has none."""
    client_id = task_field(task, "client_id")
    if client_id is None or str(client_id) == "":
        raise ValueError("task has no client_id; dispatch cannot be idempotent")
    return str(client_id)


class Lane(abc.ABC):
    """One AI the switchboard can dispatch work to or talk with.

    ``live=True`` lanes can hold a spoken conversation via
    :meth:`converse`.  ``cost_class`` is ``free``, ``included`` or
    ``paid``.  ``private_ok`` says whether private text may be sent
    here.  ``allow_paid`` comes from the lane file and is the only way
    a ``paid`` lane will run.
    """

    def __init__(
        self,
        id: str,
        name: str | None = None,
        *,
        live: bool = False,
        cost_class: str = "free",
        private_ok: bool = False,
        allow_paid: bool = False,
    ) -> None:
        if not isinstance(id, str) or not id:
            raise ValueError("lane id must be a non-empty string")
        if cost_class not in COST_CLASSES:
            raise ValueError(
                f"cost_class must be one of {COST_CLASSES}, got {cost_class!r}"
            )
        self.id = id
        self.name = name if name else id
        self.live = bool(live)
        self.cost_class = cost_class
        self.private_ok = bool(private_ok)
        self.allow_paid = bool(allow_paid)

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<{type(self).__name__} {self.id!r} live={self.live}>"

    # -- safety helpers -------------------------------------------------

    def check_paid(self) -> None:
        """Raise :class:`PaidLaneRefused` if this paid lane may not run."""
        if self.cost_class == "paid" and not self.allow_paid:
            raise PaidLaneRefused(
                f"{self.name} is a paid lane and allow_paid is not set for it"
            )

    def unknown_event(self, external_id: str, detail: str = "") -> LaneEvent:
        """The honest answer when an outcome cannot be confirmed."""
        summary = f"{self.name} cannot confirm what happened to {external_id}"
        if detail:
            summary = f"{summary}: {detail}"
        return LaneEvent(key=f"{external_id}:unknown", kind="unknown", summary=summary)

    # -- public interface (contract) ------------------------------------

    def health(self) -> Health:
        """``ok``/``detail``; never raises."""
        if self.cost_class == "paid" and not self.allow_paid:
            return Health(False, f"{self.name} is paid and allow_paid is not set")
        try:
            result = self._check_health()
        except Exception as exc:  # a broken check is a health result
            return Health(False, f"{self.name} health check failed: {exc}")
        if isinstance(result, Health):
            return result
        return Health(bool(result), "" if result else f"{self.name} is not available")

    def dispatch(self, task: Any) -> str:
        """Give ``task`` to this lane; return its external id.

        Idempotent on ``task.client_id``: dispatching the same client
        id twice must return the same external id and start one job.
        """
        self.check_paid()
        task_client_id(task)  # refuse work we cannot make idempotent
        return self._dispatch(task)

    def poll(self, external_id: str) -> list[LaneEvent]:
        """Events for a dispatched task, each with a stable key.

        An adapter that errors or cannot confirm the outcome yields an
        ``unknown`` event, never a completion.
        """
        try:
            events = self._poll(external_id)
        except Exception as exc:
            return [self.unknown_event(external_id, str(exc))]
        # An empty list means "no news", which is not success; an
        # adapter that cannot confirm an outcome returns unknown.
        return list(events)

    def cancel(self, external_id: str) -> bool:
        """Cancel dispatched work; True only if this call cancelled it."""
        try:
            return bool(self._cancel(external_id))
        except Exception:
            return False

    def converse(self, session: Any, text: str) -> Iterator[str]:
        """Stream a spoken reply as text pieces.  Live lanes only."""
        self.check_paid()
        if not self.live:
            raise LaneError(f"{self.name} is not a live lane and cannot converse")
        return self._converse(session, text)

    def interrupt(self, session: Any) -> None:
        """Stop the reply streaming in ``session``; never raises.

        Interrupting speech never cancels dispatched work.
        """
        try:
            self._interrupt(session)
        except Exception:
            pass

    # -- hooks for adapters ----------------------------------------------
    # Defaults are the safe answers: not healthy-checked beyond paid,
    # no dispatched work accepted, outcome unknown, nothing cancelled,
    # no conversation.  An adapter overrides what it can really do.

    def _check_health(self) -> Health:
        return Health(True, f"{self.name} is available")

    def _dispatch(self, task: Any) -> str:
        raise LaneError(f"{self.name} does not accept dispatched work")

    def _poll(self, external_id: str) -> list[LaneEvent]:
        return [self.unknown_event(external_id)]

    def _cancel(self, external_id: str) -> bool:
        return False

    def _converse(self, session: Any, text: str) -> Iterator[str]:
        raise LaneError(f"{self.name} cannot hold a conversation")

    def _interrupt(self, session: Any) -> None:
        return None
