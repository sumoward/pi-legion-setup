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
  - **Lead plans; operator delegates**: The sandboxed lead proposes assignments and a merge recommendation. Run host-side delegation and completion as the operator; sandboxed workers edit in `/workspace` and report changes for the operator to commit.
  - **Stale Branch Reset (`--fresh`)**: Pass `--fresh` to cleanly reset an existing worktree/branch to `base_branch` (refuses with exit code `2` if uncommitted or unmerged commits would be lost).
- **`delegate`**: Atomically updates `.swarm/<task>.json` and routes the subtask to the resolved `@pi_role` pane.
- **`job-done`**: Records worker commit hashes and marks `status='done'` with `merge_approved=false` (never auto-merges or pushes).
- **`approve-merge`**: Human-only interactive merge gate (`exit 4` if `PI_ROLE` is set). Displays `git log` and `git diff --stat` for `worker1` and `worker2`, prompts `[y/N]` directly on `/dev/tty`, merges `--no-ff` into the base branch, sets `merge_approved=true` and `status="merged"`, and optionally removes clean worktrees with `--cleanup`.
- **`check-vram <model>`**: 12 GB VRAM admission guard warning when `ollama/qwen3.8:27b` is requested while `qwen3.5:9b` is actively serving another busy worker (override with `--force-27b` or `PI_FORCE_27B=1`).

### Classic Atomic Dispatch (`dispatch`)

`~/pi-swarm.sh dispatch <repo-path> <task-id> "<purpose>"` is a shorthand for `job-init` in hybrid mode at the configured budget (default `$0.50`):
1. Tags a pre-dispatch checkpoint (`checkpoint/<task-id>-<timestamp>`).
2. Creates real git worktrees under `~/code/.worktrees/<repo>/` (refusing `/mnt/c`):
   - `worker1`: branch `pi/<task-id>-worker1`
   - `worker2`: branch `pi/<task-id>-worker2`
3. Writes world-readable (`0644`) v2 state JSON to `~/code/.swarm/<task-id>.json` (mirrored to `<repo>/.swarm/<task-id>.json`, git-excluded).
4. Respawns the 4-pane `tmux` wall (`lead`, `worker1`, `worker2`, `shell`) in-place without destroying the session.

## 2. Failover & Model Options (Windows + WSL2)

- **Local wall jobs**: Use `PI_LOCAL_PROFILE=basalt` (default) or `ollama` for the already-running backend. The wall checks readiness before launching sandboxed local panes; a failed check holds the launch instead of switching engines or falling back. Free or zero-budget jobs use the resident local profile, not a paid route. See [[Model Routing & Free Mode|Model-Routing-and-Free-Mode]] for the distinction from legacy interactive failover.
- **CLI and hotkeys**: Use `swarm --check` or `swarm --json` to discover commands, then `swarm wall status`, `swarm job queue`, `swarm herdr status`, or `swarm hotkeys`. In PowerShell use `scripts/swarm-cli.ps1`. Follow the [hotkey cheat sheet](https://github.com/sumoward/pi-legion-setup/blob/main/docs/HOTKEY-CHEAT-SHEET.md); tmux and Herdr both default to Ctrl+B but use different bindings.

The resident-profile and CLI changes are mock-tested only. For live acceptance and redacted timing capture, see [[Legion Runbooks & Verification|Legion-Runbooks-and-Verification]].

## 3. Quick Rollback

```bash
# Inside WSL: revert repo to pre-dispatch checkpoint tag
git -C ~/code/<repo> reset --hard checkpoint/<task-id>-<timestamp>

# Stop tmux swarm & remove clean worktrees (branches preserved)
~/pi-swarm.sh kill-all
~/pi-swarm.sh cleanup ~/code/<repo> <task-id>
```
