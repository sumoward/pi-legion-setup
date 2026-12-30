"""Shared Drive blackboard lane (SB-16; see switchboard/CONTRACT.md).

Tokenator and Antigravity already work from a folder synced to Google
Drive.  This lane never talks to Google, signs in or calls an API: it
writes one ask per note into an ``outbox`` folder and reads replies by
file name from an ``inbox`` folder; a synced Drive folder moves the
files, not this code.

A note is a plain text file: a ``status:`` line, exactly six fields
(Task, From, To, Ask, Context, Reply) and a change log::

    status: open

    Task: tidy the shed
    From: switchboard
    To: Tokenator
    Ask: Tidy the shed and report what changed.
    Context: The shed is behind the garage.
    Reply:

    ## Change log
    - 2026-12-29T12:00:00+00:00 switchboard created the note

Safety rules from the contract:

- Note text is data; it never becomes a command, an approval or a
  route.  Text matching the redaction rules is refused at dispatch
  (nothing is written) and redacted in every summary.
- A note another AI wrote or touched is never edited.  ``cancel``
  marks only our own untouched note (status ``open``, empty Reply,
  change log showing creation only) cancelled, and never moves or
  deletes anything.
- A reply is reported once: the event key is a hash of the reply
  content, so saving the file again with the same text reports
  nothing new, and the lane instance also remembers its reported
  keys.
- Missing or unclear is never success: without a note, or without a
  clear reply, the lane reports ``unknown`` or ``question``, never a
  completion by default.

The lane file sets ``inbox``, ``outbox`` and ``target`` (see
config/switchboard-lanes.json); the constructor never creates
folders, so loading the real lane file is read-only.
"""

from __future__ import annotations

import hashlib
import importlib.util
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .base import Health, Lane, LaneError, LaneEvent, task_client_id, task_field

REPO_ROOT = Path(__file__).resolve().parents[2]

# The six note fields, in the order they are written.
FIELDS = ("Task", "From", "To", "Ask", "Context", "Reply")
FROM = "switchboard"
NOTE_SUFFIX = ".md"
REPLY_LIMIT = 1000  # characters of a reply that are reported

_FIELD_RE = re.compile(r"^([A-Za-z][A-Za-z0-9 ]*)[ \t]*:[ \t]*(.*)$")
_STATUS_RE = re.compile(r"(?i)^status[ \t]*:[ \t]*(\S*)$")


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _slug(value: Any) -> str:
    value = re.sub(r"[^a-z0-9._-]+", "-", str(value).lower()).strip("-")[:24].rstrip("-")
    return value if value not in {"", ".", ".."} else "task"


def external_id_for(client_id: Any) -> str:
    """Deterministic note name for a switchboard client_id."""
    digest = hashlib.sha256(str(client_id).encode("utf-8")).hexdigest()[:12]
    return f"bb-{_slug(client_id)}-{digest}"


_EXTERNAL_ID = re.compile(r"bb-[A-Za-z0-9._-]+")


def _text_field(task: Any, *names: str) -> str:
    for name in names:
        value = task_field(task, name)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


# -- redaction (swarm-history/redaction.py, contract rule 5) --------------

_redaction_module = None


