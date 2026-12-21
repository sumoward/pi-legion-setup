# T3 lanes: roles, cost labels, approvals, worktrees

Queue item 2 follow-up to `docs/T3-STATUS-API.md`. T3 stays the
interface, Pi Swarm the engine. `swarm-history/t3_lanes.py` is the lane
layer between them: it reads a status payload (or one thread
description) and emits the per-thread view T3/dashboard/phone need.
It executes nothing, writes no state, and approves nothing.

```bash
python3 swarm-history/status.py --json | \
    python3 swarm-history/t3_lanes.py --status-file -
python3 swarm-history/t3_lanes.py --title "Fix login" \
    --role lead --provider basalt --model qwen4
python3 swarm-history/t3_lanes.py --status-file status.json \
    --project pi-swarm-legion --mode supervised
```

## Thread titles: role + model + honest cost lane

Every thread is titled `[LANE] role · provider/model · task`:

| Lane label | Meaning |
|---|---|
| `FREE·local` | Local model/shell (Basalt, Ollama, `local/*`, tester shell): £/$0, private |
| `FREE` | Free external lane from the provider registry (OpenCode Free, Copilot Free, Antigravity) |
| `INCLUDED·not-free` | Included-account capacity (Devin, Muse): explicit selection, never counted as free |
| `PAID` | Paid API lane (Moonshot/Kimi, Anthropic, OpenAI, …): caps + approval before dispatch |
| `COST UNKNOWN` | Unrecognised provider/model: labelled unknown, never rounded down to free |

Roles normalise to `lead` / `worker` / `reviewer` / `tester`
(`worker1`→worker, `worker2`→reviewer, `shell`→tester), matching the
structured-job roles in the status payload. Lanes are recomputed from
provider/model knowledge (mirroring `config/provider-registry.json`),
not copied from the payload's derived `lane` field — so
`basalt/qwen4`, which the status API currently derives as `unknown`,
is correctly `FREE·local` here. A declared classification (factory
`leadClass`/`workerClass`) is honoured unless provider knowledge
contradicts it: a paid model declared `free` is labelled `PAID` with
a warning, included capacity declared `free` stays included.

Grouped threads keep their stable `group` and show working status in
place; nothing moves a thread into a separate "Working" section.

## Approvals surface: permission modes per project

| Action | `read-only` | `supervised` (default) | `full-access` |
|---|---|---|---|
| read / status / diff | allow | allow | allow |
| edit worktree / run tests / commit | deny | allow | allow |
| dispatch free lane | deny* | allow | allow |
| dispatch included lane | deny | approval | allow |
| push branch / open PR | deny | approval | allow |
| dispatch paid or unknown-cost lane | approval | approval | approval |
| merge / spend / delete / publish | approval | approval | approval |

\* read-only dispatch of a free lane still edits, so it is denied by
the write rule when acted on; the surface lists it as denied, not
pending. (Decision function: `approval_decision(mode, action)`.)

T3 ships with Full access as its default; set Supervised (and
worktree-per-thread) per project before dispatching — this layer
assumes supervised unless a named approver chose otherwise.

Rules that no mode delegates away: merge, spend, delete, and publish
always need Brian's approval, and a paid/unknown-cost dispatch always
needs approval (unknown cost is not planned spend). `full-access`
exists only where Brian chose it for that project:
`project_policy(project, "full-access", full_access_approved_by=…)`
refuses without a named approver. The approvals surface
(`approvals.pending`, capped at 50 with uncapped counts) is derived
from the status payload: PR-ready jobs surface a merge approval,
queued/claimed/running paid, included (supervised), or unknown-cost
threads surface a dispatch approval. Free local threads surface
nothing. Acting on an approval stays in T3/GitHub/Brian's hands;
this module only lists what is waiting and why.

## Worktree-per-thread conventions

One work unit (a job, a factory feature, or a single T3 thread) =
one branch + one worktree, however many role threads look at it —
git refuses the same branch in two worktrees.

| Source | Branch | Worktree |
|---|---|---|
| Factory feature | `factory/<id>` (unchanged) | `.worktrees/<id>` |
| Structured job | existing job branch, kept as-is | `.worktrees/<job-id>` |
| Single T3 thread | `t3/<slug>` | `.worktrees/<slug>` |

Each thread descriptor carries the exact argv commands (never shell
strings, never executed here): `create`
(`git worktree add -b <branch> .worktrees/<slug> <base>`),
`checkpointStatus` / `checkpointDiff` (per-turn diff/checkpoint,
`--no-optional-locks` so polling never rewrites an index), and
`prCreate` (`gh pr create …`, marked `requiresApproval: true` — the
one-click PR still stops at Brian's merge gate). Branch names and
repo paths are validated (no `..`, leading `-`, `//`, `.lock`, NUL);
branch/worktree clashes between units and overlapping file-ownership
paths are reported in `conflicts` before dispatch, matching factory
mode's ownership checks.

## Integration

`from_status(payload, project=…, mode=…)` is a pure function over the
existing `schemaVersion: 1` status payload, so `status.py` needs no
change for this slice; embedding the lane view in the status payload
later is one call. Output is allowlisted like the status payload:
titles are truncated and secret-redacted, prompts/log paths/worktree
absolute paths are never emitted (worktrees are repo-relative
conventions, not filesystem paths).

## Not in this slice (blocked / other lanes)

- T3 itself applying these titles/modes in its UI, and phone pairing
  (`t3 pair --tailscale`, Brian-only QR): needs the live T3 app on
  Legion/Dell — UNVERIFIED from here.
- Legion↔Dell environment linking and Dell→Legion Basalt over
  Tailscale: machine-linking lane, not duplicated here.
- Executing worktree/PR commands or recording an approval decision:
  deliberately out; dispatch and merge stay with the existing
  queue/factory/GitHub gates.
