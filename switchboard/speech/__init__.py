"""Speech engine client (SB-10).

See ``switchboard/CONTRACT.md`` and ``switchboard/speech/pi_speech.py``.
"""

from .pi_speech import (
    CONNECT_FAILED_MESSAGE,
    DEFAULT_VOICE,
    GAVE_UP_MESSAGE,
    NOT_READY_MESSAGE,
    ListenStream,
    PiSpeech,
    SpeakStream,
    SpeechError,
)

__all__ = [
    "CONNECT_FAILED_MESSAGE",
    "DEFAULT_VOICE",
    "GAVE_UP_MESSAGE",
    "NOT_READY_MESSAGE",
    "ListenStream",
    "PiSpeech",
    "SpeakStream",
    "SpeechError",
]