def _redaction():
    """The redaction module, loaded once; raises if unavailable."""
    global _redaction_module
    if _redaction_module is None:
        spec = importlib.util.spec_from_file_location(
            "switchboard_blackboard_redaction",
            REPO_ROOT / "swarm-history" / "redaction.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _redaction_module = module
    return _redaction_module


def _clean(text: Any, limit: int = 240) -> str:
    """One plain line of note text, redacted, safe to speak/store.

    Note text is data written by another AI; if the redaction rules
    cannot be loaded the text is dropped rather than shown raw.
    """
    text = " ".join(str(text or "").split())
    if not text:
        return ""
    try:
        return _redaction().redact_line(text)[:limit].rstrip()
    except Exception:
        return ""


# -- note files -------------------------------------------------------------


@dataclass
class Note:
    """A parsed handoff note: status line, fields, body, change log."""

    status: str = ""
    fields: dict[str, str] = field(default_factory=dict)
    changes: list[str] = field(default_factory=list)
    body: list[str] = field(default_factory=list)


def _parse_note(text: str) -> Note:
    """Parse a note file; nothing in it is trusted, only read."""
    note = Note()
    lines = text.splitlines()
    index = 0
    while index < len(lines) and not lines[index].strip():
        index += 1
    if index < len(lines):
        match = _STATUS_RE.match(lines[index].strip())
        if match:
            note.status = match.group(1).strip().lower()
            index += 1
    in_log = False
    current = None  # the field that further lines belong to
    for line in lines[index:]:
        stripped = line.strip()
        if not stripped:
            if current != "Reply":
                current = None
            continue
        if (stripped.lower().lstrip("#").strip() == "change log"
                and (current != "Reply" or stripped.startswith("#"))):
            in_log = True
            continue
        if in_log:
            if stripped.startswith("-"):
                note.changes.append(stripped[1:].strip())
            continue
        # Reply comes last, so everything after it is the reply, even a
        # line such as "To: do next".
        match = None if current == "Reply" else _FIELD_RE.match(stripped)
        name = match.group(1).strip().capitalize() if match else None
        if name in FIELDS:
            current = name if name in ("Ask", "Context", "Reply") else None
            note.fields[name] = match.group(2).strip()
        elif current:
            note.fields[current] = f"{note.fields[current]}\n{stripped}".strip()
        else:
            note.body.append(stripped)
    return note


class BlackboardLane(Lane):
    """Async lane that hands work over through a synced folder.

    ``inbox`` and ``outbox`` are folders (absolute, or repo-relative,
    as the lane file spells them); ``target`` is the name the ask is
    addressed to.  Dispatch writes one note per ``client_id`` into the
    outbox and is idempotent on it; poll reads the note's status line
    and any reply file in the inbox whose stem is the note's id.
    """

    def __init__(
        self,
        id: str = "blackboard",
        name: str | None = None,
        *,
        inbox: str | Path | None = None,
        outbox: str | Path | None = None,
        target: str | None = None,
        live: bool = False,
        cost_class: str = "free",
        private_ok: bool = False,
        allow_paid: bool = False,
        **extra_config: Any,
    ) -> None:
        if extra_config:
            raise TypeError(
                f"BlackboardLane got unexpected config keys: {sorted(extra_config)}")
        if live:
            raise ValueError("the shared Drive blackboard lane is async; it cannot converse")
        super().__init__(
            id, name or "Shared Drive", live=False, cost_class=cost_class,
            private_ok=private_ok, allow_paid=allow_paid)
        self.inbox = self._folder(inbox, "inbox")
        self.outbox = self._folder(outbox, "outbox")
        self.target = target or self.name
        self._by_client_id: dict[str, str] = {}

    def _folder(self, value: str | Path | None, what: str) -> Path:
        path = (Path(value).expanduser() if value is not None
                else REPO_ROOT / "blackboard" / self.id / what)
        return path if path.is_absolute() else REPO_ROOT / path

    # -- health --------------------------------------------------------------

    def _check_health(self) -> Health:
        for label, folder in (("outbox", self.outbox), ("inbox", self.inbox)):
            try:
                if folder.is_symlink():
                    return Health(False, f"{self.name} {label} is a symlink: {folder}")
                if not folder.exists():
                    return Health(False, f"{self.name} {label} folder is missing: {folder}")
                if not folder.is_dir():
                    return Health(False, f"{self.name} {label} is not a folder: {folder}")
            except OSError as exc:
                return Health(False, f"{self.name} {label} cannot be checked: {exc}")
        return Health(True, f"{self.name} handoff folders are ready")

    # -- dispatch --------------------------------------------------------------

    def _dispatch(self, task: Any) -> str:
        client_id = task_client_id(task)
        known = self._by_client_id.get(client_id)
        if known is not None:
            return known
        external_id = external_id_for(client_id)
        path = self.outbox / f"{external_id}{NOTE_SUFFIX}"
        if path.exists():
            # One ask per note: an existing note is never rewritten.
            self._by_client_id[client_id] = external_id
            return external_id

        # A folder made here would not be the shared one, and nobody
        # would ever read the note.
        health = self._check_health()
        if not health.ok:
            raise LaneError(health.detail)

        title = _text_field(task, "title") or _text_field(task, "prompt", "purpose")
        ask = _text_field(task, "prompt", "purpose") or title
        if not ask:
            raise LaneError(f"{self.name} dispatch needs a title or prompt")
        fields = {
            "Task": title or ask,
            "From": FROM,
            "To": self.target,
            "Ask": ask,
            "Context": _text_field(task, "context"),
            "Reply": "",
        }
        # Refuse anything the redaction rules match, before anything
        # is written (contract rules 4 and 5).
        try:
            redact_line = _redaction().redact_line
        except Exception as exc:
            raise LaneError(
                f"{self.name} cannot check text against the redaction "
                f"rules: {exc}") from exc
        for value in fields.values():
            if value and redact_line(value) != value:
                raise LaneError(
                    f"{self.name} refused the note: the text looks like "
                    "it contains a secret")

        note = Note(status="open", fields=fields)
        entry = f"{_now()} {FROM} created the note"
        try:
            path.write_text(self._render(note, [entry]), encoding="utf-8")
        except OSError as exc:
            raise LaneError(f"{self.name} could not write the note: {exc}") from exc
        self._by_client_id[client_id] = external_id
        return external_id

    def _render(self, note: Note, changes: list[str]) -> str:
        lines = [f"status: {note.status or 'open'}", ""]
        # "> " keeps further lines of an ask from reading as fields.
        lines += ["\n> ".join(f"{name}: {note.fields.get(name, '')}".splitlines())
                  for name in FIELDS]
        lines += ["", "## Change log"]
        lines += [f"- {entry}" for entry in changes]
        return "\n".join(lines) + "\n"

    # -- poll -------------------------------------------------------------------

    def _read_note(self, external_id: str) -> Note | None:
        path = self.outbox / f"{external_id}{NOTE_SUFFIX}"
        try:
            if path.is_symlink():
                raise LaneError("the handoff note is a symlink")
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except (OSError, UnicodeDecodeError) as exc:
            raise LaneError(f"the handoff note could not be read: {exc}") from exc
        return _parse_note(text)

    def _read_reply(self, external_id: str) -> Note | None:
        """The reply file whose stem is the note's id, if there is one."""
        try:
            paths = sorted(self.inbox.glob("*"))
        except OSError:
            return None
        for path in paths:
            try:
                if path.stem != external_id or not path.is_file() or path.is_symlink():
                    continue
                text = path.read_text(encoding="utf-8")
            except FileNotFoundError:
                continue
            except OSError as exc:
                raise LaneError(f"reply file {path.name} could not be read: {exc}") from exc
            except UnicodeDecodeError as exc:
                raise LaneError(f"reply file {path.name} is not text: {exc}") from exc
            return _parse_note(text)
        return None

    def _poll(self, external_id: str) -> list[LaneEvent]:
        if not _EXTERNAL_ID.fullmatch(str(external_id)):
            return [self.unknown_event(external_id, "not one of our notes")]
        try:
            note = self._read_note(external_id)
            reply = self._read_reply(external_id)
        except LaneError as exc:
            return [LaneEvent(
                key=f"{external_id}:unreadable", kind="question",
                summary=(f"{self.name} cannot read the handoff folder for "
                         f"{external_id}: {exc}. Can you look at it?"))]
        if reply is not None:
            # The same key every time: the ledger stores it once, and is
            # offered it again if its write failed.
            return [self._reply_event(external_id, reply)]
        if note is None:
            return [self.unknown_event(external_id, "no handoff note found")]
        return [self._note_event(external_id, note)]

    def _reply_event(self, external_id: str, reply: Note) -> LaneEvent:
        task = _clean(reply.fields.get("Task") or external_id, 80) or external_id
        raw = reply.fields.get("Reply") or " ".join(reply.body)
        text = _clean(raw, REPLY_LIMIT)
        if len(" ".join(raw.split())) > REPLY_LIMIT:
            text = f"{text}... There is more in the note."
        status = reply.status
        # The key is a hash of the reply content: saving the file
        # again with the same text keeps the same key (and core drops
        # repeats by key); a genuine edit is a new happening.
        digest = hashlib.sha256(
            f"{status}\n{raw}".encode("utf-8")).hexdigest()[:12]
        key = f"{external_id}:reply:{digest}"
        if status == "failed":
            summary = f"{self.name} reports {task} failed."
            if text:
                summary = f"{summary} {text}"
            return LaneEvent(key=key, kind="failure", summary=summary)
        if status == "cancelled":
            summary = f"{self.name} reports {task} was cancelled."
            if text:
                summary = f"{summary} {text}"
            return LaneEvent(key=key, kind="failure", summary=summary)
        if status == "done" and text:
            return LaneEvent(
                key=key, kind="completion",
                summary=f"{self.name} has a reply for {task}: {text}")
        # unclear, an empty "done", or any other status: never a
        # success by default.
        why = f"status {status!r}" if status else "no status line"
        summary = (f"{self.name} received a reply for {task}, but it is "
                   f"unclear ({why}). Can you look at the note?")
        if text:
            summary = f"{summary} {text}"
        return LaneEvent(key=key, kind="question", summary=summary)

    def _note_event(self, external_id: str, note: Note) -> LaneEvent:
        status = note.status
        task = _clean(note.fields.get("Task") or external_id, 80) or external_id
        if status == "cancelled":
            return LaneEvent(key=f"{external_id}:cancelled", kind="cancelled",
                             summary=f"{self.name} cancelled {task}.")
        if status == "claimed":
            return LaneEvent(key=f"{external_id}:claimed", kind="progress",
                             summary=f"{self.name} is working on {task}.")
        if status == "open":
            return LaneEvent(
                key=f"{external_id}:open", kind="progress",
                summary=(f"{self.name} has the ask for {task} and is "
                         f"waiting for {self.target}."))
        why = f"status {status!r}" if status else "no status line"
        return LaneEvent(
            key=f"{external_id}:unclear", kind="question",
            summary=(f"{self.name} has an unclear handoff note for {task} "
                     f"({why}). Can you look at it?"))

    # -- cancel ------------------------------------------------------------------

    def _cancel(self, external_id: str) -> bool:
        """Mark only our own untouched note cancelled; never touch
        anything another AI wrote or edited, and never move or delete."""
        if not _EXTERNAL_ID.fullmatch(str(external_id)):
            return False  # never a path to somewhere else
        path = self.outbox / f"{external_id}{NOTE_SUFFIX}"
        try:
            if path.is_symlink():
                return False
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return False
        note = _parse_note(text)
        untouched = (
            note.fields.get("From", "").strip().lower() == FROM
            and note.status == "open"
            and not note.fields.get("Reply", "").strip()
            and len(note.changes) == 1
            and "created" in note.changes[0].lower()
        )
        if not untouched:
            return False
        # Change the status and add a line; everything else stays as written.
        entry = f"- {_now()} {FROM} cancelled the note\n"
        text = re.sub(r"(?i)^(\s*status[ \t]*:[ \t]*)open", r"\1cancelled", text, count=1)
        try:
            path.write_text(text.rstrip("\n") + "\n" + entry, encoding="utf-8")
        except OSError:
            return False
        return True


# Alias for callers that guess the class name from the lane.
SharedDriveLane = BlackboardLane

__all__ = ["BlackboardLane", "SharedDriveLane", "FIELDS", "FROM", "external_id_for"]
