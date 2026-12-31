"""Switchboard core (SB-07, see switchboard/CONTRACT.md).

One place decides what happens, for typed and spoken input alike:
``Switchboard(ledger, lanes, clock).handle(session, text) -> list[Out]``.

API decisions (the contract leaves these open; later jobs rely on them):

- ``lanes`` is a mapping of lane id -> lane, or an iterable of lanes
  (keyed by each lane's ``id``).
- ``clock`` is injectable so tests never sleep. It may be ``None``
  (real monotonic time; a timer sends delayed dispatches), a callable
  returning seconds, or an object with ``now()`` / ``monotonic()`` /
  ``time()``. If the clock object also has ``call_later(delay, fn)``
  (or ``schedule`` / ``after``), that is used to send a dispatch when
  its delay expires; otherwise the caller drives :meth:`Switchboard.tick`.
- A dispatch is confirmed at once as "<Name>, task <n>, <title>"
  (plus ", async" for a lane with ``live=False``), written to the
  ledger as ``queued``, and only handed to the lane 2 seconds later.
  "no" / "cancel that" inside that window stops it before the lane
  ever sees it; "yes" sends it at once. Due dispatches are also sent
  at the start of the next ``handle`` call, so a caller that never
  ticks still makes progress, just late. A lane that raises on
  dispatch becomes a spoken failure (returned by ``tick`` / the next
  ``handle``), never a crash, and the task is marked ``failed``.
- Focus is per session: a dispatch to one lane focuses it, so a bare
  follow-up goes there. A dispatch to several lanes clears focus
  rather than guessing. ``switchboard`` and ``hang_up`` clear it.
- ``hold`` keeps the text per session and asks who it is for; a bare
  name ("Claude", "for Paul") then dispatches the kept text. A bare
  name with nothing held just focuses that lane.
- ``status`` polls every open task through its lane before answering,
  stores new events (deduplicated by the lane event's stable key),
  moves task states, and builds a report read one line at a time:
  the first line is spoken, ``next`` advances, ``repeat`` repeats.
  ``stop`` stops speaking and never cancels work or a pending
  dispatch; the report is kept, so ``next`` / ``repeat`` still work.
- Catch up (SB-25): the exact control phrases ``catch me up``,
  ``what needs me`` and ``what is waiting on me`` read only the ledger
  (no lane poll, no model), say how many things need Brian, then walk
  open approvals, blocked/awaiting_approval/unknown tasks, failures and
  finished work one at a time through the report. An event-backed item
  is marked spoken only when ``next`` reads it; unresolved approvals
  and blocked/awaiting/unknown tasks stay listed until resolved.
- Live conversation (SB-15): ``connect`` puts a live lane on the line
  per session and says who is on the line; while connected, everything
  that is not a reserved control phrase goes to that lane through
  ``lane.converse``. The answer streams in a background thread (so a
  barge-in can interrupt it), its pieces are data: passed through
  ``speaker.speakable``, spoken and stored as ledger turns, never
  routed. ``switchboard`` and ``hang_up`` leave the conversation; a
  new question or "stop" cuts off a running answer, and the interrupted
  answer is marked "[cut off]" on its ledger turns row. "Give that to
  Paul" reads the last answer back and turns it into a task for Paul
  after the usual 2-second "no" window. A lane with ``live=False`` is
  said to answer later, and the next utterance is offered as a message
  (an async task). Two sessions never share a connection, history or
  turns: the lane gets the session key as its conversation token.
- Ask everyone (SB-19): ``ask_all`` puts one question to every
  enabled live lane separately, each with its own token
  ``(session, lane)``, so no lane sees another's answer and sessions
  never share history. Pieces are data: cleaned through
  ``speaker.speakable`` into the report line, never routed. The header
  is spoken at once; every finished answer is appended as a report
  line, read one at a time with ``next`` / ``repeat`` (``stop`` keeps
  the report). A lane that has not answered within ``ASK_TIMEOUT``
  seconds is interrupted and skipped, and the skip is said, so one
  slow lane never delays the others. A lane with ``private_ok=False``
  is left out of the private call and that is said; lanes with
  ``live=False`` are not asked. ``ask_all`` is a control phrase, so it
  works while connected without hanging up, and focus is untouched.
- An ``approval`` route only shows a card
  (``Out(kind="card", data={"approval": ref})``); it executes
  nothing, approves nothing and touches no lane. With an
  ``approvals`` store (``approvals.ApprovalStore``, SB-20) the card
  carries the action, target, expiry and state as data, voice
  "reject" / "hold" phrases decide through the store (recorded with
  the voice device), and every accept attempt is refused: only a tap
  on the card may accept (see ``approvals.py``). A lane report that
  says "approved" is words: it is stored and spoken, never a decision.
- No lane can hold up the rest: dispatch, poll, cancel and interrupt
  run on their own thread and are waited for at most ``LANE_WAIT``
  seconds. A slow dispatch is recorded when it ends; a lane still busy
  with an earlier call is not asked for status again until it is back.
- ``recover(session)``, called once before work is accepted, picks up
  confirmed tasks a restart cut off. One never handed over waits until
  ``tick(session)`` has announced it, so somebody is there to say "no",
  and is sent ``RECOVERED_DELAY`` seconds later. One that was being handed over may or may not
  have arrived, so it becomes ``unknown`` and that is said.
- Text coming back from a lane is data: it is spoken (through
  ``speaker.speakable``) and stored, never routed as a command.
"""

from __future__ import annotations

import re
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass, field

from .router import ALIASES, LANES, parse
from .speaker import speakable

__all__ = ["ASK_TIMEOUT", "DISPATCH_DELAY", "Out", "Switchboard"]

DISPATCH_DELAY = 2.0
# A lane that has not answered within this many seconds is skipped
# and the skip is said (SB-19).
ASK_TIMEOUT = 45.0
# The exact words a lane uses when the local model is busy (SB-13);
# core says them verbatim instead of a generic failure.
BUSY_MESSAGE = "the local model is busy"
# The longest one lane may hold up everybody else. A call that takes
# longer goes on by itself, and its result is taken in when it comes.
LANE_WAIT = 3.0
# A task still being handed over after this long is mentioned, once.
SEND_LIMIT = 60.0
# A task picked up after a restart is announced first; saying so takes
# longer than the usual delay, and "no" must still be in time.
RECOVERED_DELAY = 10.0
# A bare spoken name (or a leave-a-message offer) takes the next
# words only briefly; later ambient speech must not become a task.
MESSAGE_FOR_SECONDS = 30.0
_OUT_KINDS = ("say", "show", "card", "state")
_SPOKEN_NAMES = {"codex": "ChatGPT", "pi": "Pi"}
_NO_WORDS = {"no", "nope", "don't", "dont", "do not", "never mind", "nevermind"}
_YES_WORDS = {"yes", "yeah", "yep", "go ahead", "send it", "do it",
              "uh-huh", "uh huh", "mm-hmm", "mm hmm", "mhm"}
# Lane event kind -> ledger task state.
_EVENT_STATES = {
    "progress": "running",
    "question": "blocked",
    "completion": "done",
    "failure": "failed",
    "cancelled": "cancelled",
    "unknown": "unknown",
}
_TERMINAL = ("done", "failed", "cancelled")
# Task states that need Brian's decision (SB-25 catch_up).
_NEEDS_STATES = ("blocked", "awaiting_approval", "unknown")
_NEEDS_WORDS = {"blocked": "is blocked and needs you",
                "awaiting_approval": "is waiting for approval",
                "unknown": "is unknown and I can't tell what happened"}
# The only address an approval card may be offered for (SB-26): exactly
# https://github.com/sumoward/<repo>/pull/<number>, no query, no fragment,
# no extra path, no other host or scheme.  Text is data, never an address.
_PR_LINK = re.compile(r"https://github\.com/sumoward/(?!\.{1,2}/)"
                      r"[A-Za-z0-9._-]+/pull/([1-9][0-9]*)")


