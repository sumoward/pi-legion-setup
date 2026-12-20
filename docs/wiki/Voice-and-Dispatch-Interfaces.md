# Voice & Dispatch Interfaces

Pi in WSL2 is the execution layer; multiple dispatchers let you control the swarm by voice, chat, PowerShell, or GitHub automation without exposing inbound ports.

## 1. Pi Swarm Voice (Bundled Antigravity MCP App & Muse Space)

- **Version-Controlled Plugin (`plugins/pi-swarm-voice/`)**: Complete TypeScript + Bun MCP App dashboard synced & built into `~/.gemini/config/plugins/pi-swarm-voice` via:
  ```powershell
  .\scripts\06-install-voice-plugin.ps1
  ```
- **MCP Tools**: `open_swarm_dashboard`, `get_swarm_snapshot`, `dispatch_task` (Single Pane), `dispatch_swarm_task` (Swarm Task Mode with Option B direct multi-role fan-out), `send_pane_control` (including New Project 0% context wipe), `open_windows_terminal`, `update_settings`, `poll_live_pane`, and `send_live_keys`.
- **Natural Window + Task Parsing**: Speak or type `"worker one, run the tests"` or `"lead: review the diff"` to target `lead`, `worker1`, `worker2`, or `shell` in `tmux` session `pi` via immutable `@pi_role` pane options.
- **Voice Input, Local Whisper (`127.0.0.1:8765`) & `Win+H`**: Uses Web Speech API (`en-IE -> en-GB -> en-US`) where allowed. The optional **Windows-native local Whisper service + AutoHotkey v2 hold-to-talk hotkey** (`Right Ctrl` / `F13`, `Esc` cancel, no auto-send) is designed to work alongside Ollama 9B in Mode A. Whisper was off while Basalt served during Muse's dated check; the A–E switches and device dictation are not verified. Use OS `Win+H` or typing if the local service is unavailable. See the [Whisper guide](https://github.com/sumoward/pi-legion-setup/blob/main/docs/WHISPER-DICTATION.md).
- **Honesty Guardrails**:
  - Dispatch status is marked `CONFIRMED` **only** after re-capturing the target pane (stale dispatches >5m old are reaped automatically).
  - Terminal wall views are clearly labeled as point-in-time `tmux capture-pane` snapshots, with a red **`CAPTURE STALE`** banner when outdated and an amber **`LEAD SOLO — NOT SPREAD`** banner if workers are idle.
  - Auto-refresh requests metadata without new scrollback and labels unchanged previews **NOT CAPTURED**. **Refresh Wall** captures again; a dispatch receipt requires fresh output, not cached text.
  - Every dispatch provides clean copy-paste PowerShell and `tmux` fallback commands.

The meeting recorder now deduplicates identical batch audio before uploading it to local Whisper. The dedupe and Monitor refresh/receipt changes are mock-tested only; follow the [operator tooling runbook](https://github.com/sumoward/pi-legion-setup/blob/main/docs/OPERATOR-TOOLING-RUNBOOK.md) for host acceptance.

## 2. Windows AI -> WSL2 Dispatcher (`scripts/swarm.ps1`)

Any Windows-side AI (Antigravity, Windows Pi, PyCharm AI) or terminal user can orchestrate the v2 4-pane WSL2 swarm directly from PowerShell:

```powershell
# Status & workspace repos (~/code canonical + ~/repos compat)
.\scripts\swarm.ps1 status
.\scripts\swarm.ps1 repos

# Launch Swarm Task Mode (Free $0 or Hybrid $0.50)
.\scripts\swarm.ps1 job-init -Repo "~/code/my-repo" -TaskId "task-01" -Mode free -Budget 0 -Purpose "Implement feature X"
.\scripts\swarm.ps1 dispatch ~/code/my-repo task-01 "Implement feature X"

# Delegate, peek, send follow-ups, finalize & human-only merge gate
.\scripts\swarm.ps1 delegate -Role worker1 -TaskId "task-01" -Prompt "Build feature X and unit tests in wt1"
.\scripts\swarm.ps1 peek worker1 -Lines 80
.\scripts\swarm.ps1 send lead "Check worker1 commit and run job-done"
.\scripts\swarm.ps1 job-done -TaskId "task-01" -Purpose "All tests pass; ready for Brian"
.\scripts\swarm.ps1 approve-merge -TaskId "task-01" -Cleanup
```

See [docs/WINDOWS-AI-SWARM-DISPATCH.md](https://github.com/sumoward/pi-legion-setup/blob/main/docs/WINDOWS-AI-SWARM-DISPATCH.md) for the full playbook.

## 3. Cloud AI -> Legion via GitHub Actions (`legion-wsl`)

A self-hosted GitHub Actions runner (`legion-wsl`) running inside WSL2 pulls jobs outbound from GitHub — zero open inbound ports required.

- **Public-Repo Security Gate**: `.github/workflows/pi-swarm-dispatch.yml` requires **both** `github.actor == 'sumoward'` **and** (`workflow_dispatch` OR `issues` labeled `run-pi-swarm` authored by `sumoward`). Third-party issues cannot trigger execution.
- Uses random `$GITHUB_OUTPUT` delimiters and transient `GIT_ASKPASS`. The local job requests `local_profile` (`basalt` by default or `ollama`), uses the isolated runner, and holds when the selected backend is not ready. It does not switch engines or fall back to cloud.
- Bridged by `wsl/pi-github-dispatch.sh`. See [docs/CLOUD-AI-PI-DISPATCH.md](https://github.com/sumoward/pi-legion-setup/blob/main/docs/CLOUD-AI-PI-DISPATCH.md).

## 4. Background Queue & Headless Supervisor

`~/pi-supervisor.sh` claims queued JSON tasks with on-disk worker leases, runs them headlessly in isolated worktrees, and refills slots as workers finish. Submit from WSL with `~/pi-supervisor.sh submit < task.json` or from Windows with `scripts/swarm.ps1 queue -LocalProfile basalt` and the task arguments. An unavailable profile stays queued as `profile_unavailable`.

- The queue owner can `pause`, `drain`, `cancel`, or `resume` with a reason. Pause and drain stop new claims, not submissions. Drain waits for existing jobs and stays paused. Cancel only affects the targeted queue job; it leaves unrelated panes, worktrees and logs alone.
- Only a classified pre-delivery transport failure retries, only for `"idempotent": true`, with at most two retries (2s, then 4s). Verification failures, timeouts and ambiguous outcomes do not retry automatically. Check `status`, `report`, and the preserved attempt receipts.

The routing, leases and controls are mock-tested only. See the [supervisor guide](https://github.com/sumoward/pi-legion-setup/blob/main/docs/SCHEDULING-SUPERVISOR.md) for live acceptance.
