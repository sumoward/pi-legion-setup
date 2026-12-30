"""Speech engine client (SB-10).

See ``switchboard/CONTRACT.md`` and ``switchboard/speech/pi_speech.py``.
"""

from .pi_speech import (
    CONNECT_FAILED_MESSAGE,
    GAVE_UP_MESSAGE,
    NOT_READY_MESSAGE,
    VOICES,
    ListenStream,
    PiSpeech,
    SentenceError,
    SpeakStream,
    SpeechError,
)

__all__ = [
    "CONNECT_FAILED_MESSAGE",
    "GAVE_UP_MESSAGE",
    "NOT_READY_MESSAGE",
    "VOICES",
    "ListenStream",
    "PiSpeech",
    "SentenceError",
    "SpeakStream",
    "SpeechError",
]
