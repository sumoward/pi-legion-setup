# Pi Swarm domain model

Pi Swarm is a thin policy, routing, eval and cost-ledger layer. Start here,
then follow the file names. Every PR also walks the ripple checklist in
[the PR template](../.github/pull_request_template.md): code, tests, eval,
ledger, docs/wiki, blog if notable, blackboard entry, marketplace submission
if a plugin changed.

```mermaid
erDiagram
    TASK ||--o{ CLAIM : "is held by"
    WORKER ||--o{ CLAIM : takes
    TASK ||--o{ LEDGER_ENTRY : accrues
    WORKER ||--o{ LEDGER_ENTRY : records
    TASK ||--o{ ESCALATION : raises
    EVAL ||--o{ LEDGER_ENTRY : accrues
    EVAL ||--o{ ESCALATION : "can raise"
```

| Concept | What it is | Where it lives |
|---|---|---|
| Task | One unit of work with a purpose and a state | `~/pi-queue/<state>/*.json` (queue), `.swarm/*.json` (staged job) |
| Claim | Exclusive hold on a task or stage: a queue lease, or a stage handoff with an owner and revision | `_claim` in the queue file, `handoffs` in the job file |
| Worker | Who does the work: `lead`, `worker1` (build), `worker2` (review), `shell` (test), or a queue worker process | `wsl/pi_handoff.py`, `supervisor/pi_supervisor.py` |
| Ledger Entry | Append-only record of model, tokens, cost or outcome. Unknown cost stays unknown | `~/pi-logs/{cost,build}-ledger.jsonl`, `daily-spend-*.jsonl`, `paid-calls.jsonl` |
| Work Trail | Append-only "show your work" record of one queue attempt: decisions, commands, test result, open questions | `~/pi-logs/work-trail.jsonl` (`supervisor/work_trail.py`) |
| Eval | A scored run that compares models or tiers | `eval/`, `scripts/mistral_tier.py` |
| Escalation | Moving up: a costlier model tier, or a blocked task handed to the operator | `escalations.jsonl`, job status `blocked` |
| Correction | A failed job linked to its root cause, the fix applied, and a permanent guard (test, check, prompt or routing change) that prevents a repeat | `~/pi-logs/corrections.jsonl`; `supervisor correct` / `guards` |

## Task states

`TaskState` in `wsl/pi_handoff.py` is the closed list. Files keep their
existing names:

| `TaskState` | Staged job status | Queue directory |
|---|---|---|
| `queued` | | `queued` |
| `claimed` | `planning` | `claimed` |
| `running` | `running` | (inside `claimed`) |
| `waiting-approval` | `done` (ready for Brian) | |
| `done` | `merged` | `done` (build handoff; review and tests still owed) |
| `failed` | `blocked` | `failed` |

The queue also has `cancelled`, `duplicates` and `rejected` directories for
closed or refused submissions. They are not task states.

## Illegal states

| Rule | Enforced by |
|---|---|
| A job has no status outside the list | `Job.save` calls `TaskState.of_job` |
| No merge without passing review and test receipts | `publish_merge` accepts only a `CheckedMerge`, and checks the merge commit against it. Brian's `[y/N]` approval is still asked |
| No paid Pi Eval call without a budget check and a ledger entry | `run_eval` sends through `PaidCall`, which checks `SpendTracker`, writes `paid-calls.jsonl`, and sends once. Actual cost is recorded after the reply |

Limits: Python types stop mistakes, not deliberate bypass. Paid turns made by
Pi itself are gated by the `damage-control.ts` hook (budget check before the
request, ledger entry after the turn), not by a type. GitHub PR merges are
gated by checks and review, not by this code.

## Correction-to-guard loop

When a queue job fails (`failed/` state) or is corrected, record the failure,
its root cause, the fix, and a permanent guard that prevents a repeat:

```
supervisor/pi-supervisor.sh correct <task-id> --root-cause <cause> --fix <fix> \
  --guard-kind <test|check|prompt|routing> --guard <description> [--guard-id <id>]
```

For kinds `test` and `check` the correction must name a tracked guard with
`--guard-id`; the tracked list lives in `supervisor/guards.json` as entries
`{id, description, argv}`. An unknown or missing id is refused and nothing is
recorded. Kinds `prompt` and `routing` are recorded but never executed and are
listed as "not enforced", as are older ledger entries without a guard id.

Each entry is appended to `~/pi-logs/corrections.jsonl` (override with
`PI_CORRECTIONS_PATH`) with a failure snapshot when the failed queue entry is
still present. `supervisor/pi-supervisor.sh guards` lists every recorded guard
and exits non-zero while any entry in `failed/` has no guard; the swarm CLI
exposes both as `swarm job correct` and `swarm job guards`.
`guards --run` executes each tracked argv from the repository root without a
shell (60 second limit each) and exits non-zero, naming any guard that fails.
`tests/test_guards.py` runs every tracked guard in the normal Python test
step, so a tracked guard failing breaks CI. `guards` still audits that every
`failed/` entry has a recorded guard, not that the guard itself exists or
executes.
