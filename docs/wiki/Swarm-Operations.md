# Swarm Operations & Architecture

## 1. 4-Pane `tmux` Terminal Wall (`pi:wall`) & Swarm Task Mode

Every pane is tagged with an immutable tmux user option `@pi_role` (`lead`, `worker1`, `worker2`, `shell`, `ops`) via `~/pi-swarm.sh tag-panes`, and `config/tmux.conf` enables `extended-keys on`, `history-limit 10000`, `mouse on`, and `allow-rename off` so Pi's OSC title rewrites or swapped pane indices never break routing.

### Swarm Task Mode (Preferred Multi-Pane Workflow)
```bash
~/pi-swarm.sh job-init <repo> <task-id> <free|hybrid> <budget> "<spec>"
~/pi-swarm.sh delegate <worker1|worker2|shell> "<subtask>" [task-id]
~/pi-swarm.sh job-done <task-id> "<merge recommendation>"
```
- `job-init` initializes a repo (if new), creates a pre-dispatch `checkpoint/<task-id>-<timestamp>` tag and real git worktrees (`wt1`/`wt2`), writes v2 `.swarm/<task>.json` + `ACTIVE` pointer, injects `MUST-DELEGATE` role prompts, and respawns existing wall panes in-place (never killing `tmux`).
- `delegate` atomically updates `.swarm/<task>.json` and routes the subtask to the resolved `@pi_role` pane.
- `job-done` records worker commit hashes and marks `status='done'` with `merge_approved=false` (never auto-merges or pushes).
- In **Pi Swarm Voice**, the wall surfaces 5-second-glance health signals: per-pane `BUSY / IDLE / ERROR / STALE` badges, live context %, a red **`CAPTURE STALE`** banner when capture age exceeds `max(120s, 2 × refresh)`, and an amber **`LEAD SOLO — NOT SPREAD`** warning if `lead` is working alone while both workers sit idle at `0.0%`.

### Classic Atomic Dispatch (`dispatch`)
Running `~/pi-swarm.sh dispatch <repo-path> <task-id> "<purpose>"` performs four steps atomically:
1. Creates a pre-dispatch git checkpoint tag (`checkpoint/<task-id>-<timestamp>`) via `~/pi-worktree.sh checkpoint`.
2. Creates **real git worktrees** under `~/code/.worktrees/<repo>/` (refusing `/mnt/c`):
   - `worker1`: branch `pi/<task-id>-worker1`
   - `worker2`: branch `pi/<task-id>-worker2`
3. Writes world-readable (`0644`) state JSON to `~/code/.swarm/<task-id>.json` (and mirrors to `<repo>/.swarm/<task-id>.json`, git-excluded) so Muse SSH and dashboards can read `id`, `branch`, `model`, `budget`, `status`, `cost`, `checkpoint`, `worktrees`, and `advisor_savings`.
4. Launches the 4-pane `tmux` wall + live `ops` dashboard:
   - **`lead`** (`fallback/builder` -> Kimi primary): Plan, decompose, enforce `$0.50` budget cap, review final test results, write Merge Recommendation (**read-mostly; never auto-merges or pushes**).
   - **`worker1`** (`ollama/qwen3.5:9b` — free local): Build implementation + tests inside `wt1`.
   - **`worker2`** (`fallback/builder` / Kimi advisor gate): Review `worker1` diff and write docs/README examples inside `wt2`.
   - **`shell`** (`bash`): Run tests, linters, `git diff`, and `git worktree list`.

## 2. Failover & Model Options (Windows + WSL2)

- **Default model**: `fallback/builder` (`@erikenz/pi-model-fallback`)
  - Chain: `moonshot/kimi-k3.1-pro` -> `ollama/qwen3.8:27b` -> `ollama/qwen3.5:9b`
  - 30-minute cooldown (`1800000` ms) on HTTP `429`/`402`/`529`, rate limit, quota, insufficient balance, or overload.
  - Check status anytime with `/fallback` or clear cooldowns with `/fallback reset`.
- **Free Mode (`/free`)**: Self-authored zero-dependency extension (`free-mode.ts`) toggling local-only mode per session:
  - `/free` (or `/free on|off|status`) forces `fallback/free` (`ollama/qwen3.8:27b` -> `ollama/qwen3.5:9b`), displays a `FREE $0` status badge, hard-blocks Moonshot and all cloud providers across `model_select`, `before_agent_start`, and `before_provider_request`, persists per session, and logs `$0` cost entries to `~/.pi/agent/free-mode-cost.jsonl`.
  - Also supports `PI_FREE_MODE=1` for headless/swarm runs.
- **Antigravity ACP**: `pi-antigravity-acp-provider` installed in both Windows Pi (`antigravity-acp-cli/*` live via `AGY_ACP_CLI`) and WSL Pi (`antigravity-acp/*` via `/login`).
- **Advisor Flow**: `pi-advisor-flow` configured with `executor: ollama/qwen3.5:9b`, `advisor: moonshot/kimi-k3.1-pro`, `advisorFallbackModel: ollama/qwen3.8:27b`, plan/failure/completion gates enabled, secret redaction on.
- **Single Windows Ollama**: `OLLAMA_KEEP_ALIVE=30m`, only `qwen3.5:9b` (~6.1 GB VRAM) preloaded, shared with WSL2 over mirrored networking (`http://localhost:11434`).

## 3. Safety Guardrails (Audit-First)

- **`@gotgenes/pi-permission-system`** (`~/.pi/agent/extensions/pi-permission-system/config.json`): Denies `.env`, `.env.*`, `~/.ssh/*`, `*id_rsa*`, `*id_ed25519*`, `*.pem`, `*.key`, `auth.json`, `rm -rf`, `git push`, `git merge`, `gh pr merge`, `git reset --hard`, `publish`, and `wsl --unregister`.
- **`damage-control.ts`**: Enforces `$0.50` per-task Kimi budget cap (`PI_BUDGET_CAP_USD=0.50`), blocks destructive commands and out-of-workspace writes.
- **`purpose-gate.ts`** (`/purpose`) and **`tilldone.ts`** (`/todo`): Session purpose banner & task tracking.
- **No secrets on disk in WSL**: `MOONSHOT_API_KEY` stays in Windows User environment and is forwarded dynamically via `WSLENV=MOONSHOT_API_KEY`.

## 4. Quick Rollback

```powershell
# Revert Windows Pi configs from backup
Copy-Item C:\Users\sumow\.pi\agent\settings.json.bak.<timestamp> C:\Users\sumow\.pi\agent\settings.json -Force
Copy-Item C:\Users\sumow\.pi\agent\models.json.bak.<timestamp> C:\Users\sumow\.pi\agent\models.json -Force

# Remove optional extensions if desired
pi remove npm:@gotgenes/pi-permission-system
pi remove npm:pi-advisor-flow
pi remove npm:@erikenz/pi-model-fallback
```

```bash
# Inside WSL: revert repo to pre-dispatch checkpoint tag
git -C ~/code/<repo> reset --hard checkpoint/<task-id>-<timestamp>

# Stop tmux swarm & remove clean worktrees
~/pi-swarm.sh kill-all
~/pi-swarm.sh cleanup ~/code/<repo> <task-id>
```
