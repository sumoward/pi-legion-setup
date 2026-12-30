"""Call loop and interruption (SB-11, see switchboard/CONTRACT.md).

Joins the microphone (the speech engine's listen direction), the
router core and the speaker (the speech engine's speak direction)
into one call with the four contract states: ``idle listening
thinking speaking``.

    Call(core, session=..., speak_sink=..., emit=..., clock=...)

- ``core`` is anything with ``handle(session, text) -> list[Out]``
  (the real :class:`switchboard.core.Switchboard` qualifies).
- ``speak_sink`` is anything with ``async speak(id, text, lane)``
  (awaits until that sentence has been fully played) and
  ``async cancel(id)`` (stops it at once).  ``None`` keeps the call
  text-only: sentences are queued and dropped, never spoken.
- ``emit(frame)`` receives contract server frames (dicts).
- ``clock`` is a ``() -> float`` callable (``time.monotonic`` by
  default); tests inject a fake clock to walk the 300 ms window.

Rules this module implements:

1. Speech start while speaking stops the sound at once: the engine
   is cancelled in the same turn, the interrupted reply is dropped
   from the queue, and an interrupted answer never carries on later
   (a per-reply cancel token keeps whatever the core returns
   afterwards silent).  Those words are still shown, because the
   core may already have sent the work.
2. While speaking and for 300 ms after speaking ends (measured
   from the last sentence finishing, the echo tail), only stop
   words act: a final transcript that parses to ``stop`` or
   ``hang_up`` passes, anything else is treated as the switchboard's
   own voice and is dropped without ever reaching the core.  What
   counts is when the words *started*: the engine sends the final
   0.8 s after they end, long after the window has closed.  A
   client that reports headphones (``headphones: true`` on hello)
   has a clean mic, so the guard lifts entirely.
   "No" and "cancel that" pass too: a task is read back during the
   two seconds in which they can still call it off.
3. A lost speech engine falls back to typing: the error message is
   passed to the client as a plain ``error`` frame, the call stays
   in ``listening`` and typed text keeps working.
4. Nothing is spoken while Brian is talking; it waits for him to end.

Standard library only; ``websockets`` is never imported here (the
gateway owns the transport).  Nothing in this module logs or stores
a token or raw audio.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import re
import time
from types import SimpleNamespace

from .router import parse as parse_route
from .speaker import SpeechQueue

__all__ = [
    "PROTECT_SECONDS",
    "CALL_STATES",
    "Call",
]

logger = logging.getLogger("switchboard.call")

PROTECT_SECONDS = 0.3
TALK_LIMIT = 15.0  # longest wait for Brian to finish talking
NOISE_WAIT = 3.0  # after a sound: how long words may take to come
CALL_STATES = ("idle", "listening", "thinking", "speaking")
# Final transcripts may act on these during the echo guard window.
# Said while thinking: no more meant for anybody than a cough is.
_HESITATION = re.compile(r"(?:(?:m+|h+m+|u+m+|u+h+|e+r+m*|a+h+)[\s.,?!-]*)+", re.I)
# Affirmations are answers, not hesitation noise: let the core hear them.
_AFFIRMATION = re.compile(r"(?:uh[- ]huh|mm[- ]hmm|mhm)[\s.,?!]*", re.I)
_STOP_KINDS = frozenset(("stop", "hang_up"))
# So may these: a task is read back while it can still be called off, and
# the most they can do is stop something.
_UNDO = re.compile(
    r"(no|nope|cancel|don'?t|do not|never ?mind)", re.I)
_ENGINE_LOST_MESSAGE = "the speech engine connection was lost"


class Call:
    """One call: mic in, core through, speaker out, four states."""

    def __init__(
        self,
        core,
        *,
        session="call",
        speak_sink=None,
        emit=None,
        clock=None,
        priority_for=None,
        frame_for=None,
    ):
        self.core = core
        self.session = str(session)
        self._speak = speak_sink
        self._emit = emit
        self._clock = clock if clock is not None else time.monotonic
        # Outs carry no priority: by default every say is a reply, so
        # a barge-in drops the whole answer.  Pass priority_for(out)
        # to map report lines to "report" (SB-04: stop keeps them).
        self._priority_for = priority_for or (lambda out: "reply")
        # The gateway maps outs to frames itself, so that say ids stay
        # unique across typed and spoken answers.
        self._frame_for = frame_for or self._plain_frame
        self.queue = SpeechQueue()
        self._state = "listening"  # a connected call listens
        self._headphones = False
        self._turn = 0             # cancel token: grows on each interrupt
        self._started_guarded = None  # was the echo guard on at speech start
        self._quiet = asyncio.Event()  # clear while Brian is talking
        self._quiet.set()
        self._tasks = set()        # keeps scheduled work alive
        self._protect_until = 0.0  # clock value the guard ends at
        self._say_seq = 0          # say frame ids (contract)
        self._audio_seq = 0        # playback ids for the engine
        self._lane_pairs: list = []  # (SpeechItem, lane) by identity
        self._current_audio = None
        self._play_task = None
        self._listen_task = None
        self._idle_pending = False
        self._engine_lost = False
        self._speak_lost = False
        self._sentence_told = False
        self._closed = False
        # After an interruption: what the queue kept waits for the next
        # answer, it does not carry on by itself.
        self._halted = False
        self._barged = False       # halted by a sound, not by "stop"
        self._playing = None       # (SpeechItem, lane) being said
        self._cut = None           # news that a sound cut off
        self._repeated = None      # said again once; never in a loop

    # -- state ---------------------------------------------------------------

    @property
    def state(self):
        return self._state

    @property
    def turn(self):
        """Take this before asking the core, and give it to deliver()."""
        return self._turn

    @property
    def headphones(self):
        return self._headphones

    def set_headphones(self, flag):
        """The client reports headphones: the echo guard lifts."""
        self._headphones = bool(flag)

    async def _push(self, frame):
        """Send one frame; ``emit`` may be sync or async."""
        if self._emit is None:
            return
        try:
            result = self._emit(frame)
            if inspect.isawaitable(result):
                await result
        except Exception:
            pass  # the page has gone; the gateway ends the call

    async def _set_state(self, state):
        if state not in CALL_STATES or state == self._state:
            return
        self._state = state
        await self._push({"type": "state", "call": state})

    def _protected(self):
        """Echo guard on: speaking, or within the 300 ms tail."""
        if self._state == "speaking" or self._current_audio is not None:
            return True
        return self._clock() < self._protect_until

    # -- the mic direction ----------------------------------------------------

    def attach_listen(self, listen):
        """Run one listen stream as its own task; returns the task.

        ``listen`` needs ``on_start``/``on_end``/``on_final``
        attributes and ``async run()`` (the SB-10 ``ListenStream``
        qualifies); the callbacks are bound here.  A stream that
        gives up falls back to typing with a message.
        """
        listen.on_start = lambda: self._schedule(self.speech_start())
        listen.on_end = lambda: self._schedule(self.speech_end())
        listen.on_final = (
            lambda text, ms=0: self._schedule(self.handle_final(text, ms)))
        listen.on_drop = self._listen_dropped
        self._listen_task = asyncio.ensure_future(self._run_listen(listen))
        return self._listen_task

    def _schedule(self, coro):
        try:
            task = asyncio.ensure_future(coro)
        except RuntimeError:  # no loop (shutdown race): drop it
            coro.close()
            return None
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    def _listen_dropped(self):
        # No speech_end will come for words cut off by a lost connection.
        self._started_guarded = None
        self._quiet.set()

    async def _run_listen(self, listen):
        try:
            await listen.run()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # SpeechError messages are plain by contract; anything
            # else may carry paths, so it stays a generic message.
            from .speech import SpeechError
            message = str(exc) if isinstance(exc, SpeechError) else \
                _ENGINE_LOST_MESSAGE
            await self._engine_lost_message(message)

    async def _engine_lost_message(self, message):
        """A lost engine: say so once, keep the call alive for typing."""
        if self._engine_lost or self._closed or self._state == "idle":
            return
        self._engine_lost = True
        await self._push({"type": "error",
                          "message": f"{message}; please type instead."})
        await self._set_state("listening")

    async def speech_start(self):
        """Mic VAD fired: barge-in.  Speaking stops at once."""
        if self._closed or self._state == "idle":
            return
        self._started_guarded = self._protected() and not self._headphones
        self._quiet.clear()
        if (self._state in ("speaking", "thinking")
                or self._current_audio is not None):
            await self.interrupt(barged=True)

    async def speech_end(self):
        """Mic VAD ended an utterance; the final transcript decides."""
        self._quiet.set()
        if self._barged:
            turn = self._turn
            await asyncio.sleep(NOISE_WAIT)
            if turn == self._turn:
                self._only_noise()

    def _only_noise(self):
        """No words came: a cough must not hold back waiting news."""
        if self._barged and not self._closed:
            self._barged = self._halted = False
            if self._cut is not None and self._cut[0] is not self._repeated:
                self._repeated = self._cut[0]
                self.queue.again(self._repeated)
                self._lane_pairs.append(self._cut)
            self._cut = None
            if self.queue:
                self._start_play()

    async def handle_final(self, text, ms=0):
        """One final transcript from the engine."""
        self._quiet.set()
        guarded, self._started_guarded = self._started_guarded, None
        if guarded is None:  # no speech_start came: go by the time now
            guarded = self._protected() and not self._headphones
        text = (text or "").strip()
        if (not text or self._closed or self._state == "idle"
                or (_HESITATION.fullmatch(text)
                    and not _AFFIRMATION.fullmatch(text))):
            self._only_noise()
            return
        kind = parse_route(text).kind
        if guarded:
            if kind not in _STOP_KINDS | {"cancel"} and not _UNDO.fullmatch(text.strip(" .,!?")):
                # Almost certainly the switchboard's own voice:
                # never a dispatch, never reaches the core.
                logger.info("dropped speech inside the echo guard window")
                self._only_noise()
                return
        self._barged = False
        if kind in _STOP_KINDS:
            # Also drops answers still to come.
            await self.interrupt(everything=kind == "hang_up")
        await self.utterance(text)

    # -- one utterance through the core --------------------------------------

    async def utterance(self, text, *, client_id=None):
        """Send one transcribed utterance through the core."""
        text = (text or "").strip()
        if not text:
            return
        turn = self._turn
        heard = {"type": "heard", "text": text}
        if client_id is not None:
            heard["client_id"] = client_id
        await self._push(heard)
        if self._current_audio is None:
            await self._set_state("thinking")
        try:
            outs = await asyncio.to_thread(
                self.core.handle, self.session, text, spoken=True)
        except Exception:
            # Never echo exception text: it may carry paths or keys.
            logger.warning("switchboard core failed handling an utterance")
            await self._push({"type": "error",
                              "message": "Something went wrong handling that. "
                                         "Nothing was sent."})
            outs = []
        await self.deliver(outs, turn)
        if self._state == "thinking" and turn == self._turn and not self.queue:
            await self._set_state("listening")

    @staticmethod
    def _data(out):
        data = getattr(out, "data", None)
        return data if isinstance(data, dict) else {}

    def _plain_frame(self, out):
        kind, text = getattr(out, "kind", ""), getattr(out, "text", "")
        lane = getattr(out, "lane", None)
        if kind == "say":
            self._say_seq += 1
            return {"type": "say", "id": self._say_seq, "lane": lane, "text": text}
        if kind == "card":
            return {"type": "card", "approval": self._data(out).get("approval"),
                    "text": text}
        if kind == "state":
            return {"type": "state", "action": text}
        return {"type": "show", "lane": lane, "text": text}

    async def deliver(self, outs, turn=None):
        """Show what the core returned, and read its answers out.

        ``turn`` is the call's turn from before the core was asked: if
        Brian interrupted since, the words are shown but not spoken.
        """
        for out in outs or []:
            stale = self._closed or (turn is not None and turn != self._turn)
            if self._data(out).get("call") == "idle":
                self._idle_pending = True  # goodbye first, then idle
                continue
            frame = self._frame_for(out)
            if frame["type"] == "say":
                if stale:
                    frame = {"type": "show", "lane": frame.get("lane"),
                             "text": frame.get("text")}
                elif not self._data(out).get("cut"):
                    self._enqueue(out)
            elif frame["type"] == "state":
                frame["call"] = self._state
            await self._push(frame)
        await self.play()

    async def speak_frames(self, frames, turn):
        """Read out the answers in frames the page already has."""
        if turn != self._turn:
            frames = [f for f in frames if f.get("type") != "say"]
        for frame in frames:
            if frame.get("type") == "state" and frame.get("call") == "idle":
                self._idle_pending = True
            elif (frame.get("type") == "say"
                    and not (frame.get("data") or {}).get("cut")):
                self._enqueue(SimpleNamespace(**frame))
        await self.play()

    def _enqueue(self, out):
        if self._speak is None or self._speak_lost or self._state == "idle":
            return
        items = self.queue.enqueue(getattr(out, "text", "") or "",
                                   self._priority_for(out))
        if items:
            self._halted = False
        lane = getattr(out, "lane", None)
        self._lane_pairs.extend((item, lane) for item in items)

    async def play(self):
        """Speak what is queued; with nothing to say, go idle if asked."""
        if self._closed:
            return
        if self.queue and not self._halted:
            self._start_play()
        elif self._idle_pending:
            self._idle_pending = False
            await self._set_state("idle")

    # -- the speaker direction -------------------------------------------------

    def _lane_for(self, item):
        for index, (queued_item, lane) in enumerate(self._lane_pairs):
            if queued_item is item:
                del self._lane_pairs[index]
                return lane
        return None

    def _start_play(self):
        if self._play_task is not None and not self._play_task.done():
            return
        self._play_task = asyncio.ensure_future(self._play_loop())
        self._play_task.add_done_callback(self._played)

    def _played(self, _task):
        # An answer may have come in while the loop was ending.
        if self.queue and not self._closed and not self._halted:
            self._start_play()

    async def _play_loop(self):
        try:
            while self.queue:
                if not self._quiet.is_set():
                    try:
                        await asyncio.wait_for(self._quiet.wait(), TALK_LIMIT)
                    except TimeoutError:
                        self._quiet.set()
                item = self.queue.next()
                if item is None:
                    break
                lane = self._lane_for(item)
                self._playing = (item, lane)
                self._audio_seq += 1
                audio_id = f"say-{self._audio_seq}"
                self._current_audio = audio_id
                await self._set_state("speaking")
                try:
                    await self._speak.speak(audio_id, item.text, lane)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    from .speech import SentenceError, SpeechError
                    if isinstance(exc, SentenceError):
                        # Its words are on the page; go on with the next.
                        self.queue.finish()
                        self._current_audio = None
                        if not self._sentence_told:
                            self._sentence_told = True
                            await self._push({
                                "type": "error",
                                "message": f"Could not say that aloud: {exc}."})
                        continue
                    message = str(exc) if isinstance(exc, SpeechError) \
                        else "could not speak through the engine"
                    self._speak_lost = True
                    self.queue.clear()
                    await self._engine_lost_message(message)
                    return
                self.queue.finish()
                self._current_audio = None
        finally:
            self._current_audio = None
            if self._state == "speaking":
                # The echo tail: the guard runs 300 ms past the last
                # sentence, measured from when speaking ended.
                self._protect_until = self._clock() + PROTECT_SECONDS
            if self._idle_pending:
                self._idle_pending = False
                await self._set_state("idle")
            elif self._state == "speaking":
                await self._set_state("listening")

    async def interrupt(self, everything=False, barged=False):
        """Stop the sound at once; the interrupted answer never carries on.

        With ``everything`` (hang up) nothing is kept for later either.
        ``barged``: a sound did it, and it may prove to be only a cough.
        """
        self._turn += 1
        self._halted = True
        # Before anything is awaited: a "stop" meanwhile must win.
        self._barged, self._cut = barged, None
        if (barged and self._current_audio is not None
                and self._playing[0].priority != "reply"):
            self._cut = self._playing
        was_speaking = self._state == "speaking" or self._current_audio is not None
        play = self._play_task
        if (play is not None and not play.done()
                and play is not asyncio.current_task()):
            play.cancel()
        audio_id, self._current_audio = self._current_audio, None
        if everything:
            self.queue.clear()
        else:
            self.queue.stop()  # drops the reply; keeps interrupts/reports
        kept = {id(item) for item in self.queue.pending()}
        self._lane_pairs = [pair for pair in self._lane_pairs
                            if id(pair[0]) in kept]
        if audio_id is not None and self._speak is not None:
            try:
                await self._speak.cancel(audio_id)
            except Exception:
                pass  # the engine is gone; the message comes separately
        if was_speaking:
            self._protect_until = self._clock() + PROTECT_SECONDS
            await self._push({"type": "cut"})  # sound already sent goes too
        if self._state in ("speaking", "thinking"):
            await self._set_state("listening")

    async def stop_speaking(self, everything=False):
        """The client's ``stop`` frame: stop the sound, keep the work.

        An answer still to come is shown, but not spoken either.
        """
        if not self._closed:
            await self.interrupt(everything)

    # -- lifecycle -------------------------------------------------------------

    async def close(self):
        """End the call: stop sound and mic; the session keeps its state."""
        self._closed = True
        self._turn += 1
        # An utterance the core already has is left to finish: the work
        # may be sent, so its answer is still shown.
        tasks = [task for task in (self._listen_task, self._play_task)
                 if task is not None and not task.done()]
        self._listen_task = self._play_task = None
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)