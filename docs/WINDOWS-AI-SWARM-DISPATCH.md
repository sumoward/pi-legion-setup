# Windows AI -> WSL2 Pi Swarm Dispatch Guide

> **Audience**: Any AI assistant running on Brian's Windows Legion laptop (Windows Pi, Antigravity, PyCharm AI, Claude, Codex, Devin, Muse).
> **Goal**: Brian chats with **one AI on Windows**, and that AI orchestrates, spawns, monitors, and collects results from the **WSL2 Ubuntu `tmux` Pi Swarm** automatically.

---

## Architecture at a Glance

- **Orchestrator (You, on Windows)**: Talk to Brian, break work into isolated tasks, dispatch them into WSL2, monitor progress, inspect diffs/tests, and report back cleanly.
- **Execution Swarm (WSL2 Ubuntu `tmux` session `pi`)**:
  - Runs native Linux Pi (`1.10.0`) on fast WSL ext4 (`~/repos/`).
  - One Pi agent per `tmux` window (`agent-<task-id>`), each isolated in its own git worktree (`~/repos/.worktrees/<repo>/<task-id>`) and branch (`pi/<task-id>`).
  - **Concurrency cap**: Default `PI_MAX_PARALLEL=2` (respects 12 GB RTX 5070 Ti VRAM / 64 GB RAM).
  - **Supervisor timer**: `pi-supervisor.timer` (systemd) polls `~/pi-queue/queued/*.json` every 10 minutes automatically.
- **Model Routing (Kimi-first with automatic Ollama fallback)**:
  - Default model on both Windows Pi and WSL Pi: **`fallback/builder`**
  - Failover chain: `moonshot/kimi-k3.1-pro` -> `ollama/qwen3.8:27b` -> `ollama/qwen3.5:9b`
  - 30-minute cooldown on `429` / quota / balance / overload errors (`@erikenz/pi-model-fallback`).
  - `MOONSHOT_API_KEY` is forwarded into WSL from Windows User env via `WSLENV=MOONSHOT_API_KEY` (never print, echo, or store the key in any file).
  - For bulk or budget-sensitive local-only runs, pass `-Model "ollama/qwen3.5:9b"` or `"ollama/qwen3.8:27b"`.
- **Single Windows Ollama**: Both Windows and WSL share the single Windows Ollama instance at `http://localhost:11434/v1` (WSL2 mirrored networking).

---

## Quick Dispatch Commands (Run from Windows PowerShell)

Use the repo's Windows dispatcher script (`C:\Users\sumow\PycharmProjects\pi-legion-setup\scripts\swarm.ps1`). It handles WSL quoting, `WSLENV`, worktree creation, and `tmux` targeting safely.

```powershell
$Swarm = "C:\Users\sumow\PycharmProjects\pi-legion-setup\scripts\swarm.ps1"

# 1. Check swarm status, Ollama connectivity, active agents, and queue counts
powershell -NoProfile -ExecutionPolicy Bypass -File $Swarm status

# 2. Ensure the tmux swarm session ('pi') is running (ops dashboard + main window)
powershell -NoProfile -ExecutionPolicy Bypass -File $Swarm start

# 3. List git repos available on fast WSL ext4 (~/repos/)
powershell -NoProfile -ExecutionPolicy Bypass -File $Swarm repos

# 4. Spawn an isolated Pi agent in its own git worktree & branch AND send its initial task prompt
powershell -NoProfile -ExecutionPolicy Bypass -File $Swarm spawn `
  -Repo "~/repos/my-project" `
  -TaskId "feat-auth-tests" `
  -Model "fallback/builder" `
  -Purpose "Add auth unit tests" `
  -Prompt "Add comprehensive unit tests for authentication, run the test suite, and report the exact results."

# 5. Inspect live terminal output from a running swarm agent (without attaching interactively)
powershell -NoProfile -ExecutionPolicy Bypass -File $Swarm peek -TaskId "feat-auth-tests" -Lines 80

