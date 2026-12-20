# Architecture & State Schema

This page documents the exact on-disk state schema, tmux metadata tags, cost ledger format, and Windows/WSL file layout used by **Pi Legion Setup** (v2).

---

## 1. `.swarm/<task-id>.json` (v2 State Schema)

Every Swarm Task initialized via `~/pi-swarm.sh job-init` (or `dispatch` / Pi Swarm Voice `dispatch_swarm_task`) writes an atomic, world-readable (`0644`) JSON file to:
- **Primary**: `~/code/.swarm/<task-id>.json`
- **Repo Mirror**: `<repo>/.swarm/<task-id>.json` (automatically added to `<repo>/.git/info/exclude` so git status remains clean)
- **Active Pointer**: `~/code/.swarm/ACTIVE` (single line containing `<task-id>`)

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
| `pi:wall` | `shell` | Raw bash test runner & `git diff` | Plain login bash (`PI_ROLE=shell`) |
| `pi:ops` | `ops` | Live 5-second ops summary | Read-only status loop |

Run `~/pi-swarm.sh tag-panes` at any time to verify or re-apply `@pi_role` tags across an existing session.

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
