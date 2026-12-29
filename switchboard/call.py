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
   (a per-reply cancel token discards whatever the core returns
   afterwards).
2. While speaking and for 300 ms after speaking ends (measured
   from the last sentence finishing, the echo tail), only stop
   words act: a final transcript that parses to ``stop`` or
   ``hang_up`` passes, anything else is treated as the switchboard's
   own voice and is dropped without ever reaching the core.  A
   client that reports headphones (``headphones: true`` on hello)
   has a clean mic, so the guard lifts entirely.
3. A lost speech engine falls back to typing: the error message is
   passed to the client as a plain ``error`` frame, the call stays
   in ``listening`` and typed text keeps working.

Standard library only; ``websockets`` is never imported here (the
gateway owns the transport).  Nothing in this module logs or stores
a token or raw audio.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import time

from .router import parse as parse_route
from .speaker import SpeechQueue

__all__ = [
    "PROTECT_SECONDS",
    "CALL_STATES",
    "Call",
]

logger = logging.getLogger("switchboard.call")

PROTECT_SECONDS = 0.3
CALL_STATES = ("idle", "listening", "thinking", "speaking")
# Final transcripts may act on these during the echo guard window.
_STOP_KINDS = frozenset(("stop", "hang_up"))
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
    ):
        self.core = core
        self.session = str(session)
        self._speak = speak_sink
        self._emit = emit if emit is not None else None
        self._clock = clock if clock is not None else time.monotonic
        # Outs carry no priority: by default every say is a reply, so
        # a barge-in drops the whole answer.  Pass priority_for(out)
        # to map report lines to "report" (SB-04: stop keeps them).
        self._priority_for = priority_for or (lambda out: "reply")
        self.queue = SpeechQueue()
        self._state = "listening"  # a connected call listens
        self._headphones = False
        self._turn = 0             # cancel token: one per reply
        self._protect_until = 0.0  # clock value the guard ends at
        self._say_seq = 0          # say frame ids (contract)
        self._audio_seq = 0        # playback ids for the engine
        self._lane_pairs: list = []  # (SpeechItem, lane) by identity
        self._current_audio = None
        self._handle_task = None
        self._play_task = None
        self._listen_task = None
        self._idle_pending = False
        self._engine_lost = False
        self._closed = False

    # -- state ---------------------------------------------------------------

    @property
    def state(self):
        return self._state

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
        result = self._emit(frame)
        if inspect.isawaitable(result):
            await result

    async def _set_state(self, state):
        if state not in CALL_STATES or state == self._state:
            return
        self._state = state
        await self._push({"type": "state", "call": state})

    def _protected(self):
        """Echo guard on: speaking, or within the 300 ms tail."""
        if self._state == "speaking":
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
        self._listen_task = asyncio.ensure_future(self._run_listen(listen))
        return self._listen_task

    def _schedule(self, coro):
        try:
            return asyncio.ensure_future(coro)
        except RuntimeError:  # no loop (shutdown race): drop it
            coro.close()
            return None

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
        if self._engine_lost:
            return
        self._engine_lost = True
        await self._push({"type": "error",
                          "message": f"{message}; please type instead."})
        await self._set_state("listening")

    async def speech_start(self):
        """Mic VAD fired: barge-in.  Speaking stops at once."""
        if self._closed:
            return
        if (self._state in ("speaking", "thinking")
                or self._current_audio is not None):
            await self.interrupt()

    async def speech_end(self):
        """Mic VAD ended a utterance; the final transcript decides."""

    async def handle_final(self, text, ms=0):
        """One final transcript from the engine."""
        text = (text or "").strip()
        if not text or self._closed:
            return
        if self._protected() and not self._headphones:
            kind = parse_route(text).kind
            if kind not in _STOP_KINDS:
                # Almost certainly the switchboard's own voice:
                # never a dispatch, never reaches the core.
                logger.info("dropped speech inside the echo guard window")
                return
            if kind == "stop":
                await self.interrupt()  # a stop word stops the sound
        await self.utterance(text)

    # -- one utterance through the core --------------------------------------

    async def utterance(self, text, *, client_id=None):
        """Send one utterance (typed or transcribed) through the core."""
        text = (text or "").strip()
        if not text:
            return
        self._turn += 1
        turn = self._turn
        heard = {"type": "heard", "text": text}
        if client_id is not None:
            heard["client_id"] = client_id
        await self._push(heard)
        await self._set_state("thinking")
        self._handle_task = asyncio.ensure_future(self._run_core(text, turn))
        try:
            await self._handle_task
        except asyncio.CancelledError:
            if self._handle_task is not None and self._handle_task.cancelled():
                return  # interrupted: the answer never carries on
            raise
        finally:
            if self._handle_task is not None and self._handle_task.done():
                self._handle_task = None

    async def _run_core(self, text, turn):
        try:
            outs = await asyncio.to_thread(self.core.handle, self.session, text)
        except asyncio.CancelledError:
            raise
        except Exception:
            # Never echo exception text: it may carry paths or keys.
            logger.warning("switchboard core failed handling an utterance")
            await self._push({"type": "error",
                              "message": "Something went wrong handling that. "
                                         "Nothing was sent."})
            if turn == self._turn:
                await self._set_state("listening")
            return
        if turn != self._turn:
            return  # interrupted mid-answer: dropped, never carried on
        for out in outs or []:
            kind = getattr(out, "kind", "")
            lane = getattr(out, "lane", None)
            data = getattr(out, "data", None) or {}
            if kind == "say":
                self._say_seq += 1
                await self._push({"type": "say", "id": self._say_seq,
                                  "lane": lane,
                                  "text": getattr(out, "text", "")})
                items = self.queue.enqueue(out.text or "",
                                           self._priority_for(out))
                self._lane_pairs.extend((item, lane) for item in items)
            elif kind == "show":
                await self._push({"type": "show", "lane": lane,
                                  "text": getattr(out, "text", "")})
            elif kind == "card":
                approval = data.get("approval") if isinstance(data, dict) \
                    else None
                await self._push({"type": "card", "approval": approval,
                                  "text": getattr(out, "text", "")})
            elif kind == "state":
                call = data.get("call") if isinstance(data, dict) else None
                if call == "idle":
                    # Goodbye first (if anything was said), then idle.
                    self._idle_pending = True
                    continue
                await self._push({"type": "state",
                                  "call": call if call in CALL_STATES
                                  else "listening",
                                  "action": getattr(out, "text", "")})
        if self.queue:
            self._start_play()
        elif self._idle_pending:
            self._idle_pending = False
            await self._set_state("idle")
        elif turn == self._turn and self._state == "thinking":
            await self._set_state("listening")

    # -- the speaker direction -------------------------------------------------

    def _lane_for(self, item):
        for queued_item, lane in self._lane_pairs:
            if queued_item is item:
                return lane
        return None

    def _start_play(self):
        if self._play_task is not None and not self._play_task.done():
            return
        self._play_task = asyncio.ensure_future(self._play_loop())

    async def _play_loop(self):
        await self._set_state("speaking")
        try:
            while self.queue:
                item = self.queue.next()
                if item is None:
                    break
                lane = self._lane_for(item)
                self._audio_seq += 1
                audio_id = f"say-{self._audio_seq}"
                self._current_audio = audio_id
                if self._speak is not None:
                    try:
                        await self._speak.speak(audio_id, item.text, lane)
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        from .speech import SpeechError
                        message = str(exc) if isinstance(exc, SpeechError) \
                            else "could not speak through the engine"
                        await self._engine_lost_message(message)
                        return
                self.queue.finish()
                self._current_audio = None
        finally:
            self._current_audio = None
            if not self._engine_lost:
                # The echo tail: the guard runs 300 ms past the last
                # sentence, measured from when speaking ended.
                self._protect_until = self._clock() + PROTECT_SECONDS
            if self._idle_pending:
                self._idle_pending = False
                await self._set_state("idle")
            elif self._state == "speaking":
                await self._set_state("listening")

    async def interrupt(self):
        """Stop the sound at once; the interrupted answer never carries on."""
        self._turn += 1
        was_speaking = self._state == "speaking" or self._current_audio is not None
        handle = self._handle_task
        if handle is not None and not handle.done():
            handle.cancel()
        play = self._play_task
        if (play is not None and not play.done()
                and play is not asyncio.current_task()):
            play.cancel()
        audio_id, self._current_audio = self._current_audio, None
        self.queue.stop()  # drops the reply; keeps interrupts/reports
        if audio_id is not None and self._speak is not None:
            try:
                await self._speak.cancel(audio_id)
            except Exception:
                pass  # the engine is gone; the message comes separately
        if was_speaking:
            self._protect_until = self._clock() + PROTECT_SECONDS
        if self._state in ("speaking", "thinking"):
            await self._set_state("listening")

    async def stop_speaking(self):
        """The client's ``stop`` frame: stop the sound, keep the work."""
        if not self._closed and (self._state == "speaking"
                                 or self._current_audio is not None):
            await self.interrupt()

    # -- lifecycle -------------------------------------------------------------

    async def close(self):
        """End the call: cancel every task; the session keeps its state."""
        self._closed = True
        self._turn += 1
        tasks = [task for task in (self._listen_task, self._play_task,
                                   self._handle_task)
                 if task is not None and not task.done()]
        self._listen_task = self._play_task = self._handle_task = None
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)