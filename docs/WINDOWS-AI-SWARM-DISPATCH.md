# Windows AI -> WSL2 Pi Swarm Dispatch Guide

> **Audience**: Any AI assistant running on Brian's Windows Legion laptop (Antigravity, Windows Pi, PyCharm AI, Claude, Codex, Muse).
> **Goal**: Brian chats with **one AI on Windows**, and that AI dispatches, monitors, and collects results from the WSL2 swarm. Brian retains merge approval.

---

## 1. Architecture at a Glance

- **Orchestrator (You, on Windows)**: Talk to Brian, break work into isolated tasks, dispatch into WSL2 via `scripts\swarm.ps1` (or the `pi-swarm-voice` MCP App), monitor progress, verify diffs/tests, and present the Merge Recommendation for Brian's approval.
- **Execution Swarm (WSL2 Ubuntu `tmux` session `pi`)**:
  - Runs native Linux Pi (`1.10.0`) on fast WSL ext4 (**`~/code/`**, with backward-compatible support for legacy `~/repos/` checkouts).
  - **Window 0 (`pi:wall`)**: Lead, three workers, and a plain shell tagged with immutable `@pi_role` options. Start a new wall with `PI_WORKER_COUNT=2` for the legacy four-pane layout.
    - **`lead`** runs with `--exclude-tools write,edit` + `PI_LEAD_STRICT=1` in Swarm Task Mode (opt-out: `PI_LEAD_ALLOW_EDITS=1`), guaranteeing it plans, delegates, and reviews instead of hoarding code solo.
    - **`worker1`** builds & tests in real git worktree `~/code/.worktrees/<repo>/<task>-worker1` (branch `pi/<task>-worker1`).
    - **`worker2`** reviews & writes docs in real git worktree `~/code/.worktrees/<repo>/<task>-worker2` (branch `pi/<task>-worker2`).
    - **`worker3`** is an additional interactive builder; it does not own a structured stage.
    - **`shell`** runs raw bash tests, linters, and `git diff`.
  - **Window 1 (`pi:ops`)**: Live 5-second ops summary (panes, Ollama VRAM, `.swarm/*.json` states).
  - **Background Queue Supervisor**: `supervisor/pi-supervisor.sh` + `pi-supervisor.timer` executes queued JSON tasks headlessly (`pi --no-session -p`) with `PI_MAX_PARALLEL=2`, timeouts, and `claimed/ -> done/ | failed/` lifecycle.
- **Model Routing & Safety**:
  - **Hybrid Mode**: `fallback/builder` (`moonshot/kimi-k3.1-pro` -> `ollama/qwen3.8:27b` -> `ollama/qwen3.5:9b`, 30m cooldown) on `lead`/`worker2`, `ollama/qwen3.5:9b` on `worker1`, shared **`$0.50`/task** budget cap enforced by `damage-control.ts` across `.swarm/<task>.json`.
  - **Structured jobs**: Require `mode=free` and zero budget. The WSL isolated runner checks the selected resident profile (Basalt by default; Ollama explicitly) without switching engines or falling back to cloud. The interactive hybrid route above does not apply to structured jobs.
  - `MOONSHOT_API_KEY` stays strictly in Windows User env and forwards via `WSLENV=MOONSHOT_API_KEY` (with `/run/WSL/*_interop` auto-discovery).

---

## 2. Quick Dispatch Commands (`scripts\swarm.ps1`)

Use `C:\Users\sumow\PycharmProjects\pi-legion-setup\scripts\swarm.ps1` for interactive pane commands and structured jobs. Structured stages run headlessly, without respawning the wall; see [the handoff runbook](QUEUE-GATES.md).

```powershell
$Swarm = "C:\Users\sumow\PycharmProjects\pi-legion-setup\scripts\swarm.ps1"

# 1. Check swarm status, Ollama VRAM, wall panes, and .swarm state files
powershell -NoProfile -ExecutionPolicy Bypass -File $Swarm status

# 2. Ensure the tmux swarm session ('pi') is running (or re-tag @pi_role)
powershell -NoProfile -ExecutionPolicy Bypass -File $Swarm start
powershell -NoProfile -ExecutionPolicy Bypass -File $Swarm tag-panes

# 3. List git repos available on fast WSL ext4 (~/code/ + legacy ~/repos/)
powershell -NoProfile -ExecutionPolicy Bypass -File $Swarm repos

# 4. Initialize a free structured job (checkpoint, one writable worktree, v3 state)
powershell -NoProfile -ExecutionPolicy Bypass -File $Swarm job-init `
  -Repo "~/code/my-project" -TaskId "feat-cli" -Mode free -Budget 0 `
  -Purpose "Build CLI tool with unit tests and README"

#    Alternatively, dispatch is shorthand for free, zero-budget initialization:
# powershell -NoProfile -ExecutionPolicy Bypass -File $Swarm dispatch ~/code/my-project feat-cli "Build CLI tool"

# 5. Run headless stages; commit worker1's changes before freezing the candidate
powershell -NoProfile -ExecutionPolicy Bypass -File $Swarm delegate -Role lead -TaskId "feat-cli" `
  -Prompt "Plan the CLI and its tests."
