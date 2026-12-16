# Voice & Dispatch Interfaces

Pi in WSL2 is the execution layer; multiple dispatchers let you control the swarm by voice, chat, or GitHub automation without exposing inbound ports.

## 1. Pi Swarm Voice (Antigravity MCP App & Muse Space)

- **Antigravity Plugin (`pi-swarm-voice`)**: Local MCP App dashboard with `open_swarm_dashboard`, `get_swarm_snapshot`, `dispatch_task`, `send_pane_control`, `open_windows_terminal`, and `update_settings`.
- **Muse Web Space (`pi-swarm-voice`)**: Voice/control dashboard reaching the Legion over Tailscale SSH.
- **Natural Window + Task Parsing**: Speak or type `"worker one, run the tests"` or `"lead: review the diff"` to target `lead`, `worker1`, `worker2`, or `shell` in tmux session `pi`.
- **Voice Input & `Win+H`**: Uses Web Speech API (`en-IE -> en-GB -> en-US`) where allowed and automatically falls back to OS-level **Windows dictation (`Win+H`)** when sandboxed iframes block microphone access.
- **Honesty Guardrails**:
  - Dispatch status is marked `CONFIRMED` **only** after re-capturing the target pane.
  - Terminal wall views are clearly labeled as point-in-time `tmux capture-pane` snapshots, not a live PTY stream.
  - Every dispatch provides clean copy-paste PowerShell and `tmux` fallback commands.

## 2. Windows AI -> WSL2 Dispatcher (`scripts/swarm.ps1`)

Any Windows-side AI (Antigravity, Windows Pi, PyCharm AI) can orchestrate the WSL2 swarm directly from PowerShell:

```powershell
.\scripts\swarm.ps1 status
.\scripts\swarm.ps1 dispatch ~/code/my-repo task-01 "Implement feature X"
```

See [docs/WINDOWS-AI-SWARM-DISPATCH.md](https://github.com/sumoward/pi-legion-setup/blob/main/docs/WINDOWS-AI-SWARM-DISPATCH.md) for the full playbook.

## 3. Cloud / Devin -> Legion via GitHub Actions (`legion-wsl`)

A self-hosted GitHub Actions runner (`legion-wsl`) running inside WSL2 pulls jobs outbound from GitHub — zero open inbound ports required.

- Trigger via **GitHub Issue** with the `run-pi-swarm` label, or via **`workflow_dispatch`** (`.github/workflows/pi-swarm-dispatch.yml`).
- Bridged by `wsl/pi-github-dispatch.sh`.
- See [docs/DEVIN-PI-DISPATCH.md](https://github.com/sumoward/pi-legion-setup/blob/main/docs/DEVIN-PI-DISPATCH.md) for setup and usage.

## 4. Background Queue & Supervisor

`supervisor/pi-supervisor.sh` + `supervisor/systemd/pi-supervisor.timer` processes queued JSON tasks from `~/pi-queue/` and writes logs to `~/pi-logs/`. See [docs/SCHEDULING-SUPERVISOR.md](https://github.com/sumoward/pi-legion-setup/blob/main/docs/SCHEDULING-SUPERVISOR.md).
