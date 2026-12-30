"""Speakable text and the speech queue (SB-04).

`speakable(text)` turns a written report into short sentences that are
worth hearing: no code, links, hashes, paths or Markdown. Anything
dropped here still exists in the written (`show`) channel; this module
only decides what is said out loud.

`SpeechQueue` holds those sentences at three priorities,
`interrupt` (blocked, or needs Brian) > `reply` > `report`, first in
first out within a priority. It is passive: a caller pops an item,
speaks it, and calls `finish()`. `stop()` is the barge-in: it drops
the sentence being spoken and any unspoken replies (a cut-off answer
must not resume later), and keeps unspoken interrupts and reports,
which are still true later. The caller must halt its playback loop on
`stop()`; the kept items are for the next time speaking is asked for,
not for immediate resumption.
"""

from __future__ import annotations

import html
import re
import threading
from collections import deque
from dataclasses import dataclass

from .ledger import _redact

MAX_CHARS = 199  # every spoken sentence is under 200 characters
PRIORITIES = ("interrupt", "reply", "report")

# --- speakable: block-level Markdown -------------------------------------

_FENCE = re.compile(r"^[ \t]*(?:```|~~~)[^\n]*\n.*?^[ \t]*(?:```|~~~)[ \t]*$",
                    re.MULTILINE | re.DOTALL)
_UNCLOSED_FENCE = re.compile(r"^[ \t]*(?:```|~~~).*\Z", re.MULTILINE | re.DOTALL)
_REF_DEF = re.compile(r"^\s{0,3}\[\^?[^\]]+\]:\s*\S+.*$")
_TABLE_SEP = re.compile(r"^\s*\|?[\s:|-]+\|?\s*$")
_HRULE = re.compile(r"^\s{0,3}(?:-{3,}|\*{3,}|_{3,}|={3,})\s*$")
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+(.*?)\s*#*\s*$")
_QUOTE = re.compile(r"^\s{0,3}>\s?")
_LIST_ITEM = re.compile(r"^\s*(?:[-*+]|\d{1,3}[.)])\s+(?:\[[ xX]\]\s+)?")
_INDENTED = re.compile(r"^(?: {4}|\t)")

# --- speakable: inline junk ------------------------------------------------

_IMAGE = re.compile(r"!\[([^\]]*)\]\([^)]*\)")
_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_REF_LINK = re.compile(r"\[([^\]]+)\]\[[^\]]*\]")
_FOOTNOTE = re.compile(r"\[\^[^\]]+\]")
_AUTOLINK = re.compile(r"<(?:https?|ftp)://[^>\s]+>")
_URL = re.compile(r"\b(?:https?|ftp)://[^\s<>()\[\]]+")
_WWW = re.compile(r"\bwww\.[^\s<>()\[\]]+")
_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")
_IP = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}(?::\d+)?\b")
_DOMAIN = re.compile(
    r"\b(?:[\w-]+\.)+(?:com|ie|org|net|io|dev|co|uk|ai|app|gov|edu)\b(?:/\S*)?")
_INLINE_CODE = re.compile(r"``[^`]*``|`[^`\n]*`")
_HTML_TAG = re.compile(r"</?[A-Za-z][^>]*>")
_UUID = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")
_LABELLED_HASH = re.compile(
    r"\b(?:sha-?(?:1|224|256|384|512)|md5)\b[:\s]*[0-9a-fA-F]{6,}\b", re.IGNORECASE)
_HEX = re.compile(r"\b0x[0-9a-fA-F]+\b")
# A hash: 7+ hex chars with a digit and a letter (a short commit hash),
# or 12+ hex chars outright. Plain English words and plain numbers stay.
_HASH = re.compile(
    r"\b(?:(?=[0-9a-fA-F]*\d)(?=[0-9a-fA-F]*[a-fA-F])[0-9a-fA-F]{7,}"
    r"|[0-9a-fA-F]{12,})\b")