powershell -NoProfile -ExecutionPolicy Bypass -File $Swarm delegate -Role worker1 -TaskId "feat-cli" `
  -Prompt "Implement cli.py, docs, and unit tests in the candidate worktree."
# The operator commits worker1's changes in the worktree shown by state.
powershell -NoProfile -ExecutionPolicy Bypass -File $Swarm job-freeze -TaskId "feat-cli"
# Review and test run in separate snapshots and must both pass for this SHA.
powershell -NoProfile -ExecutionPolicy Bypass -File $Swarm delegate -Role worker2 -TaskId "feat-cli" `
  -Prompt "Independently review the frozen candidate."
& $Swarm delegate -Role shell -TaskId "feat-cli" `
  -Prompt '["python3","-m","unittest","discover","-v"]'

# 6. Peek live pane output or send ad-hoc follow-ups (not structured stages)
powershell -NoProfile -ExecutionPolicy Bypass -File $Swarm peek worker1 -Lines 80
powershell -NoProfile -ExecutionPolicy Bypass -File $Swarm send worker3 "Check the interactive build logs."

# 7. Inspect .swarm/<task>.json state or finalize task (NEVER merges)
powershell -NoProfile -ExecutionPolicy Bypass -File $Swarm state -TaskId "feat-cli"
powershell -NoProfile -ExecutionPolicy Bypass -File $Swarm job-done -TaskId "feat-cli" `
  -Purpose "Review and test receipts pass; ready for Brian to approve."

# 8. Human-only interactive merge gate (opens TTY prompt for Brian — refuses if PI_ROLE is set)
powershell -NoProfile -ExecutionPolicy Bypass -File $Swarm approve-merge -TaskId "feat-cli" -Cleanup

# 9. Queue a headless background task for pi-supervisor.sh
powershell -NoProfile -ExecutionPolicy Bypass -File $Swarm queue `
  -Repo "~/code/my-project" -TaskId "refactor-parser" -LocalProfile basalt `
  -Purpose "Refactor CSV parser" -Prompt "Refactor CSV parser cleanly and add edge-case unit tests." `
  -AcceptanceCriteria @("All existing tests pass", "New edge-case tests added")

# 10. View logs, stop extra agent-* windows, or clean up finished worktrees
powershell -NoProfile -ExecutionPolicy Bypass -File $Swarm logs
powershell -NoProfile -ExecutionPolicy Bypass -File $Swarm cleanup -Repo "~/code/my-project" -TaskId "feat-cli"
```

---

## 3. Direct `wsl.exe` Rules (If Not Using `swarm.ps1`)

1. **Always use `wsl -d Ubuntu -e bash -lc '...'`** (NOT `wsl -- bash -lc`) so Windows PowerShell 5.1 does not mangle quotes.
2. **Never put agent repos on `/mnt/c`**: clone or initialize repos under `~/code/<name>` on WSL ext4 (`pi-worktree.sh` refuses `/mnt/c`).
3. **Use the right shell input**: Interactive `send shell` sends to raw Bash; structured `delegate shell` takes a JSON argument array.
4. **Never run `nano` or interactive TUI commands inside non-TTY agent calls.**
5. **Never echo, print, log, or write `$MOONSHOT_API_KEY` or any secret.**

---

## 4. Watching the Live `tmux` Wall

- **Windows Terminal**: `.\scripts\swarm.ps1 attach` (or click **Open WT Wall** in Pi Swarm Voice)
- **Inside `tmux`**:
  - `Ctrl-b z` — zoom/unzoom the active pane
  - `Ctrl-b` + arrow keys — switch panes (`lead`, `worker1`, `worker2`, `worker3` if present, `shell`)
  - `Ctrl-b w` — switch between `wall` and `ops` windows
  - `Ctrl-b d` — detach (agents keep running in the background)