def _pr_number(link):
    """The pull request number of a valid card address, or None."""
    match = _PR_LINK.fullmatch(link) if isinstance(link, str) else None
    return int(match.group(1)) if match else None


@dataclass(frozen=True)
class Out:
    """One thing for the caller to do: say it, show it, card, or state."""

    kind: str
    text: str = ""
    lane: str | None = None
    data: dict | None = None

    def __post_init__(self):
        if self.kind not in _OUT_KINDS:
            raise ValueError(f"unknown Out kind: {self.kind!r}")


class _LaneSlow(Exception):
    """The lane has not answered within LANE_WAIT; the call goes on."""


@dataclass
class _Session:
    focus: str | None = None
    held: str = ""
    report: list = field(default_factory=list)
    report_index: int = 0
    report_events: dict = field(default_factory=dict)  # report line -> event id (SB-25)
    report_prs: dict = field(default_factory=dict)    # report line -> (task id, pr number, url) (SB-26)
    last_say: str = ""
    task_ids: list = field(default_factory=list)
    last_batch: list = field(default_factory=list)
    connected: str | None = None    # live lane on the line (SB-15)
    active: object = None           # running answer (_Active), or None
    previous: dict = field(default_factory=dict)  # lane -> latest answer, perhaps still ending
    message_for: str | None = None  # lane offered a message (live=False)
    message_for_until: float | None = None  # clock time the offer lapses
    last_answer: str = ""           # last live answer, for "give that to"
    response_outs: list = field(default_factory=list)


@dataclass
class _Active:
    """One live answer being streamed in a background thread."""

    lane_id: str
    name: str
    token: object
    pieces: list = field(default_factory=list)
    cut: bool = False
    thread: object = None


@dataclass
class _Pending:
    task: dict
    lane_id: str
    session: str
    send_at: float
    timer: object = None
    told: bool = False  # Brian knows that it could not be saved yet


@dataclass
class _Ask:
    """One asked answer: its own thread, token and deadline (SB-19)."""

    session: str
    lane_id: str
    name: str
    question: str
    token: object
    report: list
    deadline: float
    key: str = field(default_factory=lambda: uuid.uuid4().hex)
    pieces: list = field(default_factory=list)
    skipped: bool = False
    done: bool = False
    timer: object = None
    thread: object = None


def _normalise(text):
    return re.sub(r"\s+", " ", (text or "").strip().lower()).strip(" .,?!;:")


def _title(text):
    """Short spoken title: first sentence, at most about 80 characters."""
    title = re.sub(r"\s+", " ", (text or "").strip()).strip(" .,?!;:")
    title = re.split(r"(?<=[.!?])\s+", title)[0].strip(" .,?!;:")
    if len(title) > 80:
        title = title[:80].rsplit(" ", 1)[0].rstrip(" ,;:") + "…"
    return title or "the task"


def _join_names(names):
    """Spoken list: "A", "A and B", "A, B and C"."""
    if len(names) == 1:
        return names[0]
    return ", ".join(names[:-1]) + " and " + names[-1]


def _spoken_name(lane_id, lane=None):
    if lane is not None and getattr(lane, "name", None):
        return str(lane.name)
    return _SPOKEN_NAMES.get(lane_id, str(lane_id).replace("_", " ").title())


