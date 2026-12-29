"""Approval rules (SB-20, see switchboard/CONTRACT.md).

An approval names one exact action and target and stores a SHA-256 of
both. It expires in ten minutes and may be used once. Voice may list,
reject or hold; only a tap on the card may accept, and accepting only
hands the target address back so the page can open the real page (for
a merge, the GitHub pull request) where Brian acts under his own
sign-in. The switchboard itself executes nothing: nothing here calls a
lane, a shell, a network or a browser.

Rules enforced here (the success criteria of the job):

- Voice cannot accept: ``decide(..., "accept")`` only succeeds from the
  tap device; every other channel is refused and the card stays
  pending.
- A changed target voids the card: ``check_target`` recomputes the
  digest of action and target; a mismatch moves the card to ``void``
  and every later decision is refused.
- An expired or used card is refused: expiry is checked against the
  clock on every decision, and a card is ``pending`` exactly once.
- Text is data: a lane report that says "approved" is words, never a
  decision. Only this module's explicit calls decide anything.

Storage is the ledger's ``approvals`` table (the contract's schema).
``ledger.py`` has no approvals API and is not a file of this job, so
the store uses its private writer (``_conn``/``_lock``/``_write``) and
its redaction helper; that coupling is deliberate and flagged as an
open question for a future job that may add a ledger approvals API.
Stored text is redacted exactly like the ledger's own text.

The clock follows ``core.Switchboard``: ``None`` (real wall-clock
time), a callable returning seconds, or an object with ``now()``.
Expiry uses wall-clock epoch seconds, matching the ledger's
timestamps, so ``expires`` survives a restart.
"""

from __future__ import annotations

import hashlib
import time

from .ledger import _redact

__all__ = [
    "ALLOWED_TARGETS",
    "DECISIONS",
    "EXPIRY_SECONDS",
    "TAP_DEVICE",
    "VOICE_DEVICE",
    "ApprovalStore",
    "allowed_target",
    "target_digest",
]

# A card lives ten minutes (the contract), in wall-clock seconds.
EXPIRY_SECONDS = 600.0
# The only decision channels. "tap" is the one that may accept; voice
# may list, reject or hold, never accept.
TAP_DEVICE = "tap"
VOICE_DEVICE = "voice"
DECISIONS = ("accept", "reject", "hold", "list")
# The allowed list of target addresses (hard-coded: no config file is
# editable in this job). Only exact https prefixes count, so
# "https://github.com.evil.example/" is not github.com.
ALLOWED_TARGETS = ("https://github.com/",)

_PENDING = "pending"


def target_digest(action, target):
    """SHA-256 of the exact action and target, newline separated."""
    return hashlib.sha256(f"{action}\n{target}".encode("utf-8")).hexdigest()


def allowed_target(url):
    """True only for an address on the allowed list (https prefix)."""
    if not isinstance(url, str) or not url.startswith("https://"):
        return False
    return any(url.startswith(prefix) for prefix in ALLOWED_TARGETS)


