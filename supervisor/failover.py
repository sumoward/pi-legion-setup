"""Advice-only failover: which lane a failed job *would* have moved to.

Pure decision code, standard library only, no network, dispatches nothing.
The supervisor records the suggestion next to the failed attempt; the queue
still runs local jobs only.
"""

import json
from pathlib import Path

DEFAULT_CONFIG = Path(__file__).resolve().parents[1] / "config" / "cli-proxy.json"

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


def suggest_lane(job, reason, attempts, settings):
    """Return ``(lane_id, plain_reason)``; ``lane_id`` is None when the job
    should stay put. Never raises for bad input shapes: bad input means no
    move, because a suggestion must not invent permission to leave."""
    job = job if isinstance(job, dict) else {}
    settings = settings if isinstance(settings, dict) else {}
    attempts = [row for row in (attempts or []) if isinstance(row, dict)]
    failover = settings.get("failover")
    failover = failover if isinstance(failover, dict) else {}
    lanes = settings.get("lanes")
    lanes = lanes if isinstance(lanes, dict) else {}
    rules = settings.get("rules")
    rules = rules if isinstance(rules, dict) else {}

    moved = REASONS.get(reason) if isinstance(reason, str) else None
    if moved is None:
        return None, f"no failover move mapped for reason {reason!r}"
    move_on = failover.get("moveOn")
    if not isinstance(move_on, list) or moved not in move_on:
        return None, f"{reason!r} maps to {moved!r}, which is not in failover.moveOn"

    threshold = failover.get("moveAfterFailures", 1)
    if isinstance(threshold, bool) or not isinstance(threshold, int) or threshold < 1:
        threshold = 1
    if len(attempts) < threshold:
        return None, (f"only {len(attempts)} attempt(s) so far; "
                      f"failover.moveAfterFailures is {threshold}")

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
        return True

    rule_name = next((name for name in
                      (f"{role}:{task}" if role and task else None,
                       role, "default") if name in rules), "default")
    rule = rules.get(rule_name)
    chain = (rule if isinstance(rule, dict) else {}).get("lanes", [])
    eligible = [lane_id for lane_id in (chain if isinstance(chain, list) else [])
                if usable(lane_id)
                and str((lanes.get(lane_id) or {}).get("provider")) not in tried]
    if role == "judge" and builder:
        # A judge should not grade its own builder's provider, when one is available.
        elsewhere = [lane_id for lane_id in eligible
                     if str(lanes[lane_id].get("provider")) != builder]
        if elsewhere:
            return elsewhere[0], f"judge prefers a lane from a provider other than {builder}"
    if eligible:
        return eligible[0], f"next usable lane in rule {rule_name!r}"
    finish = failover.get("finishLane")
    if isinstance(finish, str) and usable(finish):
        return finish, f"no other lane left; finish locally on {finish}"
    return None, "no usable lane left; the job stays failed"
