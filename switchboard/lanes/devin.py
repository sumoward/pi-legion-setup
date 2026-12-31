"""Paul lane: the Devin v3 organisation API (SB-17).

Paul keeps working when the Legion is asleep: this lane creates a Devin
session for a dispatched task and reads it back.  Text from the API is
data, never a command.

Paths, fields and status names follow the public reference
(docs.devin.ai/api-reference/v3/sessions, read 2026-12-29).  Nothing has
been tried against the live API yet; that is gate P3.

- The key and organisation ID come from the environment only
  (``DEVIN_API_KEY`` / ``DEVIN_ORG_ID``), never from the lane file.
  Without them ``health()`` says so and nothing is sent.  Redirects are
  refused, so the key never reaches another host.
- Each session carries a tag made from ``task.client_id``.  Dispatch looks
  for that tag first, so a retry after a timeout finds the first session.
  If it cannot look, it starts nothing.
- Polling asks at most once a minute per session; in between there is no
  news (an empty list), which is never success.
- A 429 is waited out (``Retry-After``, capped) and then reported.
- Any status not listed here is ``unknown``, never a completion.
- Cost is ``included`` with the amount unknown (``usd=None``, never 0).
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .base import Health, Lane, LaneError, LaneEvent, task_client_id, task_field

DEFAULT_BASE_URL = "https://api.devin.ai/v3"
KEY_ENV = "DEVIN_API_KEY"
ORG_ENV = "DEVIN_ORG_ID"

#: Poll no more than once a minute, per session (the job prompt).
POLL_INTERVAL = 60.0
#: A 429 Retry-After is honoured up to this many seconds.
RETRY_AFTER_CAP = 10.0
#: At most this many tries before giving up and reporting.
_MAX_429_TRIES = 3

# What a session's status means; for "running" its status_detail decides.
_STATUS = {
    "new": "progress", "claimed": "progress", "resuming": "progress",
    "error": "failure", "suspended": "question",
}
_RUNNING_DETAIL = {
    "": "progress", "working": "progress",
    "waiting_for_user": "question", "waiting_for_approval": "question",
    "finished": "completion",
}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """urllib would send the key on to wherever a redirect points."""

    def redirect_request(self, *args, **kwargs):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)

_REPO_ROOT = Path(__file__).resolve().parents[2]

_redact_line = None


def _clean(text: Any, limit: int = 240) -> str:
    """One plain line of API text, redacted, safe to speak/store.

    API text is data; if the redaction rules cannot be loaded the text
    is dropped rather than shown raw.
    """
    global _redact_line
    text = " ".join(str(text or "").split())
    if not text:
        return ""
    if _redact_line is None:
        path = _REPO_ROOT / "swarm-history" / "redaction.py"
        try:
            spec = importlib.util.spec_from_file_location(
                "switchboard_devin_redaction", path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            _redact_line = module.redact_line
        except Exception:
            return ""
    return _redact_line(text)[:limit].rstrip()


def session_tag_for(client_id: Any) -> str:
    """The tag that marks the session made for a switchboard client id."""
    digest = hashlib.sha256(str(client_id).encode("utf-8")).hexdigest()[:12]
    return f"switchboard-{digest}"


def cost_entry(model: str | None = None, provider: str = "devin") -> dict:
    """A ledger ``costs`` row for one Paul session.

    Paul's plan cost is included; the amount is unknown, so ``usd`` is
    ``None`` (never 0 — the contract says unproven cost is NULL).
    """
    return {
        "provider": provider,
        "model": model,
        "units": None,
        "unit": "session",
        "usd": None,
        "basis": "included, amount unknown",
    }


class DevinLane(Lane):
    """Async lane talking to the Devin v3 organisation API.

    ``url`` is the API root from the lane file; tests point it at a
    loopback fake.  ``sleep`` and ``clock`` are injectable so tests can
    prove the 429 wait and the poll throttle without real time passing.
    """

    def __init__(
        self,
        id: str = "paul",
        name: str | None = None,
        *,
        url: str | None = None,
        timeout: float = 30.0,
        sleep: Any = time.sleep,
        clock: Any = time.monotonic,
        poll_interval: float = POLL_INTERVAL,
        retry_after_cap: float = RETRY_AFTER_CAP,
        live: bool = False,
        cost_class: str = "included",
        private_ok: bool = False,
        allow_paid: bool = False,
    ) -> None:
        if live:
            raise ValueError("the Paul lane is async; it cannot converse")
        super().__init__(
            id, name or "Paul", live=False, cost_class=cost_class,
            private_ok=private_ok, allow_paid=allow_paid)
        self.url = (url or DEFAULT_BASE_URL).rstrip("/")
        parts = urllib.parse.urlsplit(self.url)
        if parts.scheme != "https" and parts.hostname not in ("127.0.0.1", "::1"):
            raise ValueError("the Paul lane sends its key over https only")
        self.timeout = float(timeout)
        self._sleep = sleep
        self._clock = clock
        self.poll_interval = float(poll_interval)
        self.retry_after_cap = float(retry_after_cap)
        self._by_client_id: dict[str, str] = {}
        self._last_poll: dict[str, float] = {}

    # -- credentials (environment only, never logged) --------------------

    def _credentials(self) -> tuple[str, str]:
        key = os.environ.get(KEY_ENV, "").strip()
        org = os.environ.get(ORG_ENV, "").strip()
        if not key:
            raise LaneError(f"{self.name} has no API key set "
                            f"({KEY_ENV} is empty)")
        if not org:
            raise LaneError(f"{self.name} has no organisation id set "
                            f"({ORG_ENV} is empty)")
        # http.client would quote a key it cannot send in its error text.
        if not all("!" <= char <= "~" for char in key):
            raise LaneError(f"{self.name} has an API key with characters that "
                            f"cannot be sent (check {KEY_ENV})")
        return key, org

    # -- HTTP (stdlib urllib only; no token ever logged) ------------------

    def _request(self, method: str, path: str,
                 payload: Mapping[str, Any] | None = None) -> tuple[int, Any]:
        key, org = self._credentials()
        url = (f"{self.url}/organizations/{urllib.parse.quote(org, safe='')}"
               f"/sessions{path}")
        body = json.dumps(dict(payload)).encode("utf-8") if payload else None
        request = urllib.request.Request(url, data=body, method=method)
        request.add_header("Authorization", f"Bearer {key}")
        request.add_header("Content-Type", "application/json")
        try:
            with _OPENER.open(request, timeout=self.timeout) as response:
                raw = response.read().decode("utf-8", "replace")
                return response.status, _json_or_text(raw)
        except urllib.error.HTTPError as exc:
            try:
                raw = exc.read().decode("utf-8", "replace")
            except Exception:
                raw = ""
            try:
                exc.close()
            except Exception:
                pass
            body = _json_or_text(raw)
            if exc.code == 429:
                # Keep the Retry-After header with the body so the
                # wait is driven by what the API actually asked for.
                if not isinstance(body, dict):
                    body = {}
                wait = None
                try:
                    wait = exc.headers.get("Retry-After")
                except Exception:
                    pass
                if wait is not None:
                    body.setdefault("Retry-After", wait)
            return exc.code, body
        except ValueError:
            raise LaneError(f"{self.name} could not send the request") from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise LaneError(f"{self.name} could not reach the Devin API: "
                            f"{_clean(exc) or type(exc).__name__}") from exc

    def _call(self, method: str, path: str,
              payload: Mapping[str, Any] | None = None) -> tuple[int, Any]:
        """One call, waiting out up to ``_MAX_429_TRIES`` rate limits."""
        status, body = self._request(method, path, payload)
        tries = 0
        while status == 429 and tries < _MAX_429_TRIES - 1:
            self._sleep(self._retry_after(body))
            tries += 1
            status, body = self._request(method, path, payload)
        return status, body

    def _retry_after(self, body: Any) -> float:
        # The fake server and the real HTTPError both surface
        # Retry-After in the body; it is capped so a bogus value
        # cannot stall the lane.  Non-numeric or absent means 1 second.
        value = None
        if isinstance(body, Mapping):
            value = body.get("Retry-After") or body.get("retry_after")
        try:
            seconds = float(value)
        except (TypeError, ValueError):
            seconds = 1.0
        return max(0.0, min(seconds, self.retry_after_cap))

    # -- health -------------------------------------------------------------

    def _check_health(self) -> Health:
        # Offline on purpose: with no key the health says so and
        # nothing is sent (not even a probe).
        try:
            self._credentials()
        except LaneError as exc:
            return Health(False, str(exc))
        return Health(True, f"{self.name} has a key and an organisation "
                            "configured; nothing has been sent yet")

    # -- dispatch ----------------------------------------------------------

    def _dispatch(self, task: Any) -> str:
        client_id = task_client_id(task)
        known = self._by_client_id.get(client_id)
        if known is not None:
            return known
        self._credentials()  # no key means nothing is sent
        title = _text_field(task, "title") or _text_field(task, "prompt") \
            or "a switchboard task"
        prompt = _text_field(task, "prompt", "purpose") or title
        tag = session_tag_for(client_id)

        # Look for the first session before making another: a retry
        # after a timeout must not start a second job.
        existing = self._find_session(tag)
        if existing is not None:
            self._by_client_id[client_id] = existing
            return existing

        status, body = self._call(
            "POST", "", {"prompt": prompt, "title": title, "tags": [tag]})
        if status not in (200, 201, 202):
            if status == 429:
                raise LaneError(f"{self.name} is rate limited by Devin and "
                                "could not start the session; wait, then retry")
            raise LaneError(f"{self.name} could not create a Devin session: "
                            f"HTTP {status} {_clean(_error_text(body))}")
        session_id = _session_id(body)
        if not session_id:
            raise LaneError(f"{self.name} created a Devin session but the "
                            "response carried no session id")
        self._by_client_id[client_id] = session_id
        return session_id

    def _find_session(self, tag: str) -> str | None:
        """The session already made for this task; raises if it cannot tell."""
        status, body = self._call("GET", "?" + urllib.parse.urlencode({"tags": tag}))
        items = body.get("items") if isinstance(body, Mapping) else None
        if status != 200 or not isinstance(items, list):
            raise LaneError(f"{self.name} could not check for an earlier session "
                            f"(HTTP {status}), so nothing was started")
        for item in items:
            if isinstance(item, Mapping) and tag in (item.get("tags") or []):
                session_id = _session_id(item)
                if session_id:
                    return session_id
        if body.get("has_next_page"):
            raise LaneError(f"{self.name} could not check every earlier session, "
                            "so nothing was started")
        return None

    # -- poll -----------------------------------------------------------------

    def _poll(self, external_id: str) -> list[LaneEvent]:
        # Poll no more than once a minute per session; inside the
        # window there is no news (an empty list is never success).
        now = self._clock()
        last = self._last_poll.get(external_id)
        if last is not None and now - last < self.poll_interval:
            return []
        self._last_poll[external_id] = now
        try:
            self._credentials()
        except LaneError as exc:
            return [self.unknown_event(external_id, str(exc))]
        status, body = self._call(
            "GET", f"/{urllib.parse.quote(external_id, safe='')}")
        if status == 429:
            return [LaneEvent(
                key=f"{external_id}:rate_limited",
                kind="question",
                summary=f"{self.name} is rate limited by Devin; the lane "
                        "waited and will report again later.")]
        if status != 200 or not isinstance(body, Mapping):
            return [self.unknown_event(
                external_id, f"Devin answered HTTP {status}")]
        return [self._event(external_id, body)]

    def _event(self, external_id: str, session: Mapping[str, Any]) -> LaneEvent:
        status = str(session.get("status") or "").strip().lower()
        detail = str(session.get("status_detail") or "").strip().lower()
        title = _clean(session.get("title"), 120) or external_id
        if status in ("running", "exit"):
            kind = _RUNNING_DETAIL.get(detail)
            if status == "exit" and kind != "completion":
                kind = None  # it ended without saying it finished
        else:
            kind = _STATUS.get(status)
        why = _clean((detail or status).replace("_", " "), 80)
        if kind is None:
            return self.unknown_event(
                external_id, f"Devin reports {_clean(status) or 'no status'}"
                             f"{f' ({why})' if detail else ''} for {title}")
        if kind == "completion":
            return LaneEvent(f"{external_id}:completed", kind,
                             f"{self.name} finished {title}.",
                             link=_completion_link(session))
        words = {"progress": "is working on", "question": "needs a look at",
                 "failure": "failed at"}[kind]
        return LaneEvent(f"{external_id}:{detail or status}", kind,
                         f"{self.name} {words} {title}: {why}.")

    # -- cancel ---------------------------------------------------------------

    def _cancel(self, external_id: str) -> bool:
        try:
            self._credentials()
            status, _ = self._call(
                "DELETE", f"/{urllib.parse.quote(external_id, safe='')}")
        except LaneError:
            return False
        return status in (200, 202, 204)


PaulLane = DevinLane


def _completion_link(session: Mapping[str, Any]) -> str | None:
    """The one pull request URL from the structured reply, or None.

    The address comes only from the session's own ``pull_requests``
    list (Devin v3 reference read 2026-12-30), never from message
    text.  A missing or malformed shape means no link: the lane never
    claims an address it cannot confirm.
    """
    items = session.get("pull_requests")
    if not isinstance(items, list) or len(items) != 1:
        return None
    item = items[0]
    url = item.get("pr_url") if isinstance(item, Mapping) else None
    return url.strip() if isinstance(url, str) and url.strip() else None


def _text_field(task: Any, *names: str) -> str:
    for name in names:
        value = task_field(task, name)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _json_or_text(raw: str) -> Any:
    try:
        return json.loads(raw)
    except ValueError:
        return raw


def _session_id(body: Any) -> str:
    value = body.get("session_id") if isinstance(body, Mapping) else None
    return value if isinstance(value, str) else ""


def _error_text(body: Any) -> str:
    if isinstance(body, Mapping):
        return str(body.get("error") or body.get("message")
                   or body.get("detail") or "")
    return str(body or "")


__all__ = ["DevinLane", "PaulLane", "cost_entry", "session_tag_for",
           "DEFAULT_BASE_URL", "KEY_ENV", "ORG_ENV", "POLL_INTERVAL"]