# An opaque token (key, base64 blob): long, with digits, and mixed case
# or underscores. Ordinary long or hyphenated words stay.
_TOKEN = re.compile(r"\b[A-Za-z0-9][A-Za-z0-9_+/=-]{19,}\b")
_WIN_PATH = re.compile(r"\b[A-Za-z]:\\[^\s]*|\\\\[^\s]+")
# Absolute, home or dot-relative paths. The lookbehind keeps "and/or"
# and "24/7" out of this; they are handled below.
_ABS_PATH = re.compile(r"(?<!\w)(?:~|\.{1,2})?/(?:[^\s/]+/)*[^\s/]*")
_REL_PATH = re.compile(r"\b[\w.-]+(?:/[\w.-]+)+\b")
_FILENAME = re.compile(
    r"\b(?:[\w-]+\.)+(?:py|md|json|toml|ya?ml|txt|sh|js|ts|html|css|png|jpe?g"
    r"|gif|svg|pdf|zip|tar|gz|log|db|sqlite|exe|dll|so|rs|go|java|c|cpp|h)\b",
    re.IGNORECASE)
_ISSUE_REF = re.compile(r"(?<!\w)#(\d+)\b")
# Underscore emphasis only at word boundaries, so snake_case survives it.
_EMPHASIS = [
    re.compile(r"\*\*(.+?)\*\*"),
    re.compile(r"(?<!\w)__(.+?)__(?!\w)"),
    re.compile(r"~~(.+?)~~"),
    re.compile(r"==(.+?)=="),
    re.compile(r"\*([^*]+?)\*"),
    re.compile(r"(?<!\w)_([^_]+?)_(?!\w)"),
]
_SNAKE = re.compile(r"(?<=\w)_(?=\w)")
_SYMBOLS = re.compile(r"[#*`~^|\\<>{}\[\]]")
_EMOJI = re.compile(
    "[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F\u200D\u2022\u00B7]+")
_ARROW = re.compile(r"\s*(?:->|=>|\u2192)\s*")


def _drop(match: re.Match) -> str:
    """Drop a match, keeping any sentence punctuation it swallowed."""
    return " " + match.group(0)[len(match.group(0).rstrip(".,;:!?")):]


def _is_token(match: re.Match) -> str:
    token = match.group(0)
    if not any(c.isdigit() for c in token):
        return token
    mixed_case = any(c.islower() for c in token) and any(c.isupper() for c in token)
    if mixed_case or "_" in token or token.rstrip(".,;:!?").endswith("="):
        return _drop(match)
    return token


def _relative_path(match: re.Match) -> str:
    token = match.group(0).rstrip(".,;:!?")
    parts = token.split("/")
    if all(part.isdigit() for part in parts):
        return match.group(0)  # a date or a fraction, not a path
    if len(parts) > 2 or any(any(c in part for c in "._") or
                             any(c.isdigit() for c in part) for part in parts):
        return _drop(match)  # a path: drop it
    return " ".join(parts) + _drop(match).strip()  # "and/or": say both words


def _segments(text: str) -> list[str]:
    """Split written text into blocks: paragraphs, headings, list items."""
    text = _FENCE.sub("\n", text)
    text = _UNCLOSED_FENCE.sub("", text)
    segments: list[str] = []
    paragraph: list[str] = []

    def flush() -> None:
        if paragraph:
            segments.append(" ".join(paragraph))
            paragraph.clear()

    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            flush()
        elif _REF_DEF.match(line) or _HRULE.match(line):
            flush()
        elif "|" in line and _TABLE_SEP.match(line) and "-" in line:
            continue  # table separator row
        elif "|" in line and stripped.startswith("|"):
            flush()
            cells = [c.strip() for c in stripped.strip("|").split("|")]
            segments.append(", ".join(c for c in cells if c))
        elif _HEADING.match(line):
            flush()
            segments.append(_HEADING.match(line).group(1))
        elif _LIST_ITEM.match(line):
            flush()
            segments.append(_LIST_ITEM.sub("", line).strip())
        elif _INDENTED.match(line):
            flush()  # indented code block
        else:
            paragraph.append(_QUOTE.sub("", line).strip())
    flush()
    return segments


