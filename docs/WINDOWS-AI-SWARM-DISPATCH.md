# Windows AI -> WSL2 Pi Swarm Dispatch Guide (v2)

> **Audience**: Any AI assistant running on Brian's Windows Legion laptop (Antigravity, Windows Pi, PyCharm AI, Claude, Codex, Muse).
> **Goal**: Brian chats with **one AI on Windows**, and that AI orchestrates, dispatches, monitors, and collects results from the **v2 4-pane WSL2 Ubuntu `tmux` Pi Swarm** automatically.

---

## 1. Architecture at a Glance

- **Orchestrator (You, on Windows)**: Talk to Brian, break work into isolated tasks, dispatch into WSL2 via `scripts\swarm.ps1` (or the `pi-swarm-voice` MCP App), monitor progress, verify diffs/tests, and present the Merge Recommendation for Brian's approval.
- **Execution Swarm (WSL2 Ubuntu `tmux` session `pi`)**:
  - Runs native Linux Pi (`1.10.0`) on fast WSL ext4 (**`~/code/`**, with backward-compatible support for legacy `~/repos/` checkouts).
  - **Window 0 (`pi:wall`)**: 4-pane live terminal wall tagged with immutable `@pi_role` pane options (`lead`, `worker1`, `worker2`, `shell`).
    - **`lead`** runs with `--exclude-tools write,edit` + `PI_LEAD_STRICT=1` in Swarm Task Mode (opt-out: `PI_LEAD_ALLOW_EDITS=1`), guaranteeing it plans, delegates, and reviews instead of hoarding code solo.
    - **`worker1`** builds & tests in real git worktree `~/code/.worktrees/<repo>/<task>-worker1` (branch `pi/<task>-worker1`).
    - **`worker2`** reviews & writes docs in real git worktree `~/code/.worktrees/<repo>/<task>-worker2` (branch `pi/<task>-worker2`).
    - **`shell`** runs raw bash tests, linters, and `git diff`.
  - **Window 1 (`pi:ops`)**: Live 5-second ops summary (panes, Ollama VRAM, `.swarm/*.json` states).
  - **Background Queue Supervisor**: `supervisor/pi-supervisor.sh` + `pi-supervisor.timer` executes queued JSON tasks headlessly (`pi --no-session -p`) with `PI_MAX_PARALLEL=2`, timeouts, and `claimed/ -> done/ | failed/` lifecycle.
- **Model Routing & Safety**:
  - **Hybrid Mode**: `fallback/builder` (`moonshot/kimi-k3.1-pro` -> `ollama/qwen3.8:27b` -> `ollama/qwen3.5:9b`, 30m cooldown) on `lead`/`worker2`, `ollama/qwen3.5:9b` on `worker1`, shared **`$0.50`/task** budget cap enforced by `damage-control.ts` across `.swarm/<task>.json`.
  - **Free Mode**: `mode=free`, `budget=0`, `PI_FREE_MODE=1` — shares warm `ollama/qwen3.5:9b` (~6.1 GB VRAM) across parallel panes at **`$0.00`** with hard cloud blocking (`free-mode.ts`).
  - `MOONSHOT_API_KEY` stays strictly in Windows User env and forwards via `WSLENV=MOONSHOT_API_KEY` (with `/run/WSL/*_interop` auto-discovery).

---

## 2. Quick Dispatch Commands (`scripts\swarm.ps1`)

Use `C:\Users\sumow\PycharmProjects\pi-legion-setup\scripts\swarm.ps1`. It handles PowerShell -> bash quoting, `WSLENV`, `@pi_role` routing, and v2 Swarm Task Mode safely:

