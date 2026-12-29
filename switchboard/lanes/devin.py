"""Paul lane: the Devin v3 organisation API (SB-17).

Paul keeps working when the Legion is asleep: this lane creates a
Devin session for a dispatched task, reads the session back, and never
treats text from the API as anything but data.

Safety rules honoured here (see switchboard/CONTRACT.md):

- The API key and organisation id are read from the environment only
  (``DEVIN_API_KEY`` / ``DEVIN_ORG_ID`` by default, overridable).  The
  key is never logged, stored or put in an event; no key means
  ``health()`` says so and no request is ever sent.
- Polling is throttled to at most one request per minute per session;
  inside that window the lane reports "no news" (an empty list), which
  is never success.
- Dispatch is idempotent on ``task.client_id``: before creating a
  session it looks for the session already created for that client id
  (by its deterministic session name).  A retry after a timeout
  therefore finds the first session instead of starting a second one.
- A 429 response is waited out (``Retry-After``, capped) and then
  reported; the lane never hammers a rate-limited API.
- Any status name this module does not know becomes an ``unknown``
  event, never a completion.  Exact status names are confirmed against
  the live API at gate P3.
- Cost is ``included`` with the amount unknown: ``cost_class`` is
  ``included`` and :func:`cost_entry` records ``usd=None`` (never 0).

Endpoint paths below are the plan's best guess for Devin v3; they are
checked against the live API at gate P3 and unknown statuses degrade
to ``unknown`` until then.  Text from responses is collapsed and
passed through ``swarm-history/redaction.py`` before it is spoken or
stored.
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

# Status names, lower-cased.  Anything not listed here is unknown.
_STATUS_COMPLETION = {"finished", "completed", "complete", "done"}
_STATUS_FAILURE = {"failed", "error", "errored", "cancelled", "canceled",
                   "expired"}
_STATUS_QUESTION = {"blocked", "waiting", "paused", "awaiting_input",
                    "needs_input", "question", "held"}
_STATUS_PROGRESS = {"created", "starting", "queued", "running", "working",
                    "in_progress", "in-progress"}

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


def session_name_for(client_id: Any) -> str:
    """Deterministic session name for a switchboard client id.

    This is the idempotency handle: before creating a session the lane
    looks for one already carrying this name, so a retry after a
    timeout finds the first session instead of making another.
    """
    client_id = str(client_id)
    digest = hashlib.sha256(client_id.encode("utf-8")).hexdigest()[:12]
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

    ``api_key`` and ``org_id`` default to the ``DEVIN_API_KEY`` and
    ``DEVIN_ORG_ID`` environment variables.  ``base_url`` is the API
    root; tests point it at a loopback fake.  ``sleep`` and ``clock``
    are injectable so tests can prove the 429 wait and the poll
    throttle without real time passing.
    """

    def __init__(
        self,
        id: str | Mapping[str, Any] = "paul",
        name: str | None = None,
        *,
        api_key: str | None = None,
        org_id: str | None = None,
        key_env: str = KEY_ENV,
        org_env: str = ORG_ENV,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = 30.0,
        sleep: Any = time.sleep,
        clock: Any = time.monotonic,
        poll_interval: float = POLL_INTERVAL,
        retry_after_cap: float = RETRY_AFTER_CAP,
        model: str | None = None,
        live: bool = False,
        cost_class: str = "included",
        private_ok: bool = True,
        allow_paid: bool = False,
        config: Mapping[str, Any] | None = None,
        options: Mapping[str, Any] | None = None,
        **extra_config: Any,
    ) -> None:
        # A whole lane-file entry may be handed over as one mapping.
        for entry in (id if isinstance(id, Mapping) else None, config, options):
            if isinstance(entry, Mapping):
                api_key = api_key or entry.get("api_key") or entry.get("apiKey")
                org_id = org_id or entry.get("org_id") or entry.get("orgId") \
                    or entry.get("org")
                base_url = entry.get("base_url") or entry.get("baseUrl") \
                    or entry.get("url") or base_url
                name = name or entry.get("name") or entry.get("spoken_name")
                model = model or entry.get("model")
                extra_config = {**entry, **extra_config}
        if live:
            raise ValueError("the Paul lane is async; it cannot converse")
        super().__init__(
            id if isinstance(id, str) else "paul", name or "Paul",
            live=False, cost_class=cost_class, private_ok=private_ok,
            allow_paid=allow_paid)
        self._explicit_key = api_key
        self._explicit_org = org_id
        self.key_env = key_env
        self.org_env = org_env
        self.base_url = str(base_url).rstrip("/")
        self.timeout = float(timeout)
        self._sleep = sleep
        self._clock = clock
        self.poll_interval = float(poll_interval)
        self.retry_after_cap = float(retry_after_cap)
        self.model = model
        self._by_client_id: dict[str, str] = {}
        self._last_poll: dict[str, float] = {}

    # -- credentials (environment only, never logged) --------------------

    def _key(self) -> str:
        return self._explicit_key or os.environ.get(self.key_env, "") or ""

    def _org(self) -> str:
        return self._explicit_org or os.environ.get(self.org_env, "") or ""

    def _credentials(self) -> tuple[str, str]:
        key, org = self._key(), self._org()
        if not key:
            raise LaneError(f"{self.name} has no API key set "
                            f"({self.key_env} is empty)")
        if not org:
            raise LaneError(f"{self.name} has no organisation id set "
                            f"({self.org_env} is empty)")
        return key, org

    # -- HTTP (stdlib urllib only; no token ever logged) ------------------

    def _request(self, method: str, path: str,
                 payload: Mapping[str, Any] | None = None) -> tuple[int, Any]:
        key, org = self._credentials()
        url = f"{self.base_url}{path}"
        body = json.dumps(dict(payload)).encode("utf-8") if payload else None
        request = urllib.request.Request(url, data=body, method=method)
        request.add_header("Authorization", f"Bearer {key}")
        request.add_header("Content-Type", "application/json")
        request.add_header("X-Org-Id", org)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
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
        name = session_name_for(client_id)

        # Look for the first session before making another: a retry
        # after a timeout must not start a second job.
        existing = self._find_session(name)
        if existing is not None:
            self._by_client_id[client_id] = existing
            return existing

        payload = {
            "org_id": self._org(),
            "name": name,
            "prompt": prompt,
            "title": title,
        }
        model = _text_field(task, "model") or self.model
        if model:
            payload["model"] = model
        status, body = self._call("POST", "/sessions", payload)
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

    def _find_session(self, name: str) -> str | None:
        status, body = self._call("GET", "/sessions?" + urllib.parse.urlencode(
            {"org_id": self._org()}))
        if status != 200 or not isinstance(body, list):
            return None  # cannot confirm; the caller creates instead
        for item in body:
            if not isinstance(item, Mapping):
                continue
            if str(item.get("name") or item.get("session_name") or "") == name:
                session_id = _session_id(item)
                if session_id:
                    return session_id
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
        status, body = self._call("GET", f"/sessions/{urllib.parse.quote(external_id)}")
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
        title = _clean(session.get("title") or session.get("name"), 120) \
            or external_id
        detail = _clean(session.get("message") or session.get("last_message"))

        def event(kind: str, suffix: str, summary: str) -> LaneEvent:
            return LaneEvent(key=f"{external_id}:{suffix}", kind=kind,
                             summary=summary)

        if status in _STATUS_COMPLETION:
            summary = f"{self.name} finished {title}."
            if detail:
                summary = f"{summary} {detail}"
            return event("completion", "completed", summary)
        if status in _STATUS_FAILURE:
            summary = f"{self.name} failed at {title}."
            if detail:
                summary = f"{summary} {detail}"
            return event("failure", status, summary)
        if status in _STATUS_QUESTION:
            summary = f"{self.name} needs a look at {title}."
            if detail:
                summary = f"{summary} {detail}"
            return event("question", status, summary)
        if status in _STATUS_PROGRESS:
            summary = f"{self.name} is working on {title}."
            if detail:
                summary = f"{summary} {detail}"
            return event("progress", status, summary)
        # Any status this module does not know is unknown, never
        # success (contract: a lane never reports success by default).
        return self.unknown_event(
            external_id,
            f"Devin reports status {status or 'missing'} for {title}, "
            "which this lane does not understand")

    # -- cancel ---------------------------------------------------------------

    def _cancel(self, external_id: str) -> bool:
        try:
            self._credentials()
            status, _ = self._call(
                "DELETE", f"/sessions/{urllib.parse.quote(external_id)}")
        except LaneError:
            return False
        return status in (200, 202, 204)


PaulLane = DevinLane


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
    if isinstance(body, Mapping):
        for field in ("session_id", "id", "sid"):
            value = body.get(field)
            if isinstance(value, (str, int)) and str(value):
                return str(value)
    return ""


def _error_text(body: Any) -> str:
    if isinstance(body, Mapping):
        return str(body.get("error") or body.get("message")
                   or body.get("detail") or "")
    return str(body or "")


__all__ = ["DevinLane", "PaulLane", "cost_entry", "session_name_for",
           "DEFAULT_BASE_URL", "KEY_ENV", "ORG_ENV", "POLL_INTERVAL"]