# 6. Send a follow-up instruction to a running swarm agent (or to the 'main' window)
powershell -NoProfile -ExecutionPolicy Bypass -File $Swarm send `
  -TaskId "feat-auth-tests" `
  -Prompt "Fix the failing edge case and re-run tests."

# 7. Queue a task for the background supervisor (auto-dispatched when a concurrency slot is free)
powershell -NoProfile -ExecutionPolicy Bypass -File $Swarm queue `
  -Repo "~/repos/my-project" `
  -TaskId "refactor-parser" `
  -Model "ollama/qwen3.5:9b" `
  -Purpose "Refactor CSV parser and add tests"

# 8. View recent agent & supervisor logs
powershell -NoProfile -ExecutionPolicy Bypass -File $Swarm logs

# 9. Stop a finished agent window (preserves git worktree & branch pi/<task-id>)
powershell -NoProfile -ExecutionPolicy Bypass -File $Swarm stop -TaskId "feat-auth-tests"

# 10. Clean up a finished worktree (refuses if uncommitted changes; preserves branch)
powershell -NoProfile -ExecutionPolicy Bypass -File $Swarm cleanup -Repo "~/repos/my-project" -TaskId "feat-auth-tests"
```

---

## Direct `wsl.exe` Rules (If Not Using `swarm.ps1`)

If you invoke `wsl.exe` directly from Windows PowerShell 5.1:

1. **Always use `wsl -d Ubuntu -e bash -lc '...'`** (NOT `wsl -- bash -lc`), so Windows/PowerShell does not re-parse or mangle quotes.
2. **Never put repos on `/mnt/c`** for swarm agents. Clone repos into `~/repos/<name>` on WSL ext4 first (`pi-worktree.sh` refuses `/mnt/c` for speed and file-locking safety).
3. **Never run `nano` or interactive TUI commands inside non-TTY agent calls.**
4. **Never echo, print, log, or write `$MOONSHOT_API_KEY` or any secret.**

---

## Standard Single-AI Orchestration Workflow

When Brian says *"Use the swarm to do X and Y"*:

1. **Check status & repos**: Run `swarm.ps1 status` and `swarm.ps1 repos`. If the target repo is only on Windows (`C:\Users\sumow\PycharmProjects\...`), clone its GitHub remote into WSL `~/repos/<name>` first.
2. **Split into independent tasks**: Assign each task a short kebab-case `-TaskId` (max 20 chars) and keep at most 2 concurrent agents (`PI_MAX_PARALLEL=2`). Queue extra tasks with `swarm.ps1 queue`.
3. **Spawn & prompt**: Call `swarm.ps1 spawn -Repo ... -TaskId ... -Purpose ... -Prompt ...`.
4. **Monitor**: Poll progress periodically using `swarm.ps1 peek -TaskId <id>` and `swarm.ps1 status`.
5. **Verify before reporting**: Inspect the agent's git branch (`pi/<task-id>`) and test output in WSL (`wsl -d Ubuntu -e bash -lc 'git -C ~/repos/.worktrees/<repo>/<task-id> status -sb && git -C ~/repos/.worktrees/<repo>/<task-id> diff --stat'`).
6. **Human approval gate**: Never force-push, merge PRs, push directly to `main`, publish packages, or spend money without Brian's explicit approval (`damage-control.ts` is active in both Windows Pi and WSL Pi).

---

## Letting Brian Watch the Live `tmux` Swarm

Brian can watch all running agents live at any time:
- **In Windows Terminal**: `wsl -d Ubuntu -e bash -lc "~/pi-swarm.sh start"`
- **Inside `tmux`**:
  - `Ctrl-b w` — list & switch between `ops`, `main`, and `agent-*` windows
  - `Ctrl-b n` / `Ctrl-b p` — next / previous window
  - `Ctrl-b d` — detach (agents keep running in the background)
  - Mouse scrolling and clicking tabs are enabled.