```powershell
$Swarm = "C:\Users\sumow\PycharmProjects\pi-legion-setup\scripts\swarm.ps1"

# 1. Check swarm status, Ollama VRAM, wall panes, and .swarm state files
powershell -NoProfile -ExecutionPolicy Bypass -File $Swarm status

# 2. Ensure the 4-pane tmux swarm session ('pi') is running (or re-tag @pi_role)
powershell -NoProfile -ExecutionPolicy Bypass -File $Swarm start
powershell -NoProfile -ExecutionPolicy Bypass -File $Swarm tag-panes

# 3. List git repos available on fast WSL ext4 (~/code/ + legacy ~/repos/)
powershell -NoProfile -ExecutionPolicy Bypass -File $Swarm repos

# 4. Initialize a full Swarm Task in-place (checkpoint tag + wt1/wt2 worktrees + v2 .swarm JSON + 0% respawn)
#    Free Mode ($0.00):
powershell -NoProfile -ExecutionPolicy Bypass -File $Swarm job-init `
  -Repo "~/code/my-project" -TaskId "feat-cli" -Mode free -Budget 0 `
  -Purpose "Build CLI tool with unit tests and README"

#    Hybrid Mode ($0.50 cap; positional shorthand via dispatch):
powershell -NoProfile -ExecutionPolicy Bypass -File $Swarm dispatch ~/code/my-project feat-cli "Build CLI tool"

# 5. Delegate subtasks directly to @pi_role panes (updates .swarm/<task>.json atomically)
powershell -NoProfile -ExecutionPolicy Bypass -File $Swarm delegate -Role worker1 -TaskId "feat-cli" `
  -Prompt "Implement cli.py and unit tests in wt1, run unittest, and commit to pi/feat-cli-worker1."
powershell -NoProfile -ExecutionPolicy Bypass -File $Swarm delegate -Role worker2 -TaskId "feat-cli" `
  -Prompt "Review worker1 diff and write README examples in wt2, then commit to pi/feat-cli-worker2."
powershell -NoProfile -ExecutionPolicy Bypass -File $Swarm delegate -Role shell -TaskId "feat-cli" `
  -Prompt "python3 -m unittest discover -v"

# 6. Peek live pane output or send ad-hoc follow-ups by role (lead|worker1|worker2|worker3|shell|ops)
powershell -NoProfile -ExecutionPolicy Bypass -File $Swarm peek worker1 -Lines 80
powershell -NoProfile -ExecutionPolicy Bypass -File $Swarm send lead "Check worker1 and worker2 commits, then run job-done."

# 7. Inspect .swarm/<task>.json state or finalize task (NEVER merges)
powershell -NoProfile -ExecutionPolicy Bypass -File $Swarm state -TaskId "feat-cli"
powershell -NoProfile -ExecutionPolicy Bypass -File $Swarm job-done -TaskId "feat-cli" `
  -Purpose "All tests pass on worker1 + README reviewed on worker2; ready for Brian to merge."

# 8. Human-only interactive merge gate (opens TTY prompt for Brian — refuses if PI_ROLE is set)
powershell -NoProfile -ExecutionPolicy Bypass -File $Swarm approve-merge -TaskId "feat-cli" -Cleanup

# 9. Queue a headless background task for pi-supervisor.sh
powershell -NoProfile -ExecutionPolicy Bypass -File $Swarm queue `
  -Repo "~/code/my-project" -TaskId "refactor-parser" -Mode free -Model "ollama/qwen3.5:9b" `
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
3. **Never send English prose to `shell`**: `shell` is raw `bash` — send only valid shell commands.
4. **Never run `nano` or interactive TUI commands inside non-TTY agent calls.**
5. **Never echo, print, log, or write `$MOONSHOT_API_KEY` or any secret.**

---

## 4. Watching the Live `tmux` Wall

- **Windows Terminal**: `.\scripts\swarm.ps1 attach` (or click **Open WT Wall** in Pi Swarm Voice)
- **Inside `tmux`**:
  - `Ctrl-b z` — zoom/unzoom the active pane
  - `Ctrl-b` + arrow keys — switch panes (`lead`, `worker1`, `worker2`, `shell`)
  - `Ctrl-b w` — switch between `wall` and `ops` windows
  - `Ctrl-b d` — detach (agents keep running in the background)
