# Architecture & State Schema

This page describes structured job state, the legacy v2 format, interactive tmux metadata, and the cost ledger.

---

## 1. `.swarm/<task-id>.json` (Structured v3 State)

Structured jobs store v3 state at `~/code/.swarm/<task-id>.json` with a repository mirror under `.swarm/`. `~/code/.swarm/ACTIVE` points to the active task. The lead plans, and worker1 builds in the sole writable candidate worktree. After the operator commits and freezes it with `job-freeze`, worker2 and shell produce independent review and test receipts. Worker3 is interactive only. The v3 fields include:

- `revision` and `handoffs`: per-revision records for `plan`, `build`, `review`, and `test`, with an owner, acknowledgement, outcome, and stage evidence.
- `candidate`: the full frozen SHA, base commit, and base branch. Review and test receipts name the candidate, stage owner, log and exit status; test receipts also record the command arguments.
- `merge_approved`: stays false when `job-done` requests operator approval. Candidate or base drift invalidates the receipts. `job-revise` starts a new revision rather than reusing them.

Stage logs are under `~/pi-logs/<task>-<stage>-r<revision>.log`. For exact operations and migration of an unapproved v2 job, see the [handoff runbook](https://github.com/sumoward/pi-legion-setup/blob/main/docs/QUEUE-GATES.md#7-muse-verify-structured-handoffs-on-the-legion). The v3 behavior is covered by repository fixtures only.

### Legacy v2 Example

The following example and state diagram describe older v2 jobs, not new structured jobs.

```json
{
  "version": 2,
  "id": "my-cli-task",
  "purpose": "Build CSV cleaner CLI with unit tests and README",
  "repo": "/home/sumow/code/my-cli-task",
  "branch": "pi/my-cli-task-worker1",
  "branches": {
    "worker1": "pi/my-cli-task-worker1",
    "worker2": "pi/my-cli-task-worker2"
  },
  "worktrees": {
    "worker1": "/home/sumow/code/.worktrees/my-cli-task/my-cli-task-worker1",
    "worker2": "/home/sumow/code/.worktrees/my-cli-task/my-cli-task-worker2"
  },
  "checkpoint": "checkpoint/my-cli-task-20261216-140000",
  "mode": "free",
  "model": "ollama/qwen3.5:9b",
  "roles": {
    "lead": "ollama/qwen3.5:9b",
    "worker1": "ollama/qwen3.5:9b",
    "worker2": "ollama/qwen3.5:9b",
    "shell": "bash"
  },
  "workers": {
    "lead": {
      "model": "ollama/qwen3.5:9b",
      "branch": "main",
      "status": "done",
      "assignment": "Build CSV cleaner CLI with unit tests and README",
      "cost": 0,
      "updated_at": "2026-12-16T14:04:12Z"
    },
    "worker1": {
      "model": "ollama/qwen3.5:9b",
      "branch": "pi/my-cli-task-worker1",
      "worktree": "/home/sumow/code/.worktrees/my-cli-task/my-cli-task-worker1",
      "status": "done",
      "assignment": "Implement cli.py and unit tests in wt1",
      "commit": "e99c425",
      "cost": 0,
      "updated_at": "2026-12-16T14:04:12Z"
    },
    "worker2": {
      "model": "ollama/qwen3.5:9b",
      "branch": "pi/my-cli-task-worker2",
      "worktree": "/home/sumow/code/.worktrees/my-cli-task/my-cli-task-worker2",
      "status": "done",
      "assignment": "Review worker1 diff and write README examples",
      "commit": "b1ceec4",
      "cost": 0,
      "updated_at": "2026-12-16T14:04:12Z"
    },
    "shell": {
      "model": "bash",
      "cwd": "/home/sumow/code/.worktrees/my-cli-task/my-cli-task-worker1",
      "status": "done",
      "last_cmd": "python3 -m unittest discover -v",
      "tests_passed": null,
      "updated_at": "2026-12-16T14:04:12Z"
    }
  },
  "budget": 0,
  "status": "done",
  "cost": 0,
  "merge_approved": false,
  "merge_recommendation": "All 7 tests green; README examples verified.",
  "failover_log": [],
  "created_at": "2026-12-16T14:00:00Z",
  "updated_at": "2026-12-16T14:04:12Z"
}
```

### Status State Machine

```mermaid
stateDiagram-v2
    [*] --> planning: job-init
    planning --> delegated: delegate worker1 / worker2
    delegated --> running: second worker or shell delegated
    planning --> running: delegate shell
    running --> done: job-done (merge_approved=false)
    delegated --> done: job-done (merge_approved=false)
    done --> merged: approve-merge (human-only, merge_approved=true)
```

---

## 2. Immutable `@pi_role` tmux Pane Tags

Pi updates terminal titles dynamically via OSC escape sequences, and `tiled` layouts can reorder pane indices. Every swarm pane is pinned with an immutable tmux user option:

| Window | `@pi_role` | Purpose | Engine / Safety Flags |
|---|---|---|---|
| `pi:wall` | `lead` | Plan, delegate, peek & write merge recommendation | `--exclude-tools write,edit`, `PI_LEAD_STRICT=1` (opt-out: `PI_LEAD_ALLOW_EDITS=1`) |
| `pi:wall` | `worker1` | Primary code builder + unit tests (`wt1`) | Workspace boundary + `damage-control.ts` |
| `pi:wall` | `worker2` | Reviewer & docs (`wt2`) | Workspace boundary + `damage-control.ts` |
| `pi:wall` | `worker3` | Additional interactive builder | Workspace boundary + `damage-control.ts` |
| `pi:wall` | `shell` | Raw bash test runner & `git diff` | Plain login bash (`PI_ROLE=shell`) |
| `pi:ops` | `ops` | Live 5-second ops summary | Read-only status loop |

The default wall has five panes; `ops` is a separate window. A fresh tmux start with `PI_WORKER_COUNT=2` omits `worker3`. Run `~/pi-swarm.sh tag-panes` to re-apply role tags across an existing session.

---

## 3. Cost Ledger JSONL (`~/pi-logs/cost-ledger.jsonl`)

`damage-control.ts` appends one JSON line per assistant `turn_end` (and `pi-supervisor.sh` appends a `supervisor_complete` audit record). Example with uncached Kimi input:

```json
{"ts":"2026-12-16T14:02:11Z","taskId":"my-cli-task","role":"lead","provider":"moonshot","model":"kimi-k3.1-pro","tokensIn":6400,"tokensOut":920,"totalTokens":7320,"costUsd":0.022}
```

---

## 4. Windows & WSL2 File Map

| Layer | Path | Managed By |
|---|---|---|
| Windows Repo | `C:\Users\<user>\PycharmProjects\pi-legion-setup\` | Git (`sumoward/pi-legion-setup`) |
| Windows Pi Config | `%USERPROFILE%\.pi\agent\models.json`, `model-fallback.json` | `scripts/03-wsl-pi-tmux-ssh.ps1`, `04` |
| Windows Pi Extensions | `%USERPROFILE%\.pi\agent\extensions\{damage-control,free-mode,purpose-gate,tilldone}.ts` | `scripts/03`, `04` |
| Windows Safety Rules | `%USERPROFILE%\.pi\damage-control-rules.yaml` | `scripts/03`, `04` |
| Antigravity Plugin | `%USERPROFILE%\.gemini\config\plugins\pi-swarm-voice\` | `scripts/06-install-voice-plugin.ps1` |
| WSL Swarm Scripts | `~/pi-swarm.sh`, `~/pi-worktree.sh`, `~/pi-github-dispatch.sh`, `~/pi-supervisor.sh` | `scripts/04-tmux-launcher.ps1` |
| WSL tmux Config | `~/.tmux.conf` | `scripts/04-tmux-launcher.ps1` |
| WSL Pi Config & Rules | `~/.pi/agent/models.json`, `model-fallback.json`, `extensions/*.ts`, `~/.pi/damage-control-rules.yaml` | `scripts/03`, `04` |
| WSL Workspace & State | `~/code/<repo>`, `~/code/.worktrees/<repo>/`, `~/code/.swarm/<task>.json` | `~/pi-swarm.sh`, `~/pi-worktree.sh` |
| WSL Queue & Reports | `~/pi-queue/{queued,claimed,done,failed}/`, `~/pi-reports/YYYY-MM-DD.md`, `~/pi-logs/` | `~/pi-supervisor.sh` |
| WSL systemd Units | `~/.config/systemd/user/pi-supervisor.{service,timer}` | `scripts/04-tmux-launcher.ps1` |
