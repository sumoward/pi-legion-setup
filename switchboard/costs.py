"""Cost and use report for the switchboard (SB-23, see switchboard/CONTRACT.md).

Answers "what did Paul do this week" from the ledger: how many tasks the
lane ran, what state each ended in, the proven cost, and how much is still
unknown. Two rules from the contract shape every number here:

* ``usd`` NULL means unproven, never zero. Unknown costs are counted, never
  summed in as free. ``known_usd`` is None when nothing is proven.
* The week is a Dublin week: it starts Monday 00:00 in ``Europe/Dublin``,
  so it moves with the Irish clock changes (IST in summer, GMT in winter).
  A task exactly at the week start counts; one second before does not.

Reads go through ``Ledger._conn`` under ``Ledger._lock`` privately, the
same way ``housekeeping.py`` does: this module is in the same package and
must not open a second writer. Standard library only, no network.
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from switchboard.ledger import TASK_STATES

DUBLIN = ZoneInfo("Europe/Dublin")

# States in the order they are spoken; underscores become spaces.
_STATE_ORDER = ("done", "failed", "cancelled", "running", "queued",
                "blocked", "awaiting_approval", "unknown")


def week_start(now=None) -> float:
    """Epoch seconds of the Dublin Monday 00:00 that begins `now`'s week.

    `now` is epoch seconds (None means time.time()). The start is a Dublin
    local midnight, so across a clock change it is not always Monday 00:00
    UTC: in summer (IST) Dublin midnight is the previous day 23:00 UTC.
    A Sunday `now` belongs to the week that began the previous Monday.
    """
    moment = (datetime.now(DUBLIN) if now is None
              else datetime.fromtimestamp(float(now), DUBLIN))
    monday = (moment - timedelta(days=moment.weekday())).replace(
        hour=0, minute=0, second=0, microsecond=0)
    return monday.timestamp()


def _plural(count, singular, plural=None):
    return singular if count == 1 else (plural or singular + "s")


def _sentences(report):
    """The report as two or three spoken sentences, each under 200 chars."""
    name = report["name"]
    total = report["tasks"]
    if total == 0:
        return [f"{name} did no tasks this week, so there is no cost to report."]
    counts = [f"{report['by_state'][state]} {state.replace('_', ' ')}"
              for state in _STATE_ORDER if report["by_state"].get(state)]
    lines = [f"{name} ran {total} {_plural(total, 'task')} this week: "
             + ", ".join(counts) + "."]
    known, unknown = report["known_usd"], report["unknown_costs"]
    if known is not None:
        lines.append(f"Known cost is {known:.2f} dollars.")
    elif unknown:
        lines.append("No cost is proven yet.")
    else:
        lines.append("No cost is recorded yet.")
    parts = []
    if unknown:
        parts.append(f"{unknown} cost {_plural(unknown, 'entry', 'entries')} "
                     "are still unknown")
    without = report["tasks_without_cost"]
    if without:
        parts.append(f"{without} {_plural(without, 'task')} "
                     f"{'has' if without == 1 else 'have'} no cost recorded")
    if parts:
        lines.append(", and ".join(parts) + ".")
    return lines


def report(ledger, lane="paul", now=None, name=None) -> dict:
    """Tasks and costs for `lane` in the Dublin week containing `now`.

    `now` is epoch seconds (None means time.time()); tests pin it. Returns
    a dict with the counts, the week window, the proven cost (None when
    nothing is proven) and the spoken `sentences`.
    """
    end = time.time() if now is None else float(now)
    start = week_start(end)
    with ledger._lock:
        state_rows = ledger._conn.execute(
            "SELECT state, COUNT(*) AS n FROM tasks"
            " WHERE lane=? AND created>=? AND created<=? GROUP BY state",
            (str(lane), start, end)).fetchall()
        cost = ledger._conn.execute(
            "SELECT SUM(c.usd) AS known,"
            " SUM(CASE WHEN c.usd IS NULL THEN 1 ELSE 0 END) AS unknown"
            " FROM costs c JOIN tasks t ON t.id = c.task_id"
            " WHERE t.lane=? AND t.created>=? AND t.created<=?",
            (str(lane), start, end)).fetchone()
        without = ledger._conn.execute(
            "SELECT COUNT(*) FROM tasks t"
            " WHERE t.lane=? AND t.created>=? AND t.created<=?"
            " AND NOT EXISTS (SELECT 1 FROM costs c WHERE c.task_id=t.id)",
            (str(lane), start, end)).fetchone()[0]
    by_state = {state: 0 for state in TASK_STATES}
    for row in state_rows:
        by_state[row["state"]] = row["n"]
    result = {
        "lane": str(lane),
        "name": name or str(lane).capitalize(),   # "paul" -> "Paul"
        "week_start": start,
        "week_end": end,
        "tasks": sum(by_state.values()),
        "by_state": by_state,
        "known_usd": cost["known"],      # None when nothing is proven
        "unknown_costs": cost["unknown"] or 0,
        "tasks_without_cost": without,
    }
    result["sentences"] = _sentences(result)
    return result