def _clean(segment: str) -> str:
    text = _IMAGE.sub(r"\1", segment)
    text = _LINK.sub(r"\1", text)
    text = _REF_LINK.sub(r"\1", text)
    text = _FOOTNOTE.sub("", text)
    text = _AUTOLINK.sub(" ", text)
    text = _URL.sub(_drop, text)
    text = _WWW.sub(_drop, text)
    text = _EMAIL.sub(_drop, text)
    text = _IP.sub(_drop, text)
    text = _DOMAIN.sub(_drop, text)
    text = _INLINE_CODE.sub(" ", text)
    text = _HTML_TAG.sub(" ", text)
    text = html.unescape(text)
    text = _UUID.sub(" ", text)
    text = _LABELLED_HASH.sub(" ", text)
    text = _HEX.sub(" ", text)
    text = _TOKEN.sub(_is_token, text)
    text = _HASH.sub(" ", text)
    text = _WIN_PATH.sub(_drop, text)
    text = _ABS_PATH.sub(_drop, text)
    text = _REL_PATH.sub(_relative_path, text)
    text = _FILENAME.sub(" ", text)
    text = _ISSUE_REF.sub(r"number \1", text)
    for _ in range(3):  # nested emphasis, e.g. ***both***
        for pattern in _EMPHASIS:
            text = pattern.sub(r"\1", text)
    text = _SNAKE.sub(" ", text)
    text = _ARROW.sub(" to ", text)
    text = _EMOJI.sub(" ", text)
    text = _SYMBOLS.sub(" ", text)
    text = text.replace("&", " and ")
    text = re.sub(r"\s+", " ", text)
    # Dropping paths and links can leave "edited and and and." behind.
    text = re.sub(r"\b(and|or)(?:\s+\1\b)+", r"\1", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+\b(?:and|or)\s*([.!?])", r"\1", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+\b(?:and|or)\s*$", "", text, flags=re.IGNORECASE)
    # Inline numbering: "1. First this. 2. Then that."
    text = re.sub(r"(?<=[.!?])\s+\d{1,3}[.)]\s+", " ", text)
    text = re.sub(r"^\d{1,3}[.)]\s+", "", text)
    text = re.sub(r"\s+([.,!?;:])", r"\1", text)
    text = re.sub(r"([.,!?;:])(?:\s*\1)+", r"\1", text)
    return text.strip(" ,;:-\u2013\u2014")


_ABBREV = re.compile(
    r"\b(Mr|Mrs|Ms|Dr|Prof|Sr|Jr|St|vs|etc|approx|e\.g|i\.e|U\.S|U\.K)\.",
    re.IGNORECASE)
_DECIMAL = re.compile(r"(?<=\d)\.(?=\d)")
_INITIAL = re.compile(r"(?<=\b[A-Z])\.(?=\s[A-Z])")
_SENTENCE_END = re.compile(r"(?<=[.!?\u2026])\s+")
_DOT = "\u0001"


def _sentences(segment: str) -> list[str]:
    text = _ABBREV.sub(lambda m: m.group(1).replace(".", _DOT) + _DOT, segment)
    text = _DECIMAL.sub(_DOT, text)
    text = _INITIAL.sub(_DOT, text)
    text = text.replace("...", "\u2026")
    parts = _SENTENCE_END.split(text)
    return [p.replace(_DOT, ".").strip() for p in parts if p.strip()]