class Switchboard:
    """Route utterances to lanes, keeping the ledger as the record."""

    def __init__(self, ledger, lanes, clock=None, *, dispatch_delay=DISPATCH_DELAY,
                 approvals=None):
        self.ledger = ledger
        self.approvals = approvals  # optional approvals.ApprovalStore (SB-20)
        if hasattr(lanes, "items"):
            self.lanes = dict(lanes)
        else:
            self.lanes = {lane.id: lane for lane in lanes}
        self.clock = clock
        self.dispatch_delay = float(dispatch_delay)
        self._lock = threading.RLock()
        self._sessions = {}
        self._pending = {}          # task id -> _Pending, not yet sent
        self._outbox = []           # (session, Out) from async sends
        self._seen_events = set()   # (task id, lane event key)
        self._threads = {}          # session key -> live answer threads
        self._asks = {}             # ask key -> _Ask, running (SB-19)
        self._told_news = set()     # events already handed to the page
        self._self_cancelled = set()  # tasks Brian cancelled here: no echo
        self._sending = {}          # task id -> (_Pending, since), being handed over
        self._said_slow = set()     # of those, the ones mentioned as slow
        self._cancel_late = set()   # of those, the ones to cancel on arrival
        self._recovered = {}        # session key -> task ids to announce
        self._slow = {}             # lane id -> calls that outlasted us
        self._client_id = None      # of the message being handled
        self._spoken = False        # and whether it came by voice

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

    def _offer_message(self, state, lane_id):
        state.message_for = lane_id
        state.message_for_until = self._now() + MESSAGE_FOR_SECONDS

    @staticmethod
    def _clear_message(state):
        state.message_for = None
        state.message_for_until = None

    def _schedule(self, delay, fn):
        """Ask the clock (or a real timer) to call fn later; may return
        a handle with cancel(), or None if the caller must tick()."""
        clock = self.clock
        if clock is None:
            timer = threading.Timer(delay, fn)
            timer.daemon = True
            timer.start()
            return timer
        for name in ("call_later", "schedule", "after"):
            method = getattr(clock, name, None)
            if callable(method):
                try:
                    return method(delay, fn)
                except Exception:
                    return None
        return None

    # -- asking a lane -----------------------------------------------------

    def _ask_lane(self, lane_id, fn, late=None):
        """``fn()`` on its own thread, waited for at most LANE_WAIT.

        Raises what ``fn`` raised, or ``_LaneSlow``; ``late(value,
        error)`` is then called under the lock when ``fn`` does end.
        A lane already known to be slow is not waited for again. The
        caller holds the lock, so ``fn`` must not need it.
        """
        guard, ended = threading.Lock(), threading.Event()
        box = {"value": None, "error": None, "left": False}

        def work():
            try:
                box["value"] = fn()
            except Exception as exc:
                box["error"] = exc
            with guard:
                ended.set()
                left = box["left"]
            if left:
                with self._lock:
                    self._slow[lane_id] -= 1
                    if late is not None:
                        late(box["value"], box["error"])

        threading.Thread(target=work, daemon=True).start()
        ended.wait(0.05 if self._slow.get(lane_id) else LANE_WAIT)
        with guard:
            if not ended.is_set():
                box["left"] = True
                self._slow[lane_id] = self._slow.get(lane_id, 0) + 1
                raise _LaneSlow(lane_id)
        if box["error"] is not None:
            raise box["error"]
        return box["value"]

    def _interrupt_lane(self, lane_id, token):
        lane = self.lanes.get(lane_id)
        if lane is not None:
            try:
                self._ask_lane(lane_id, lambda: lane.interrupt(token))
            except Exception:
                pass  # interrupt never raises, but never trust a lane

    # -- sessions and output ---------------------------------------------

    def _session(self, session):
        key = "default" if session is None else str(session)
        return key, self._sessions.setdefault(key, _Session())

    def _say(self, state, text, lane=None, data=None):
        state.last_say = text
        return Out("say", text, lane=lane, data=data)

    def _log_turn(self, session_key, speaker, text, lane=None):
        add_turn = getattr(self.ledger, "add_turn", None)
        if add_turn is not None and text:
            try:
                add_turn(session_key, speaker, text, lane=lane)
            except Exception:
                pass  # the transcript must never break the call

    def _finish(self, session_key, state, outs, pre_logged=()):
        skip = {id(out) for out in pre_logged}
        for out in outs:
            if out.kind == "say" and id(out) not in skip:
                self._log_turn(session_key, "switchboard", out.text, lane=out.lane)
        return outs

    # -- entry points ------------------------------------------------------

    def handle(self, session, text, client_id=None, spoken=False):
        """Handle one utterance; return what to say/show/do.

        The same ``client_id`` never makes a second task, even after a
        restart: a page sends a message again when it saw no answer.
        ``spoken`` words become a task only when they name an AI: an open
        microphone also hears what is not meant for the last one.
        """
        with self._lock:
            session_key, state = self._session(session)
            text = "" if text is None else str(text)
            # Send anything whose delay has expired before routing, so
            # "no" at/after 2s cancels sent work through its lane and
            # "no" inside 2s still finds the dispatch pending.
            self._flush_due()
            # A lane that has not answered within ASK_TIMEOUT is
            # skipped here, so a hung lane never delays the others.
            outs = self._check_asks(session_key)
            ready = state.response_outs
            state.response_outs = []
            outs.extend(self._drain_outbox(session_key))
            outs.extend(ready)
            self._log_turn(session_key, "user", text)
            self._client_id, self._spoken = client_id, bool(spoken)
            try:
                outs.extend(self._route(session_key, state, text))
            finally:
                self._client_id, self._spoken = None, False
            return self._finish(session_key, state, outs, pre_logged=ready)

    def tick(self, session=None):
        """Send due dispatches; return spoken failures etc. waiting.

        With no session, returns waiting output for every session;
        the gateway can call this on a timer when its clock has no
        scheduler of its own.
        """
        with self._lock:
            self._flush_due()
            if session is None:
                outs = self._check_asks(None)
                drained = [out for _key, out in self._outbox]
                self._outbox.clear()
                outs.extend(drained)
                for state in self._sessions.values():
                    outs.extend(state.response_outs)
                    state.response_outs = []
                return outs
            session_key = str(session)
            self._announce_recovered(session_key)
            outs = self._check_asks(session_key)
            outs.extend(self._drain_outbox(session_key))
            state = self._sessions.get(session_key)
            if state is not None:
                outs.extend(state.response_outs)
                state.response_outs = []
            try:
                outs.extend(self._news())
            except Exception:
                pass  # still stored; the outs above must not be lost
            return outs

    # -- news the watcher stored (SB-18) -----------------------------------

    def _pending_events(self, lane_ids=None):
        pending = getattr(self.ledger, "pending_events", None)
        return [e for e in (pending() if callable(pending) else [])
                if not lane_ids or e["lane"] in lane_ids]

    def _event_line(self, event):
        name = _spoken_name(event["lane"], self.lanes.get(event["lane"]))
        words = " ".join(speakable(event["summary"]))
        return f"{name}, task {event['task_id']}, {event['task_title']}: {words}"

    def _news(self):
        """A question or failure is spoken now; a finished task is only
        shown, and stays unspoken until "status" reads it. The gateway
        marks ``event_id`` spoken once sent: if the page has gone, the
        event is still there for "status"."""
        outs = []
        for event in self._pending_events():
            if event["id"] in self._told_news:
                continue
            if (event["kind"] == "cancelled"
                    and event["task_id"] in self._self_cancelled):
                self._told_news.add(event["id"])  # Brian did it; no echo
                continue
            if event["kind"] in ("question", "failure", "cancelled"):
                outs.append(Out("say", self._event_line(event),
                                lane=event["lane"],
                                data={"task_id": event["task_id"],
                                      "event_id": event["id"]}))
            elif event["kind"] == "completion":
                outs.append(Out("show", self._event_line(event),
                                lane=event["lane"]))
            else:
                continue
            self._told_news.add(event["id"])
        return outs

    def settle(self, session=None, timeout=None):
        """Wait for running live answers to finish (tests, clean shutdown).

        Joins the background stream threads; each has logged its turn
        and queued what was heard by the time its join returns. A
        ``timeout`` bounds the wait; threads are daemons either way.
        """
        with self._lock:
            if session is None:
                threads = [t for group in self._threads.values() for t in group]
            else:
                threads = list(self._threads.get(str(session), []))
        for thread in threads:
            thread.join(timeout)

    def _drain_outbox(self, session_key):
        outs = [out for key, out in self._outbox if key == session_key]
        self._outbox = [(k, o) for k, o in self._outbox if k != session_key]
        return outs

    # -- routing -----------------------------------------------------------

    def _route(self, session_key, state, text):
        words = _normalise(text)
        # In a live talk with nothing waiting to be sent, "no" is an answer.
        if words in _NO_WORDS and (
                state.connected is None or self._pending_batch(state)):
            return self._no(state)
        if words in _YES_WORDS and self._pending_batch(state):
            waiting = self._pending_batch(state)
            for task_id in waiting:  # asked again, so answer again
                self._pending[task_id].told = False
            sent = [self._send(task_id) for task_id in waiting]
            return [out for out in sent if out is not None] or [
                self._say(state, "Sent.")]
        decision = self._approval_phrase(
            words, state.connected or state.focus)
        if decision is not None:
            return decision(state)
        costs = self._cost_question(state, words)
        if costs is not None:
            return costs
        if not words:
            return [self._say(state, "I didn't catch that. Who is it for?")]

        route = parse(text, focus=None if self._spoken else state.focus,
                      connected=state.connected)
        kind = route.kind
        # A message offered for a lane that answers later: the next
        # ordinary utterance is the message and becomes an async task.
        # Control phrases still work and leave the offer standing.
        if (state.message_for is not None
                and state.message_for_until is not None
                and self._now() >= state.message_for_until):
            self._clear_message(state)  # the offer has lapsed
        if (state.message_for is not None and state.connected is None
                and kind == "hold"):
            lane_id = state.message_for
            self._clear_message(state)
            return self._dispatch(session_key, state, (lane_id,),
                                  route.text or text)
        if kind == "dispatch":
            self._clear_message(state)
            return self._dispatch(session_key, state, route.lanes, route.text)
        if kind == "hold":
            return self._hold(session_key, state, route.text or text)
        if kind == "status":
            return self._status(state, route.lanes)
        if kind == "catch_up":
            return self._catch_up(state)
        if kind == "cancel":
            return self._cancel(state, route)
        if kind == "forget":
            return [self._forget(state, route.ref)]
        if kind == "stop":
            # Stop speaking only: work, pending dispatches and the
            # unspoken report all survive. A running live answer is
            # interrupted and marked cut off in the ledger.
            self._cut_active(state)
            return [Out("state", "stop", data={"action": "stop"})]
        if kind == "next":
            return self._next(state)
        if kind == "repeat":
            return self._repeat(state)
        if kind == "switchboard":
            leaving = self._disconnect(state)
            state.focus = None
            state.held = ""
            self._clear_message(state)
            outs = []
            if leaving is not None:
                outs.append(self._say(state, f"Leaving {leaving}."))
            outs.append(self._say(state, "Switchboard. Who would you like?"))
            outs.append(Out("state", "switchboard", data={"focus": None}))
            return outs
        if kind == "hang_up":
            self._disconnect(state)
            state.focus = None
            state.held = ""
            self._clear_message(state)
            state.report = []
            state.report_index = 0
            for ask in list(self._asks.values()):
                if ask.session == session_key:
                    self._skip_ask(state, ask)  # stops the lane, says nothing
            return [self._say(state, "Goodbye."),
                    Out("state", "hang_up", data={"call": "idle"})]
        if kind == "approval":
            # Show the card only. Voice executes and approves nothing.
            return self._show_approval(state, route.ref)
        if kind == "connect":
            return self._connect(state, route)
        if kind == "talk":
            return self._talk_route(session_key, state, route)
        if kind == "ask_all":
            return self._ask_all(session_key, state, route.text)
        return [self._say(state, "That is not available yet.")]

    # -- cost and use (SB-23) ------------------------------------------------

    _COST_QUESTION = re.compile(
        r"(?:what did|how much did) (.+) (?:do|cost|spend) this week")

    def _cost_question(self, state, words):
        """"What did Paul do this week": read from the ledger, or None."""
        match = self._COST_QUESTION.fullmatch(words)
        lane_id = self._bare_lane(match.group(1)) if match else None
        if lane_id is None:
            return None
        from .costs import report
        name = _spoken_name(lane_id, self.lanes.get(lane_id))
        return [self._say(state, sentence)
                for sentence in report(self.ledger, lane_id, name=name)["sentences"]]

    # -- approvals (SB-20): voice decides nothing except reject/hold ----

    _APPROVAL_LIST = re.compile(
        r"(?:(?:list|show)(?: me)? )?(?:the |my )?approvals")
    # "approve N" is the router's card-showing phrase and is never
    # intercepted here; "accept N" is an explicit accept attempt.
    _APPROVAL_DECISION = re.compile(
        r"(reject|refuse|decline|deny|hold|defer|accept) "
        r"(?:approval |card )?#?(?!task )(.+)")
    _APPROVAL_YES = ("accept", "approved", "yes", "do it", "send it")

    def _approval_phrase(self, words, addressed=None):
        """Voice decisions on approval cards, or None to keep routing.

        Only with an approvals store wired in. Voice may reject or
        hold (recorded with the voice device); every accept attempt is
        refused here, because only a tap on the card may accept. A bare
        "yes" said while an AI is addressed is for that AI.
        """
        if self.approvals is None:
            return None
        refused = ("Only a tap on the card can accept."
                   " I have not approved anything.")
        if self._APPROVAL_LIST.fullmatch(words):
            return self._list_approvals
        match = self._APPROVAL_DECISION.fullmatch(words)
        if match is not None:
            # The router reads the number, spoken or in digits.
            route = parse("approve " + match.group(2))
            if route.kind != "approval":
                return None
            if match.group(1) == "accept":
                return lambda state: [self._say(state, refused)]
            decision = ("hold" if match.group(1) in ("hold", "defer")
                        else "reject")
            return lambda state: self._voice_decision(
                state, route.ref, decision)
        if (words in self._APPROVAL_YES and addressed is None
                and self.approvals.pending()):
            return lambda state: [self._say(state, refused)]
        return None

    def _list_approvals(self, state):
        rows = self.approvals.pending()
        if not rows:
            return [self._say(state, "No approvals are waiting.")]
        outs = []
        for row in rows:
            outs.extend(self._show_approval(state, row["id"]))
        return outs

    def _voice_decision(self, state, ref, decision):
        row, reason = getattr(self.approvals, decision)(ref)
        if row is None:
            return [self._say(state, reason)]
        return [self._say(
            state, f"{decision.capitalize()}ed approval {ref}."
            if decision == "reject" else f"Holding approval {ref}.",
            data={"approval": ref, "state": row["state"]})]

    def _show_approval(self, state, ref):
        """Show one card, or say what is known when there is none."""
        row = None
        if self.approvals is not None:
            try:
                row = self.approvals.get(ref)
            except Exception:
                row = None
        if row is None:
            return [
                self._say(state, f"Approval {ref} needs a tap on its "
                                 "card. I have not approved anything."),
                Out("card", f"Approval {ref}",
                    data={"approval": ref}),
            ]
        data = {"approval": ref, "action": row["action"],
                "target": row["target"], "digest": row["digest"],
                "state": row["state"], "expires": row["expires"]}
        text = (f"Approval {ref}: {row['action']} — {row['target']}"
                f" ({row['state']}). A tap opens the page; the"
                " switchboard executes nothing.")
        return [self._say(state, text),
                # The card itself says what a tap would accept.
                Out("card", f"Approval {ref}: {row['action']} — {row['target']}",
                    data=data)]

    def _hold(self, session_key, state, text):
        lane_id = self._bare_lane(text)
        if lane_id is not None:
            name = _spoken_name(lane_id, self.lanes.get(lane_id))
            if state.held:
                held, state.held = state.held, ""
                return self._dispatch(session_key, state, (lane_id,), held)
            state.focus = lane_id
            if self._spoken:
                self._offer_message(state, lane_id)  # next words, briefly
            return [self._say(state, f"What would you like {name} to do?",
                              lane=lane_id)]
        state.held = text.strip()
        return [self._say(state, "Who is that for?"),
                Out("show", state.held, data={"held": state.held})]

    @staticmethod
    def _bare_lane(text):
        """A bare answer to "who is that for?": "Claude", "for Paul"."""
        words = _normalise(text)
        for prefix in ("give it to ", "send it to ", "that's for ",
                       "thats for ", "it's for ", "its for ", "for ", "to "):
            if words.startswith(prefix):
                words = words[len(prefix):]
                break
        names = {**{lane: lane for lane in LANES}, **ALIASES}
        return names.get(words)

    # -- live conversation (SB-15) -------------------------------------------

    def _connect(self, state, route):
        lane_id = route.lanes[0] if route.lanes else None
        lane = self.lanes.get(lane_id) if lane_id is not None else None
        name = _spoken_name(lane_id, lane) if lane_id is not None else "That lane"
        if lane is None:
            return [self._say(state, f"{name} is not available.", lane=lane_id)]
        if not getattr(lane, "live", False):
            # No live conversation possible: say it answers later and
            # offer to leave a message (the next utterance is it).
            self._disconnect(state)
            self._offer_message(state, lane_id)
            return [self._say(
                state,
                f"{name} isn't live right now and answers later. "
                "Want to leave a message?",
                lane=lane_id,
                data={"lane": lane_id, "message_for": lane_id})]
        if state.connected == lane_id:
            return [self._say(state, f"{name} is already on the line.",
                              lane=lane_id)]
        self._cut_active(state)
        state.connected = lane_id
        self._clear_message(state)
        state.focus = None
        return [self._say(state, f"{name} is on the line.", lane=lane_id),
                Out("state", "listening", data={"connected": lane_id})]

    def _disconnect(self, state):
        """End the live conversation; return the spoken name, if any."""
        if state.connected is None:
            return None
        name = _spoken_name(state.connected, self.lanes.get(state.connected))
        state.connected = None
        self._cut_active(state)
        return name

    def _cut_active(self, state):
        """Interrupt a running answer; its ledger turn is marked cut off."""
        active = state.active
        if active is None:
            return False
        state.active = None
        active.cut = True
        self._interrupt_lane(active.lane_id, active.token)
        return True

    def _talk_route(self, session_key, state, route):
        lane_id = route.lanes[0] if route.lanes else state.connected
        name = _spoken_name(lane_id, self.lanes.get(lane_id))
        if state.connected is None or lane_id != state.connected:
            return [self._say(state, f"I'm not talking to {name} right now.",
                              lane=lane_id)]
        target = self._give_target(route.text)
        if target is not None:
            return self._give_that(session_key, state, target)
        return self._talk(session_key, state, route.text)

    @staticmethod
    def _give_target(text):
        """"give/hand/send/pass that to <lane>" -> lane id, else None."""
        words = _normalise(text)
        match = re.match(r"^(?:give|hand|send|pass) that(?: over)? to (.+)$",
                         words)
        if match is None:
            return None
        names = {**{lane: lane for lane in LANES}, **ALIASES}
        return names.get(match.group(1).strip())

    def _give_that(self, session_key, state, target):
        answer = state.last_answer
        name = _spoken_name(target, self.lanes.get(target))
        if not answer:
            return [self._say(state, "There is no answer to give yet.",
                              lane=target)]
        if target == state.connected:
            return [self._say(state, f"{name} is already on the line.",
                              lane=target)]
        readback = " ".join(speakable(answer)).rstrip(".") or answer
        from_name = _spoken_name(state.connected, self.lanes.get(state.connected))
        outs = [self._say(
            state, f"Right, from {from_name}: {readback}. "
                   f"I'll give that to {name}.",
            lane=state.connected)]
        # The task goes through the usual dispatch: 2 seconds to say
        # "no" before the lane ever sees it.
        outs.extend(self._dispatch(session_key, state, (target,), answer))
        return outs

    def _talk(self, session_key, state, text):
        lane_id = state.connected
        lane = self.lanes.get(lane_id)
        name = _spoken_name(lane_id, lane)
        if lane is None or not getattr(lane, "live", False):
            return [self._say(state, f"{name} cannot talk right now.",
                              lane=lane_id)]
        # Barge-in: a new question cuts off whatever was streaming.
        self._cut_active(state)
        token = session_key  # the lane keeps history per session token
        active = _Active(lane_id=lane_id, name=name, token=token)
        previous = state.previous.get(lane_id)
        state.previous[lane_id] = active
        state.active = active
        worker = threading.Thread(target=self._stream,
                                  args=(session_key, state, active, lane,
                                        text, previous),
                                  daemon=True)
        active.thread = worker
        self._threads.setdefault(session_key, []).append(worker)
        worker.start()
        return [Out("state", "thinking", data={"lane": lane_id})]

    def _end_previous(self, previous):
        """Wait for this lane's answer before this one, which was already cut.

        One answer at a time per lane and session, so the lane's token always
        means the running one. The interrupt is repeated because a cut
        can land before the lane has started listening for it.
        """
        lane = self.lanes.get(previous.lane_id)
        previous.thread.join(0.05)
        while previous.thread.is_alive():
            if previous.cut:
                lane.interrupt(previous.token)
            previous.thread.join(0.05)

    def _stream(self, session_key, state, active, lane, text, previous):
        """Ask and consume one live answer in the background; pieces are data.

        ``converse`` may wait for the model, so it runs here and never
        under the lock: "stop" must get through while the model thinks.
        """
        error = None
        stream = ()
        try:
            if previous is not None:
                self._end_previous(previous)
            if not active.cut:
                stream = lane.converse(active.token, text)
                if active.cut:  # the cut may have come too early to be seen
                    lane.interrupt(active.token)
            for piece in stream:
                with self._lock:
                    # A piece the lane already produced is heard, even
                    # if the cut landed just before it arrived.
                    active.pieces.append(piece)
                    if active.cut:
                        break
        except Exception as exc:
            error = exc
        finally:
            try:
                stream.close()
            except Exception:
                pass
            with self._lock:
                threads = self._threads.get(session_key)
                if threads is not None and active.thread in threads:
                    threads.remove(active.thread)
                self._finalize_talk(session_key, state, active, error)

    def _finalize_talk(self, session_key, state, active, error):
        """End one live answer: log the turn, queue what was heard.

        An interrupted or failed answer is marked "[cut off]" on its
        ledger turns row (the mark is on the turn; live answers have
        no task id, so no events row is used). The words that were
        heard are still spoken, through ``speakable``.
        """
        if state.active is active:
            state.active = None
        text = "".join(active.pieces)
        cut = active.cut or error is not None
        if text:
            stored = text if not cut else text.rstrip() + " [cut off]"
            self._log_turn(session_key, active.lane_id, stored,
                           lane=active.lane_id)
            state.last_answer = text
        elif active.cut:
            # Interrupted before anything was heard: still marked.
            self._log_turn(session_key, active.lane_id, "[cut off]",
                           lane=active.lane_id)
        outs = []
        if text:
            # "cut": show these words, but do not read them out in a call.
            outs = [Out("say", sentence, lane=active.lane_id,
                        data={"cut": True} if active.cut else None)
                    for sentence in speakable(text)]
        elif error is not None and not active.cut:
            if str(error).strip() == BUSY_MESSAGE:
                outs = [Out("say", BUSY_MESSAGE, lane=active.lane_id)]
            else:
                outs = [Out("say", f"{active.name} could not answer.",
                            lane=active.lane_id)]
        state.response_outs.extend(outs)

    # -- ask everyone (SB-19) -------------------------------------------------

    def _ask_all(self, session_key, state, text):
        """Put one question to every enabled live lane, each separately.

        Every lane gets its own token ``(session, lane)``, so no lane
        sees another's answer and sessions never share history. The
        header is spoken at once; each finished answer becomes a report
        line read one at a time with ``next`` / ``repeat``.
        """
        text = (text or "").strip()
        if not text:
            return [self._say(state, "What should I ask?")]
        asked, left_out = [], []
        for lane_id, lane in self.lanes.items():
            if not getattr(lane, "live", False):
                continue  # only live lanes hold a spoken conversation
            if getattr(lane, "private_ok", False):
                asked.append((lane_id, lane))
            else:
                left_out.append(lane_id)
        outs = []
        report = None
        if asked:
            names = [_spoken_name(lane_id, lane) for lane_id, lane in asked]
            header = f"Asking {_join_names(names)}."
            report = [header]
            state.report = report
            state.report_index = 0
            state.report_events = {}
            state.report_prs = {}
            outs.append(self._say(state, header))
        for lane_id in left_out:
            name = _spoken_name(lane_id, self.lanes.get(lane_id))
            outs.append(self._say(
                state,
                f"{name} doesn't take private questions, "
                "so I left it out.",
                lane=lane_id))
        if not asked:
            outs.append(self._say(state, "There is nobody to ask."))
            return outs
        for lane_id, lane in asked:
            ask = _Ask(session=session_key, lane_id=lane_id,
                       name=_spoken_name(lane_id, lane), question=text,
                       token=(session_key, lane_id), report=report,
                       deadline=self._now() + ASK_TIMEOUT)
            self._asks[ask.key] = ask
            ask.timer = self._schedule(
                ASK_TIMEOUT,
                lambda key=ask.key: self._ask_timer_fired(key))
            worker = threading.Thread(target=self._ask_stream,
                                      args=(ask, lane), daemon=True)
            ask.thread = worker
            self._threads.setdefault(session_key, []).append(worker)
            worker.start()
        return outs

    def _ask_stream(self, ask, lane):
        """Consume one lane's answer in the background; pieces are data.

        ``converse`` may wait for the model, so it runs here and never
        under the lock: a hung lane holds only its own thread.
        """
        error = None
        stream = ()
        try:
            stream = lane.converse(ask.token, ask.question)
            for piece in stream:
                with self._lock:
                    if ask.skipped:
                        break
                    ask.pieces.append(piece)
        except Exception as exc:
            error = exc
        finally:
            try:
                stream.close()
            except Exception:
                pass
            with self._lock:
                threads = self._threads.get(ask.session)
                if threads is not None and ask.thread in threads:
                    threads.remove(ask.thread)
                self._finalize_ask(ask, error)

    def _finalize_ask(self, ask, error):
        """End one asked answer: store it under its own lane, add a line.

        A skipped lane stores nothing: its skip line is already in the
        report. The answer is stored as its own turns row with
        ``speaker=lane_id, lane=lane_id`` (the convention SB-15 pins).
        """
        ask.done = True
        if ask.timer is not None and hasattr(ask.timer, "cancel"):
            try:
                ask.timer.cancel()
            except Exception:
                pass
        self._asks.pop(ask.key, None)
        if ask.skipped:
            return
        text = "".join(ask.pieces)
        if text:
            self._log_turn(ask.session, ask.lane_id, text,
                           lane=ask.lane_id)
        _key, state = self._session(ask.session)
        if state.report is not ask.report:
            return  # the report moved on (status, hang up): no line
        if text:
            clean = " ".join(speakable(text))
            line = (f"{ask.name} said: {clean}" if clean
                    else f"{ask.name} said nothing.")
        elif error is not None:
            line = f"{ask.name} could not answer."
        else:
            return  # nothing heard, no error, not skipped: no line
        state.report.append(line)

    def _check_asks(self, session_key=None):
        """Skip lanes whose answer has not arrived within ASK_TIMEOUT.

        Driven by ``handle`` / ``tick`` (and by the clock's scheduler
        when it has one), mirroring the due-dispatch machinery, so a
        hung lane is interrupted and the skip is said without waiting
        on the lane.
        """
        outs = []
        now = self._now()
        for ask in list(self._asks.values()):
            if session_key is not None and ask.session != session_key:
                continue
            if ask.skipped or ask.done or now < ask.deadline:
                continue
            _key, state = self._session(ask.session)
            out = self._skip_ask(state, ask)
            if out is not None:
                outs.append(out)
        return outs

    def _ask_timer_fired(self, key):
        with self._lock:
            ask = self._asks.get(key)
            if (ask is not None and not ask.skipped and not ask.done
                    and self._now() >= ask.deadline):
                _key, state = self._session(ask.session)
                out = self._skip_ask(state, ask)
                if out is not None:
                    self._outbox.append((ask.session, out))

    def _skip_ask(self, state, ask):
        """One slow lane: interrupt it, say so, mark the report line."""
        ask.skipped = True
        self._interrupt_lane(ask.lane_id, ask.token)
        if state.report is not ask.report:
            return None  # hung up, or another report: no longer wanted
        line = f"{ask.name} took too long; I skipped it."
        state.report.append(line)
        return self._say(state, line, lane=ask.lane_id)

    # -- dispatch ------------------------------------------------------------

    def _dispatch(self, session_key, state, lane_ids, text):
        text = (text or "").strip()
        if not text:
            return [self._say(state, "What should they do?")]
        state.held = ""
        outs, batch = [], []
        for lane_id in lane_ids:
            lane = self.lanes.get(lane_id)
            name = _spoken_name(lane_id, lane)
            if lane is None:
                outs.append(self._say(
                    state, f"{name} is not available yet.", lane=lane_id))
                continue
            title = _title(text)
            # A fresh row and a fresh dict per lane: two lanes get two
            # tasks that share no mutable text or state.
            key = (f"sb-{uuid.uuid4().hex}" if self._client_id is None
                   else f"sb-{self._client_id}-{lane_id}")
            try:
                known = {t["id"] for t in self.ledger.open_tasks(lane=lane_id)}
                task = dict(self.ledger.create_task(
                    key, lane_id, title, prompt=str(text)))
            except Exception:
                # Said per lane: the others may well have been sent.
                outs.append(self._say(
                    state, f"I could not save that for {name}, so {name} "
                           "was not sent anything.", lane=lane_id))
                continue
            if task["state"] != "queued" or task["id"] in known:
                outs.append(self._say(
                    state, f"That was already {name}, task {task['id']}. It is "
                           f"{task['state'].replace('_', ' ')}.",
                    lane=lane_id, data={"task_id": task["id"]}))
                continue
            batch.append(task["id"])
            state.task_ids.append(task["id"])
            self._wait_to_send(session_key, task)
            suffix = "" if getattr(lane, "live", False) else ", async"
            outs.append(self._say(
                state, f"{name}, task {task['id']}, {title}{suffix}",
                lane=lane_id,
                data={"task_id": task["id"], "lane": lane_id, "title": title}))
        if batch:
            state.last_batch = batch
            state.focus = lane_ids[0] if len(lane_ids) == 1 and batch else None
        return outs

    def _wait_to_send(self, session_key, task, delay=None):
        """Send ``task`` after the delay in which "no" can stop it."""
        delay = self.dispatch_delay if delay is None else delay
        pending = _Pending(task=task, lane_id=task["lane"],
                           session=session_key, send_at=self._now() + delay)
        self._pending[task["id"]] = pending
        pending.timer = self._schedule(
            delay, lambda tid=task["id"]: self._timer_fired(tid))

    def recover(self, session):
        """Pick up confirmed tasks that a restart cut off; see the top."""
        with self._lock:
            session_key, state = self._session(session)
            waiting = self._recovered.setdefault(session_key, [])
            for task in self.ledger.open_tasks():
                task_id = task["id"]
                if (task["external_id"] or task_id in self._pending
                        or task_id in self._sending or task_id in waiting):
                    continue
                name = _spoken_name(task["lane"], self.lanes.get(task["lane"]))
                if task["state"] == "queued":
                    waiting.append(task_id)
                elif task["state"] == "running":
                    self._set_state(task_id, "unknown")
                    self._outbox.append((session_key, self._say(
                        state, f"{name}, task {task_id}, {task['title']}, was "
                               "being sent when I restarted. I can't tell "
                               "whether it arrived.",
                        lane=task["lane"], data={"task_id": task_id})))

    def _announce_recovered(self, session_key):
        """Somebody is listening: say what was not sent, then send it."""
        batch = []
        for task_id in self._recovered.pop(session_key, ()):
            task = self.ledger.get_task(task_id)
            if task is None or task["state"] != "queued":
                continue  # cancelled meanwhile
            _key, state = self._session(session_key)
            name = _spoken_name(task["lane"], self.lanes.get(task["lane"]))
            self._wait_to_send(session_key, task, RECOVERED_DELAY)
            batch.append(task_id)
            state.last_batch = batch
            self._outbox.append((session_key, self._say(
                state, f"{name}, task {task_id}, {task['title']}, had not been "
                       "sent when I restarted. I'll send it now unless you "
                       "say no.",
                lane=task["lane"], data={"task_id": task_id})))

    def _pending_batch(self, state):
        return [tid for tid in state.last_batch if tid in self._pending]

    def _timer_fired(self, task_id):
        with self._lock:
            pending = self._pending.get(task_id)
            if pending is not None and self._now() >= pending.send_at:
                out = self._send(task_id)
                if out is not None:
                    self._outbox.append((pending.session, out))

    def _flush_due(self):
        now = self._now()
        for task_id, (pending, since) in self._sending.items():
            if now - since >= SEND_LIMIT and task_id not in self._said_slow:
                self._said_slow.add(task_id)
                name = _spoken_name(pending.lane_id,
                                    self.lanes.get(pending.lane_id))
                _key, state = self._session(pending.session)
                self._outbox.append((pending.session, self._say(
                    state, f"{name} has still not taken task {task_id}. "
                           "I can't tell whether it will arrive.",
                    lane=pending.lane_id, data={"task_id": task_id})))
        for task_id in [tid for tid, p in self._pending.items()
                        if now >= p.send_at]:
            pending = self._pending.get(task_id)
            if pending is None:
                continue
            out = self._send(task_id)
            if out is not None:
                self._outbox.append((pending.session, out))

    def _send(self, task_id):
        """Hand one pending task to its lane. Returns a spoken failure
        Out, or None on success (the confirmation was already spoken)."""
        pending = self._pending.pop(task_id, None)
        if pending is None:
            return None
        if pending.timer is not None and hasattr(pending.timer, "cancel"):
            try:
                pending.timer.cancel()
            except Exception:
                pass
        lane = self.lanes.get(pending.lane_id)
        task = dict(pending.task)  # the lane may mutate what it is given
        # Written first: after a crash in the middle of handing over,
        # "running" without an external id means it may have arrived.
        if self._set_state(task_id, "running") is None:
            name = _spoken_name(pending.lane_id, lane)
            _key, state = self._session(pending.session)
            self._wait_to_send(pending.session, pending.task, RECOVERED_DELAY)
            self._pending[task_id].told = True
            if pending.told:
                return None
            return self._say(
                state, f"I could not save task {task_id}, so {name} does not "
                       "have it yet. I will keep trying.",
                lane=pending.lane_id, data={"task_id": task_id})
        self._sending[task_id] = (pending, self._now())
        external_id = error = None
        try:
            if lane is None:
                raise RuntimeError("lane is not available")
            external_id = self._ask_lane(
                pending.lane_id, lambda: lane.dispatch(task),
                late=lambda value, late_error: self._sent_late(
                    pending, value, late_error))
        except _LaneSlow:
            return None  # still going; _sent_late records how it ends
        except Exception as exc:
            error = exc
        return self._sent(pending, external_id, error)

    def _sent_late(self, pending, external_id, error):
        """A slow dispatch has ended. If the task was cancelled while it
        ran, the lane is told so now that there is an id to name."""
        task_id = pending.task["id"]
        wanted = task_id in self._cancel_late
        out = self._sent(pending, external_id, error)
        if wanted and error is None:
            _key, state = self._session(pending.session)
            out = self._cancel_task(state, task_id)
        if out is not None:
            self._outbox.append((pending.session, out))

    def _sent(self, pending, external_id, error):
        """Record how a dispatch ended; a failure is an Out to speak."""
        task_id = pending.task["id"]
        self._sending.pop(task_id, None)
        self._said_slow.discard(task_id)
        self._cancel_late.discard(task_id)
        if error is not None:
            name = _spoken_name(pending.lane_id,
                                self.lanes.get(pending.lane_id))
            # A lane that raises is a spoken failure, not a crash; the
            # exception text itself is never spoken or stored raw.
            self._set_state(task_id, "failed")
            failed = self._add_event(task_id, "failure",
                                     f"{name} could not take task {task_id}")
            if failed is not None and hasattr(self.ledger, "mark_spoken"):
                self.ledger.mark_spoken(failed["id"])  # said just below
            _key, state = self._session(pending.session)
            return self._say(
                state, f"{name} could not take task {task_id}. It has failed.",
                lane=pending.lane_id, data={"task_id": task_id})
        self._set_state(task_id, "running", external_id=str(external_id))
        return None

    def _set_state(self, task_id, state, external_id=None):
        try:
            if external_id is None:
                return self.ledger.set_state(task_id, state)
            return self.ledger.set_state(task_id, state, external_id=external_id)
        except Exception:
            return None

    def _add_event(self, task_id, kind, summary, link=None, key=None):
        extra = {} if key is None else {"key": key}  # shared with the watcher
        try:
            return self.ledger.add_event(task_id, kind, summary, link=link,
                                         **extra)
        except Exception:
            return None

    # -- cancel / no ---------------------------------------------------------

    def _no(self, state):
        pending = self._pending_batch(state)
        if not pending:
            return [self._say(state, "Okay. Nothing was cancelled.")]
        outs = [self._cancel_task(state, tid) for tid in pending]
        return [out for out in outs if out is not None]

    def _cancel(self, state, route):
        if route.ref is not None:
            task = self.ledger.get_task(route.ref)
            if task is not None and route.lanes and task["lane"] not in route.lanes:
                theirs, named = (
                    _spoken_name(lane, self.lanes.get(lane))
                    for lane in (task["lane"], route.lanes[0]))
                return [self._say(
                    state, f"Task {route.ref} is for {theirs}, not {named}. "
                           "Nothing was cancelled.")]
            return [self._cancel_task(state, route.ref)]
        if route.lanes:
            outs = []
            for lane_id in route.lanes:
                task_ids = [t["id"] for t in self.ledger.open_tasks(lane=lane_id)]
                if not task_ids:
                    name = _spoken_name(lane_id, self.lanes.get(lane_id))
                    outs.append(self._say(
                        state, f"{name} has no open work to cancel.",
                        lane=lane_id))
                outs.extend(self._cancel_task(state, tid) for tid in task_ids)
            return outs
        # "cancel that": the pending batch first, then the last batch
        # sent, then this session's most recent open task.
        candidates = self._pending_batch(state) or [
            tid for tid in state.last_batch
            if (task := self.ledger.get_task(tid)) is not None
            and task["state"] not in _TERMINAL]
        if not candidates:
            open_ids = {t["id"] for t in self.ledger.open_tasks()}
            candidates = [tid for tid in reversed(state.task_ids)
                          if tid in open_ids][:1]
        if not candidates:
            return [self._say(state, "There is nothing to cancel.")]
        return [self._cancel_task(state, tid) for tid in candidates]

    def _forget(self, state, task_id):
        """Close a task nobody can confirm. It stops nothing at the lane."""
        task = self.ledger.get_task(task_id)
        if task is None:
            return self._say(state, f"There is no task {task_id}.")
        name = _spoken_name(task["lane"], self.lanes.get(task["lane"]))
        data = {"task_id": task_id}
        if task["state"] != "unknown":
            return self._say(
                state, f"{name}, task {task_id} is {task['state']}. I only "
                       "forget a task whose state is unknown.",
                lane=task["lane"], data=data)
        if self._set_state(task_id, "cancelled") is None:
            return self._say(state, f"I could not save that for task {task_id}.",
                             lane=task["lane"], data=data)
        return self._say(
            state, f"I have stopped tracking {name}, task {task_id}. If it "
                   "arrived, the work may still go on.",
            lane=task["lane"], data=data)

    def _cancel_task(self, state, task_id):
        task = self.ledger.get_task(task_id)
        if task is None:
            return self._say(state, f"There is no task {task_id}.")
        lane_id = task["lane"]
        name = _spoken_name(lane_id, self.lanes.get(lane_id))
        if task["state"] in _TERMINAL:
            if task["state"] == "cancelled":
                self._self_cancelled.add(task_id)  # just told; no echo
            return self._say(
                state, f"{name}, task {task_id} is already {task['state']}.",
                lane=lane_id, data={"task_id": task_id})
        pending = self._pending.pop(task_id, None)
        if pending is not None:
            if pending.timer is not None and hasattr(pending.timer, "cancel"):
                try:
                    pending.timer.cancel()
                except Exception:
                    pass
            return self._cancelled(state, name, task)
        if task_id in self._sending:
            self._cancel_late.add(task_id)
            return self._say(
                state, f"{name}, task {task_id} is still being sent. "
                       "I'll cancel it when it arrives.",
                lane=lane_id, data={"task_id": task_id})
        lane = self.lanes.get(lane_id)
        if lane is None and task.get("external_id") or (
                not task.get("external_id")
                and task["state"] in ("running", "unknown")):
            # It may be there, and there is nobody or nothing to ask by.
            self._set_state(task_id, "unknown")
            return self._say(
                state, f"I can't cancel {name}, task {task_id} from here: it "
                       "may have arrived. Please check there, then say "
                       f"forget task {task_id}.",
                lane=lane_id, data={"task_id": task_id})
        if lane is not None and task.get("external_id"):
            try:
                cancelled = self._ask_lane(
                    lane_id, lambda: lane.cancel(task["external_id"]))
            except Exception:
                cancelled = False
                self._set_state(task_id, "unknown")
                return self._say(
                    state, f"I could not cancel {name}, task {task_id}. "
                           "Its state is unknown.",
                    lane=lane_id, data={"task_id": task_id})
            if not cancelled:
                return self._say(
                    state, f"{name} would not cancel task {task_id}. "
                           "Ask for status to check it.",
                    lane=lane_id, data={"task_id": task_id})
        return self._cancelled(state, name, task)

    def _cancelled(self, state, name, task):
        """Record a cancel, and say so if it could not be recorded."""
        task_id = task["id"]
        self._self_cancelled.add(task_id)
        text = f"Cancelled {name}, task {task_id}."
        if self._set_state(task_id, "cancelled") is None:
            text = (f"I stopped {name}, task {task_id}, but could not save "
                    "that. After a restart I may offer it again.")
        return self._say(state, text, lane=task["lane"],
                         data={"task_id": task_id})

    # -- status and the report ------------------------------------------------

    def _status(self, state, lane_ids):
        # Read before anything else: what the watcher stores while the
        # lanes are polled below stays unspoken, and is announced after.
        stored = self._pending_events(lane_ids)
        if lane_ids:
            tasks = [task for lane_id in lane_ids
                     for task in self.ledger.open_tasks(lane=lane_id)]
        else:
            tasks = self.ledger.open_tasks()
        lines, spoken_event_ids = [], []
        for task in tasks:  # poll first, answer after
            lines.append(self._poll_task(task, spoken_event_ids))
        # What the watcher stored since the last status, including
        # tasks that have finished and so are no longer open.
        finished, open_ids = {}, {task["id"] for task in tasks}
        for event in stored:
            spoken_event_ids.append(event["id"])
            if event["task_id"] not in open_ids:
                finished[event["task_id"]] = self._event_line(event)
        lines.extend(finished.values())
        summary = self.ledger.summary(list(lane_ids) if lane_ids else None)
        header = self._status_header(summary, lane_ids)
        state.report = [header] + lines
        state.report_index = 0
        state.report_events = {}
        state.report_prs = {}
        if spoken_event_ids and hasattr(self.ledger, "mark_spoken"):
            try:
                self.ledger.mark_spoken(spoken_event_ids)
            except Exception:
                pass
        return [self._say(state, header,
                          data={"summary": summary,
                                "task_ids": [t["id"] for t in tasks]}),
                Out("show", "\n".join(state.report),
                    data={"summary": summary})]

    def _status_header(self, summary, lane_ids):
        by_state = summary.get("by_state", {})
        open_count = summary.get("open", 0)
        if summary.get("tasks", 0) == 0:
            if lane_ids:
                names = " and ".join(
                    _spoken_name(l, self.lanes.get(l)) for l in lane_ids)
                return f"No tasks for {names} yet."
            return "No tasks yet."
        parts = [f"{n} {name}" for name, n in by_state.items() if n]
        scope = ""
        if lane_ids:
            scope = " for " + " and ".join(
                _spoken_name(l, self.lanes.get(l)) for l in lane_ids)
        noun = "task" if open_count == 1 else "tasks"
        return (f"Status{scope}. {open_count} open {noun}. "
                f"{', '.join(parts)}.")

    def _poll_task(self, task, spoken_event_ids):
        task_id, lane_id = task["id"], task["lane"]
        lane = self.lanes.get(lane_id)
        name = _spoken_name(lane_id, lane)
        state_now, note = task["state"], ""
        if task_id in self._pending:
            note = "Waiting to send."
        elif task_id in self._sending:
            note = "Still being sent."
        elif lane is None:
            state_now = "unknown"
            self._set_state(task_id, "unknown")
            note = f"{name} is not available to check."
        elif task.get("external_id"):
            try:
                if self._slow.get(lane_id):
                    raise _LaneSlow(lane_id)  # still busy with the last one
                events = self._ask_lane(
                    lane_id, lambda: lane.poll(task["external_id"])) or []
            except _LaneSlow:
                events = []  # slow is not lost: the task keeps its state
                note = f"{name} is slow to answer."
            except Exception:
                events = []
                state_now = "unknown"
                self._set_state(task_id, "unknown")
                note = f"I could not check {name}."
            for event in events:
                kind = getattr(event, "kind", "unknown")
                summary = getattr(event, "summary", "") or ""
                key = getattr(event, "key", None)
                if key is not None and (task_id, key) not in self._seen_events:
                    self._seen_events.add((task_id, key))
                    stored = self._add_event(
                        task_id, kind, summary,
                        link=getattr(event, "link", None), key=key)
                    if stored is not None:
                        spoken_event_ids.append(stored["id"])
                if kind in _EVENT_STATES:
                    state_now = _EVENT_STATES[kind]
                if summary:
                    note = " ".join(speakable(summary))
            if events:
                try:
                    self.ledger.move_open_task(task_id, state_now)
                except Exception:
                    pass
        line = f"{name}, task {task_id}, {task['title']}, {state_now}."
        if note and note.rstrip(".").lower() not in line.lower():
            line = f"{line} {note}"
        return line

    # -- catch up (SB-25) ---------------------------------------------------

    def _catch_up(self, state):
        """Ledger-only report: what needs Brian, then failures, then work
        finished. No lane is polled and no model is called, so a hung lane
        never delays the answer. Event-backed items are marked spoken only
        when ``next`` reads them; open approvals and blocked/awaiting/
        unknown tasks stay listed until resolved. Nothing is recommended.
        """
        needs, later = [], []   # lines needing a decision, then the rest
        # Each item is (line, event id, pull request info or None).
        carded = set()          # tasks whose open approval is already listed
        if self.approvals is not None:
            for row in self.approvals.pending():
                carded.add(row["task_id"])
                task = self.ledger.get_task(row["task_id"])
                if task is not None:
                    name = _spoken_name(task["lane"],
                                        self.lanes.get(task["lane"]))
                    prefix = (f"Approval {row['id']}, {name},"
                              f" task {task['id']}, {task['title']}")
                else:
                    prefix = f"Approval {row['id']}, task {row['task_id']}"
                needs.append((f"{prefix}: {row['action']} — {row['target']}"
                              " is waiting on a tap.", None, None))
        for task in self.ledger.open_tasks():
            if task["state"] not in _NEEDS_STATES:
                continue
            if task["state"] == "awaiting_approval" and task["id"] in carded:
                continue
            name = _spoken_name(task["lane"], self.lanes.get(task["lane"]))
            line = (f"{name}, task {task['id']}, {task['title']}:"
                    f" {_NEEDS_WORDS[task['state']]}.")
            event_id = None
            # Heard or not: _news usually speaks a question as it arrives.
            question = self.ledger.last_question(task["id"])
            if question and question["summary"]:
                line += " " + " ".join(speakable(question["summary"]))
                event_id = question["id"]
            needs.append((line, event_id, None))
        events = self._pending_events()
        for kind in ("failure", "completion"):
            for event in events:
                if event["kind"] != kind:
                    continue
                # Only the structured link counts; an address in the
                # summary text is words, never a card address (SB-26).
                pr = (_pr_number(event.get("link"))
                      if kind == "completion" else None)
                info = (event["task_id"], pr, event.get("link")) \
                    if pr is not None else None
                later.append((self._event_line(event), event["id"], info))
        count = len(needs)
        if not count and not later:
            state.report = []
            state.report_index = 0
            state.report_events = {}
            state.report_prs = {}
            return [self._say(state, "Nothing is waiting on you.")]
        header = ("1 thing needs you." if count == 1
                  else f"{count} things need you." if count
                  else "Nothing needs you.")
        report, marked, prs = [header], {}, {}
        for text, event_id, pr in needs + later:
            if event_id is not None:
                marked[len(report)] = event_id
            if pr is not None:
                prs[len(report)] = pr
            report.append(text)
        state.report = report
        state.report_index = 0
        state.report_events = marked
        state.report_prs = prs
        return [self._say(state, header)]

    def _next(self, state):
        if not state.report:
            return [self._say(state, "There is no report to read.")]
        if state.report_index + 1 >= len(state.report):
            return [self._say(state, "That is the end of the report.")]
        state.report_index += 1
        # A catch-up item read aloud is its event's first reading.
        event_id = state.report_events.get(state.report_index)
        if event_id is not None and hasattr(self.ledger, "mark_spoken"):
            try:
                self.ledger.mark_spoken(event_id)
            except sqlite3.Error:
                pass  # still unspoken, so it is offered again next time
        return self._read_line(state)

    def _read_line(self, state):
        outs = [self._say(state, state.report[state.report_index])]
        pr = state.report_prs.get(state.report_index)
        if pr is not None:
            outs.extend(self._offer_pr_card(state, pr))
        return outs

    def _offer_pr_card(self, state, pr):
        """One card for a finished task's pull request, made when read.

        Cards expire after ten minutes, so the card is made here — not
        when the event arrives.  An open card for the same target is
        reused.  A tap opens the page and nothing else; nothing here
        approves, merges or touches a lane.
        """
        if self.approvals is None:
            return []
        task_id, number, url = pr
        try:
            action = f"Review pull request {number}"
            approval_id = next((row["id"]
                                for row in self.approvals.pending()
                                if row["target"] == url), None)
            if approval_id is None:
                approval_id = self.approvals.request(
                    task_id, action, url)["id"]
        except (sqlite3.Error, ValueError):
            return []  # a card is an offer, never a reason to lose the line
        return self._show_approval(state, approval_id)

    def _repeat(self, state):
        if state.report:
            return self._read_line(state)  # a new card if the old one expired
        if state.last_say:
            return [self._say(state, state.last_say)]
        return [self._say(state, "There is nothing to repeat.")]
