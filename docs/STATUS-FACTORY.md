# Factory state in the T3 status payload

The T3 status API (`docs/T3-STATUS-API.md`, port 8791, `schemaVersion: 1`)
carries one extra field: `factory`. It is the factory policy layer
(`docs/FACTORY-MODE.md`, `swarm-history/factory.py`) summarized for T3,
the dashboard, and a phone — same read-only surface, same rules. If
`~/pi-factory/state.json` is missing or unreadable, `factory` is `null`
and the rest of the payload stays usable; factory state is never fatal.

## Shape (`factory` object)

| Field | Meaning |
|---|---|
| `schemaVersion` | Factory summary schema version |
| `killSwitch` / `killReason` | Whether the cost-cap kill switch is tripped, and why (redacted) |
| `counts` | Features per state (planned/running/etc.), uncapped |
| `mergeQueue` | Feature ids eligible for merge in queue order |
| `dailySpend` | Last 7 recorded daily spend entries (date → USD); unknown cost stays `null`, never invented |
| `features` | Per-feature rows, newest 50, capped (see below) |

Each per-feature row carries:

- `id`, `title` (redacted), `state`, `branch`, `prUrl`, `group`
- lane/model: `lead` + `leadClass` and `worker` + `workerClass`
  (provider/model pair and `free`/`paid` classification — free local
  workers by default; a paid lead requires caps per FACTORY-MODE)
- cost: `costUsd` (`null` when unknown) + `costKnown`
- `eval`: recorded eval evidence (passed/total), the gate that lets a
  feature reach the merge queue; merging itself stays a human action

## Merge queue and spend

`mergeQueue` lists features that reached the queue only with recorded
eval evidence — suite passing, zero critical failures, false-completion
rate at/under threshold. `dailySpend` is the cap evidence: recorded
actual cost breaching the run or daily cap trips the kill switch and
blocks running features; `killSwitch`/`killReason` in the payload make
that visible without reading factory state directly.

## Allowlisting and redaction

`factory` follows the same safety rules as the rest of the payload:
allowlisted fields only — raw factory state, prompts, and paths are
never emitted. Titles, reasons, group names, and handoffs are truncated
and secret-redacted (Basic/Bearer auth, bare provider tokens, URL
credentials). Read-only like the rest of the API: nothing is claimed,
approved, or merged through it.

## Grouped threads stay put

Factory state carries a stable `group` per feature, and the status
summary emits it unchanged across state transitions. A grouped
thread/feature shows its working status in place — T3/dashboard UI must
render it in the group row, never relocate it into a separate "Working"
section (Brian UX note, T3 video 2026-12-20).