"""Advice-only failover: which lane a failed job *would* have moved to.

Pure decision code, standard library only, no network, dispatches nothing.
The supervisor records the suggestion next to the failed attempt; the queue
still runs local jobs only.
"""

import json
import os
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

DEFAULT_CONFIG = Path(__file__).resolve().parents[1] / "config" / "cli-proxy.json"

# State-file skip rules (route-03). Only lane ids, reasons and timestamps are
# ever stored here: no provider, account, key or token names.
DEFAULT_COOLDOWN_MINUTES = 30
_UNSET = object()


def lane_state_path():
    """Path of the lane state file; PI_LOG_DIR overrides ~/pi-logs."""
    override = os.environ.get("PI_LOG_DIR")
    home = Path(override) if override else Path.home() / "pi-logs"
    return home / "lane-state.json"


def read_lane_state(path=None):
    """``{}`` when no file exists, the marks dict when clean, ``None`` when
    unreadable or damaged: the fail-closed signal that skips every
    non-local lane."""
    source = Path(path) if path else lane_state_path()
    try:
        raw = json.loads(source.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}  # no file yet: nothing is marked
    except (OSError, ValueError):
        return None
    return raw if isinstance(raw, dict) else None


def _write_state(path, state):
    """Atomic write: temp file in the same dir + os.replace, mode 600. A fresh
    folder is created 0700; an existing folder keeps its own permissions."""
    path = Path(path)
    existed = path.parent.exists()
    path.parent.mkdir(parents=True, exist_ok=True)
    if not existed:
        try:
            path.parent.chmod(0o700)
        except OSError:
            pass
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".lane-state-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(state, indent=2, sort_keys=True) + "\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    finally:
        try:
            os.unlink(tmp)  # already gone after a successful replace
        except FileNotFoundError:
            pass


def mark_lane(lane_id, reason, now, path=None, reset_at=None):
    """Mark a lane out_of_credit or rate_limited until reset/cleared. A
    damaged state file is never overwritten: raises ValueError, file kept."""
    source = Path(path) if path else lane_state_path()
    state = read_lane_state(source)
    if state is None:
        raise ValueError(f"lane state file {source} is damaged; refusing to rewrite it")
    entry = {"reason": reason, "markedAt": now.isoformat()}
    if reset_at is not None:
        entry["resetAt"] = reset_at.isoformat() if isinstance(reset_at, datetime) else str(reset_at)
    state[str(lane_id)] = entry
    _write_state(source, state)


def clear_lane(lane_id, path=None):
    """Drop a mark after a success; the lane is usable again. A damaged state
    file is never overwritten: raises ValueError, file kept."""
    source = Path(path) if path else lane_state_path()
    state = read_lane_state(source)
    if state is None:
        raise ValueError(f"lane state file {source} is damaged; refusing to rewrite it")
    state.pop(str(lane_id), None)
    _write_state(source, state)


def _moment(value):
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    return None


def _reached(now, moment):
    """True when now has reached moment; mixed naive/aware clocks stay False."""
    try:
        return now >= moment
    except TypeError:
        return False  # fail closed: keep the lane skipped


def lane_status(lane_id, now, state, settings):
    """``available``, ``skipped:<reason>`` or ``unknown``. Local lanes never
    run out; a damaged state file or malformed entry is ``unknown``, never
    ``available``."""
    lanes = settings.get("lanes") if isinstance(settings, dict) else None
    lanes = lanes if isinstance(lanes, dict) else {}
    lane = lanes.get(lane_id)
    if isinstance(lane, dict) and lane.get("costClass") == "local":
        return "available"
    if state is None:
        return "unknown"  # unreadable/damaged file: credit unknown, not free
    mark = state.get(lane_id) if isinstance(state, dict) else None
    if mark is None:
        return "available"
    if not isinstance(mark, dict):
        return "unknown"
    reason = mark.get("reason")
    if reason == "out_of_credit":
        reset = _moment(mark.get("resetAt"))
        if mark.get("resetAt") is not None and reset is None:
            return "unknown"  # reset time present but unreadable
        if reset is not None and _reached(now, reset):
            return "available"
        return "skipped:out_of_credit"  # no reset time: until a person clears it
    if reason == "rate_limited":
        marked = _moment(mark.get("markedAt"))
        if marked is None:
            return "unknown"  # markedAt unreadable: malformed entry
        failover = settings.get("failover")
        minutes = (failover or {}).get("rateLimitCooldownMinutes") if isinstance(failover, dict) else None
        if not isinstance(minutes, int) or isinstance(minutes, bool) or minutes < 0:
            minutes = DEFAULT_COOLDOWN_MINUTES
        if marked is not None and _reached(now, marked + timedelta(minutes=minutes)):
            return "available"
        return "skipped:rate_limited"
    return "unknown"


def lane_skip(lane_id, now, state, settings):
    """True when the lane must be skipped right now."""
    return lane_status(lane_id, now, state, settings) != "available"