class ApprovalStore:
    """The approval rules over the ledger's approvals table."""

    def __init__(self, ledger, clock=None):
        self.ledger = ledger
        self.clock = clock

    # -- clock -----------------------------------------------------------

    def _now(self):
        clock = self.clock
        if clock is None:
            return time.time()
        if callable(clock):
            return float(clock())
        for name in ("now", "time"):
            method = getattr(clock, name, None)
            if callable(method):
                return float(method())
        raise TypeError("clock must be callable or have now()/time()")

    # -- rows ------------------------------------------------------------

    def _row(self, approval_id):
        with self.ledger._lock:
            row = self.ledger._conn.execute(
                "SELECT * FROM approvals WHERE id=?", (approval_id,)).fetchone()
        return dict(row) if row else None

    def get(self, approval_id):
        """The card row, or None. Expiry is applied on read, once."""
        row = self._row(approval_id)
        if row is None:
            return None
        self._expire_if_due(row, self._now())
        return self._row(approval_id)

    def pending(self, now=None):
        """Cards still pending (not expired, not decided), oldest first."""
        now = self._now() if now is None else float(now)
        rows = []
        for row in self.list():
            if row["state"] == _PENDING and self._expired(row, now):
                self._set_state(row["id"], "expired")
                row = self._row(row["id"])
            if row["state"] == _PENDING:
                rows.append(row)
        return rows

    def list(self):
        with self.ledger._lock:
            rows = self.ledger._conn.execute(
                "SELECT * FROM approvals ORDER BY id").fetchall()
        return [dict(r) for r in rows]

    # -- creation ----------------------------------------------------------

    def request(self, task_id, action, target, expires=None):
        """Create one pending card: digest of action and target, expiry.

        ``expires`` overrides the ten-minute expiry (tests only); it is
        wall-clock epoch seconds like the ledger's timestamps.
        """
        if not action or not target:
            raise ValueError("an approval names an action and a target")
        now = self._now()
        expiry = float(expires) if expires is not None else now + EXPIRY_SECONDS
        with self.ledger._lock, self.ledger._write():
            cur = self.ledger._conn.execute(
                "INSERT INTO approvals (task_id, action, target, digest,"
                " state, expires) VALUES (?,?,?,?,?,?)",
                (task_id, _redact(action), _redact(target),
                 target_digest(action, target), _PENDING, expiry))
            row = self.ledger._conn.execute(
                "SELECT * FROM approvals WHERE id=?",
                (cur.lastrowid,)).fetchone()
        return dict(row)

    # -- the rules -----------------------------------------------------------

    def _expired(self, row, now):
        expires = row.get("expires")
        return expires is not None and now >= float(expires)

    def _expire_if_due(self, row, now):
        if row["state"] == _PENDING and self._expired(row, now):
            self._set_state(row["id"], "expired")

    def _set_state(self, approval_id, state, device=None, now=None):
        with self.ledger._lock, self.ledger._write():
            if device is None:
                self.ledger._conn.execute(
                    "UPDATE approvals SET state=? WHERE id=?",
                    (state, approval_id))
            else:
                self.ledger._conn.execute(
                    "UPDATE approvals SET state=?, decided_by=?, decided_at=?"
                    " WHERE id=?", (state, device, self._now() if now is None
                                    else float(now), approval_id))

    def check_target(self, approval_id, action, target):
        """Recheck the stored digest. A changed action or target voids.

        Returns True when the card still means what it was created for.
        A mismatch moves the card to ``void`` for good.
        """
        row = self._row(approval_id)
        if row is None:
            return False
        if row["state"] != _PENDING:
            return row["state"] != "void"
        fresh = target_digest(action, target)
        if fresh != row["digest"]:
            self._set_state(approval_id, "void")
            return False
        return True

    def decide(self, approval_id, decision, device, now=None):
        """One decision on one card. Returns ``(row_or_None, reason)``.

        ``decision`` is ``accept`` / ``reject`` / ``hold`` / ``list``;
        ``device`` is the channel deciding (``tap`` or ``voice``).
        Only a tap may accept, only a pending, unexpired, untouched
        card decides anything, and an accepted card is used once.
        ``list`` changes nothing and always returns the card.
        """
        if decision not in DECISIONS:
            return None, f"unknown decision: {decision!r}"
        row = self.get(approval_id)
        if row is None:
            return None, f"there is no approval {approval_id}"
        if decision == "list":
            return row, ""
        now = self._now() if now is None else float(now)
        if row["state"] == "expired" or self._expired(row, now):
            if row["state"] != "expired":
                self._set_state(approval_id, "expired")
            return None, f"approval {approval_id} has expired"
        if row["state"] != _PENDING:
            return None, (f"approval {approval_id} is {row['state']};"
                          " it has already been used")
        if decision == "accept":
            if device != TAP_DEVICE:
                return None, ("only a tap on the card can accept;"
                              " nothing has been approved")
            if not allowed_target(row["target"]):
                return None, ("that target is not on the allowed list;"
                              " the card stays pending")
        state = {"accept": "approved", "reject": "rejected",
                 "hold": "held"}[decision]
        self._set_state(approval_id, state, device=device, now=now)
        return self._row(approval_id), ""

    def accept_by_tap(self, approval_id):
        """The tap path: returns ``(url_or_None, reason)``.

        On success the url is the target address for the page to open;
        this module opens nothing itself. The card is used once: a
        second tap is refused.
        """
        row, reason = self.decide(approval_id, "accept", TAP_DEVICE)
        if row is None:
            return None, reason
        return row["target"], ""

    def reject(self, approval_id, device=VOICE_DEVICE):
        return self.decide(approval_id, "reject", device)

    def hold(self, approval_id, device=VOICE_DEVICE):
        return self.decide(approval_id, "hold", device)