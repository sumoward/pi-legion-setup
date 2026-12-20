# Swarm Operations & Architecture

The commands below operate the stock tmux swarm. On 2026-12-20 Muse recorded Herdr as the Legion default with tmux retained for rollback; see [[Legion Runbooks & Verification|Legion-Runbooks-and-Verification]] and the [Herdr launcher guide](https://github.com/sumoward/pi-legion-setup/blob/main/README.herdr.md).

## 1. 4-Pane `tmux` Terminal Wall (`pi:wall`) & Swarm Task Mode

Every pane is tagged with an immutable `tmux` user option `@pi_role` (`lead`, `worker1`, `worker2`, `shell`, `ops`) via `~/pi-swarm.sh tag-panes`, and `config/tmux.conf` enables `extended-keys on`, `history-limit 10000`, `mouse on`, and `allow-rename off` so Pi's OSC title rewrites or swapped pane indices never break routing.

### Swarm Task Mode (Preferred Multi-Pane Workflow)

```bash
~/pi-swarm.sh job-init [--fresh] <repo> <task-id> <free|hybrid> <budget> "<spec>"
~/pi-swarm.sh delegate <worker1|worker2|shell> "<subtask>" [task-id]
~/pi-swarm.sh job-done <task-id> "<merge recommendation>"
~/pi-swarm.sh approve-merge [task-id] [--cleanup]   # HUMAN-ONLY
```

- **`job-init`**: Initializes a git repo under `~/code` if new, creates a pre-dispatch `checkpoint/<task-id>-<timestamp>` tag and real git worktrees (`wt1`/`wt2`), writes v2 `.swarm/<task>.json` + `ACTIVE` pointer, injects `MUST-DELEGATE` role prompts, and respawns existing wall panes in-place (never killing `tmux`).
  - **Engine-Enforced Orchestrator Mode on `lead`**: Launches `lead` with Pi `1.10.0` `--exclude-tools write,edit` and `PI_LEAD_STRICT=1` so `lead` cannot write implementation files solo (set `PI_LEAD_ALLOW_EDITS=1` to opt out).
  - **Stale Branch Reset (`--fresh`)**: Pass `--fresh` to cleanly reset an existing worktree/branch to `base_branch` (refuses with exit code `2` if uncommitted or unmerged commits would be lost).
- **`delegate`**: Atomically updates `.swarm/<task>.json` and routes the subtask to the resolved `@pi_role` pane.
- **`job-done`**: Records worker commit hashes and marks `status='done'` with `merge_approved=false` (never auto-merges or pushes).
- **`approve-merge`**: Human-only interactive merge gate (`exit 4` if `PI_ROLE` is set). Displays `git log` and `git diff --stat` for `worker1` and `worker2`, prompts `[y/N]` directly on `/dev/tty`, merges `--no-ff` into the base branch, sets `merge_approved=true` and `status="merged"`, and optionally removes clean worktrees with `--cleanup`.
- **`check-vram <model>`**: 12 GB VRAM admission guard warning when `ollama/qwen3.8:27b` is requested while `qwen3.5:9b` is actively serving another busy worker (override with `--force-27b` or `PI_FORCE_27B=1`).

### Classic Atomic Dispatch (`dispatch`)

`~/pi-swarm.sh dispatch <repo-path> <task-id> "<purpose>"` is a shorthand alias for `job-init <repo-path> <task-id> hybrid 0.50 "<purpose>"`:
1. Tags a pre-dispatch checkpoint (`checkpoint/<task-id>-<timestamp>`).
2. Creates real git worktrees under `~/code/.worktrees/<repo>/` (refusing `/mnt/c`):
   - `worker1`: branch `pi/<task-id>-worker1` (`ollama/qwen3.5:9b`)
   - `worker2`: branch `pi/<task-id>-worker2` (`fallback/builder` in hybrid; `ollama/qwen3.5:9b` in free)
3. Writes world-readable (`0644`) v2 state JSON to `~/code/.swarm/<task-id>.json` (mirrored to `<repo>/.swarm/<task-id>.json`, git-excluded).
4. Respawns the 4-pane `tmux` wall (`lead`, `worker1`, `worker2`, `shell`) in-place without destroying the session.

## 2. Failover & Model Options (Windows + WSL2)

- **Default hybrid model**: `fallback/builder` (`@erikenz/pi-model-fallback`) — `moonshot/kimi-k3.1-pro` -> `ollama/qwen3.8:27b` -> `ollama/qwen3.5:9b` with 30-minute cooldown (`1800000` ms). Check via `/fallback` or clear via `/fallback reset`.
- **Free Mode (`/free` or `PI_FREE_MODE=1`)**: `extensions/local-templates/free-mode.ts` selects `fallback/free` (`ollama/qwen3.8:27b` -> `ollama/qwen3.5:9b`) and shows `FREE $0`. See [[Model Routing & Free Mode|Model-Routing-and-Free-Mode]] for guardrail limits.
- **Single Windows Ollama**: `OLLAMA_KEEP_ALIVE=30m`, shared with WSL2 over mirrored networking (`http://localhost:11434`).

## 3. Quick Rollback

```bash
# Inside WSL: revert repo to pre-dispatch checkpoint tag
git -C ~/code/<repo> reset --hard checkpoint/<task-id>-<timestamp>

# Stop tmux swarm & remove clean worktrees (branches preserved)
~/pi-swarm.sh kill-all
~/pi-swarm.sh cleanup ~/code/<repo> <task-id>
```
