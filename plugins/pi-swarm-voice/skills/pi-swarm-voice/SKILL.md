---
name: pi-swarm-voice
description: Control and monitor the Pi Legion WSL2 tmux multi-agent coding swarm via the Pi Swarm Voice MCP App dashboard. Use when the user asks to open Pi Swarm Voice, dispatch tasks to lead/worker1/worker2/shell, inspect tmux pane snapshots, switch model chains (Kimi -> Qwen 27B -> Qwen 9B), check Ollama VRAM, or launch Windows Terminal tabs for the swarm.
---

# Pi Swarm Voice

Use the `pi-swarm-voice_pi-swarm-voice` MCP server tools to open the interactive Pi Swarm Voice dashboard and manage Brian's local Pi Legion multi-agent coding swarm in WSL2 Ubuntu (`tmux` session `pi`).

## Available MCP Tools

- `open_swarm_dashboard`: Opens the full Pi Swarm Voice UI in the side pane or global sidebar view with live pane snapshots, voice/Win+H dispatch console, model routing, and Windows Terminal controls.
- `get_swarm_snapshot`: Captures fresh point-in-time snapshots of `lead`, `worker1`, `worker2`, and `shell`, plus Windows Ollama VRAM load (`http://localhost:11434`), `.swarm/*.json` states, git worktrees, and dispatch log.
- `dispatch_task`: Parses natural `<window>, <task>` (or explicit `target`) and optional `/model` switch (`fallback/builder`, `moonshot/kimi-k3.1-pro`, `ollama/qwen3.8:27b`, `ollama/qwen3.5:9b`, `fallback/free`), sends to tmux, verifies by re-capturing the target pane, and records honest confirmed-only status with PowerShell/tmux fallbacks.
- `send_pane_control`: Starts the swarm (`start_swarm`), starts a New Project with wiped 0% context (`new_project` with `scope: "lead"` or `"all"` and optional `projectName`), interrupts a pane (`interrupt_pane` with `Ctrl-C`), or stops the session (`kill_swarm`).
- `open_windows_terminal`: Launches Windows Terminal (`wt.exe`) attached to the 4-pane wall or multi-tab layout (`wall`, `ops`, `shell`).
- `update_settings`: Persists connection mode (`local-wsl` or `ssh-tailscale`), WSL distro/user, SSH host, tmux session, auto-refresh interval, budget cap, and Ollama URL.

## Honesty & Safety Guardrails

1. **Confirmed-only status**: Never claim a dispatch is confirmed unless the tool returned `confirmed` after capturing the target pane.
2. **Snapshots, not live stream**: Always be transparent that terminal wall views are refreshed point-in-time `tmux capture-pane` captures, not a live PTY stream.
3. **12 GB VRAM discipline**: On the Legion RTX 5070 Ti (12 GB VRAM), avoid running `qwen3.8:27b` and `qwen3.5:9b` in parallel; prefer `qwen3.5:9b` for `worker1` fast execution and queue `27b` for heavy/offline review.
4. **No secrets**: Never print or log `MOONSHOT_API_KEY`; only check whether it is present in the environment.
5. **Destructive actions**: Confirm with the user before dispatching destructive commands (`rm -rf`, `git push`, `git reset --hard`, `kill-all`).