# Supervisor failure reason -> failover reason name. Anything not mapped
# here never moves the job.
REASONS = {
    "deterministic_test_failure": "verification_failed",
    "role_verdict_failed": "judge_rejected",
    "backend_overloaded": "rate_limited",
    "profile_unavailable": "unavailable",
    "transient_transport": "unavailable",
}


def load_settings(path=None):
    """Lanes, rules and failover settings as loaded from the config file."""
    source = Path(path) if path else DEFAULT_CONFIG
    raw = json.loads(source.read_text(encoding="utf-8"))
    lanes = {str(lane["id"]): lane for lane in raw.get("lanes") or []
             if isinstance(lane, dict) and lane.get("id")}
    return {"lanes": lanes, "rules": raw.get("rules") or {},
            "failover": raw.get("failover") or {}}


def suggest_lane(job, reason, attempts, settings, lane_state=_UNSET, now=None):
    """Return ``(lane_id, plain_reason, ready)``; ``lane_id`` is None when the
    job should stay put. ``ready`` is True only when the attempt count has
    reached failover.moveAfterFailures; below the threshold the would-be lane
    is still worked out, with the count named in the reason. Never raises for
    bad input shapes: bad input means no move, because a suggestion must not
    invent permission to leave.

    ``lane_state`` (a read_lane_state() result, ``None`` when damaged) and
    ``now`` are optional; when lane_state is given, marked lanes drop out of
    the usable set. Default behaviour is unchanged without it."""
    job = job if isinstance(job, dict) else {}
    settings = settings if isinstance(settings, dict) else {}
    attempts = [row for row in (attempts or []) if isinstance(row, dict)]
    failover = settings.get("failover")
    failover = failover if isinstance(failover, dict) else {}
    lanes = settings.get("lanes")
    lanes = lanes if isinstance(lanes, dict) else {}
    rules = settings.get("rules")
    rules = rules if isinstance(rules, dict) else {}

    threshold = failover.get("moveAfterFailures", 1)
    if isinstance(threshold, bool) or not isinstance(threshold, int) or threshold < 1:
        threshold = 1
    ready = len(attempts) >= threshold

    moved = REASONS.get(reason) if isinstance(reason, str) else None
    if moved is None:
        return None, f"no failover move mapped for reason {reason!r}", ready
    move_on = failover.get("moveOn")
    if not isinstance(move_on, list) or moved not in move_on:
        return None, f"{reason!r} maps to {moved!r}, which is not in failover.moveOn", ready

    role = job.get("role") if isinstance(job.get("role"), str) else None
    task = job.get("task") if isinstance(job.get("task"), str) else None
    # Missing or any value other than "public" counts as private.
    privacy = "public" if job.get("privacy") == "public" else "private"
    tried = {str(row.get("provider")) for row in attempts if row.get("provider")}
    builder = (str(job.get("provider")) if job.get("provider") else None) or next(
        (str(row.get("provider")) for row in attempts if row.get("provider")), None)

    def usable(lane_id):
        if not isinstance(lane_id, str):
            return False
        lane = lanes.get(lane_id)
        if not isinstance(lane, dict):
            return False
        if not lane.get("enabled", True):
            return False  # disabled lanes are never suggested
        if lane.get("termsStatus") == "unverified":
            return False  # terms not confirmed by a human
        if lane.get("costClass") == "paid":
            return False  # paid lanes are never suggested
        if privacy != "public" and not lane.get("privateOk", False):
            return False  # private/unclassified work stays on privateOk lanes
        if lane_state is not _UNSET:
            moment = now if isinstance(now, datetime) else datetime.now(timezone.utc)
            if lane_skip(lane_id, moment, lane_state, settings):
                return False  # empty or rate-limited until its reset/cooldown
        return True

    rule_name = next((name for name in
                      (f"{role}:{task}" if role and task else None,
                       role, "default") if name in rules), "default")
    rule = rules.get(rule_name)
    chain = (rule if isinstance(rule, dict) else {}).get("lanes", [])
    eligible = [lane_id for lane_id in (chain if isinstance(chain, list) else [])
                if usable(lane_id)
                and str((lanes.get(lane_id) or {}).get("provider")) not in tried]
    lane, why = None, None
    if role == "judge" and builder:
        # A judge should not grade its own builder's provider, when one is available.
        elsewhere = [lane_id for lane_id in eligible
                     if str(lanes[lane_id].get("provider")) != builder]
        if elsewhere:
            lane, why = elsewhere[0], f"judge prefers a lane from a provider other than {builder}"
    if lane is None and eligible:
        lane, why = eligible[0], f"next usable lane in rule {rule_name!r}"
    if lane is None:
        finish = failover.get("finishLane")
        if isinstance(finish, str) and usable(finish):
            lane, why = finish, f"no other lane left; finish locally on {finish}"
        else:
            lane, why = None, "no usable lane left; the job stays failed"
    if not ready:
        why = (f"{why}; only {len(attempts)} attempt(s) so far, "
               f"{threshold - len(attempts)} more failure(s) needed "
               f"(failover.moveAfterFailures is {threshold})")
    return lane, why, ready