def _chunk(sentence: str) -> list[str]:
    """One sentence, split to under 200 characters at clause or word breaks."""
    chunks = []
    rest = sentence
    while len(rest) > MAX_CHARS:
        window = rest[:MAX_CHARS]  # room for the full stop we add
        cut = max(window.rfind(mark) for mark in (",", ";", ":", "\u2014", "\u2013"))
        if cut < MAX_CHARS // 2:
            cut = window.rfind(" ")
        if cut <= 0:
            cut = MAX_CHARS - 1  # one very long word: hard split
            piece, rest = rest[:cut], rest[cut:].lstrip()
        else:
            piece, rest = rest[:cut], rest[cut + 1:].lstrip()
        piece = piece.strip(" ,;:-\u2013\u2014")
        if piece:
            chunks.append(piece + ".")
    if rest:
        rest = rest.strip(" ,;:")
        if rest and rest[-1] not in ".!?\u2026":
            rest += "."
        if rest:
            chunks.append(rest)
    return chunks


def speakable(text: str | None) -> list[str]:
    """Short sentences worth hearing; no code, links, hashes, paths, Markdown."""
    if not text:
        return []
    # A key an AI repeats is never said aloud.
    text = _redact(text.replace("\r\n", "\n").replace("\r", "\n"))
    sentences: list[str] = []
    for segment in _segments(text):
        cleaned = _clean(segment)
        if not any(c.isalnum() for c in cleaned):
            continue
        for sentence in _sentences(cleaned):
            if any(c.isalnum() for c in sentence):
                sentences.extend(_chunk(sentence))
    return sentences


# --- SpeechQueue ------------------------------------------------------------


@dataclass(frozen=True)
class SpeechItem:
    text: str
    priority: str = "report"


class SpeechQueue:
    """Pending sentences by priority; see the module docstring for `stop()`."""

    def __init__(self) -> None:
        self._pending: dict[str, deque[SpeechItem]] = {
            name: deque() for name in PRIORITIES}
        self._current: SpeechItem | None = None
        self._lock = threading.Lock()

    def enqueue(self, text: str, priority: str = "report") -> list[SpeechItem]:
        """Queue `text` sentence by sentence; returns the items queued."""
        if priority not in self._pending:
            raise ValueError(
                f"unknown priority {priority!r}; expected one of {PRIORITIES}")
        items = [SpeechItem(sentence, priority) for sentence in speakable(text)]
        with self._lock:
            self._pending[priority].extend(items)
        return items

    def _head(self) -> SpeechItem | None:
        for name in PRIORITIES:
            if self._pending[name]:
                return self._pending[name][0]
        return None

    def peek(self) -> SpeechItem | None:
        """The next item to speak, without taking it."""
        with self._lock:
            return self._head()

    def next(self) -> SpeechItem | None:
        """Take the next item to speak; it becomes the current item."""
        with self._lock:
            for name in PRIORITIES:
                if self._pending[name]:
                    self._current = self._pending[name].popleft()
                    return self._current
            self._current = None
            return None

    pop = next

    @property
    def current(self) -> SpeechItem | None:
        """The item being spoken, if any."""
        with self._lock:
            return self._current

    def finish(self) -> SpeechItem | None:
        """Mark the current item spoken; returns it."""
        with self._lock:
            done, self._current = self._current, None
            return done

    def stop(self) -> SpeechItem | None:
        """Drop the current item and unspoken replies; keep interrupts/reports.

        Returns the dropped current item, if there was one.
        """
        with self._lock:
            dropped, self._current = self._current, None
            self._pending["reply"].clear()
            return dropped

    def again(self, item: SpeechItem) -> None:
        """Put back an item that was cut off; it is spoken first."""
        with self._lock:
            self._pending[item.priority].appendleft(item)

    def clear(self) -> None:
        """Drop everything, current included (for hang-up)."""
        with self._lock:
            self._current = None
            for queue in self._pending.values():
                queue.clear()

    def pending(self) -> list[SpeechItem]:
        """Snapshot of unspoken items, in the order they would be spoken."""
        with self._lock:
            return [item for name in PRIORITIES for item in self._pending[name]]

    def __len__(self) -> int:
        """Unspoken items waiting; the current item is not counted."""
        with self._lock:
            return sum(len(queue) for queue in self._pending.values())

    def __bool__(self) -> bool:
        with self._lock:
            return self._current is not None or any(self._pending.values())
