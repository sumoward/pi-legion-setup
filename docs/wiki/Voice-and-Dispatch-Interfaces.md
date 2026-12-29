# Voice & Dispatch Interfaces

Pi in WSL2 is the execution layer; multiple dispatchers let you control the swarm by voice, chat, PowerShell, or GitHub automation without exposing inbound ports.

## 1. Standalone Voice Page and Bundled MCP App

Use the [standalone voice page runbook](https://github.com/sumoward/pi-legion-setup/blob/main/docs/VOICE-PAGE.md) for voice outside the Muse frame. The history server serves `http://127.0.0.1:8790/voice`; transcription uses GPU Whisper on `8765` if it is up, otherwise CPU Whisper on `8766`. This page dispatches to Herdr first and supports `worker3`. The bundled MCP app below is a separate tmux interface.

- **Version-Controlled Plugin (`plugins/pi-swarm-voice/`)**: Complete TypeScript + Bun MCP App dashboard synced & built into `~/.gemini/config/plugins/pi-swarm-voice` via:
  ```powershell
  .\scripts\06-install-voice-plugin.ps1
  ```
- **MCP Tools**: `open_swarm_dashboard`, `get_swarm_snapshot`, `dispatch_task` (interactive single pane), `dispatch_swarm_task` (initializes a structured local job and returns the operator's next WSL command; does not dispatch stages or change panes), `send_pane_control`, `open_windows_terminal`, `update_settings`, `poll_live_pane`, and `send_live_keys`.
- **Natural Window + Task Parsing**: Speak or type `"worker one, run the tests"` or `"lead: review the diff"` to target `lead`, `worker1`, `worker2`, or `shell` in `tmux` session `pi` via immutable `@pi_role` pane options.
- **Voice Input, Local Whisper (`127.0.0.1:8765`) & `Win+H`**: Uses Web Speech API (`en-IE -> en-GB -> en-US`) where allowed. The optional **Windows-native local Whisper service + AutoHotkey v2 hold-to-talk hotkey** (`Right Ctrl` / `F13`, `Esc` cancel, no auto-send) is designed to work alongside Ollama 9B in Mode A. While Basalt runs, Whisper uses the processor on `127.0.0.1:8766`; this was checked with real speech on 29 December 2026. The A–E switches and dictation from other devices are not verified. Use OS `Win+H` or typing if the local service is unavailable. See the [Whisper guide](https://github.com/sumoward/pi-legion-setup/blob/main/docs/WHISPER-DICTATION.md).
- **Honesty Guardrails**:
  - Dispatch status is marked `CONFIRMED` **only** after re-capturing the target pane (stale dispatches >5m old are reaped automatically).
  - Terminal wall views are clearly labeled as point-in-time `tmux capture-pane` snapshots, with a red **`CAPTURE STALE`** banner when outdated and an amber **`LEAD SOLO — NOT SPREAD`** banner if workers are idle.
  - Auto-refresh requests metadata without new scrollback and labels unchanged previews **NOT CAPTURED**. **Refresh Wall** captures again; a dispatch receipt requires fresh output, not cached text.
  - Every dispatch provides clean copy-paste PowerShell and `tmux` fallback commands.

The meeting recorder now deduplicates identical batch audio before uploading it to local Whisper. The dedupe and Monitor refresh/receipt changes are mock-tested only; follow the [operator tooling runbook](https://github.com/sumoward/pi-legion-setup/blob/main/docs/OPERATOR-TOOLING-RUNBOOK.md) for host acceptance.

The optional Whisper proxy wrapper, [`config/services/run-all.sh`](https://github.com/sumoward/pi-legion-setup/blob/main/config/services/run-all.sh), requires `WHISPER_AUTH_TOKEN` in the environment with at least 32 characters. `WHISPER_PROXY_HOST` defaults to IPv4 loopback and accepts only `localhost`, a valid IPv4 loopback address, or a valid Tailscale CGNAT address. It refuses missing or invalid configuration with exit 2 before launching the proxy and does not print the token. The launcher tests use a stub; the merged change is not verified on the Legion.

## 2. Windows AI -> WSL2 Dispatcher (`scripts/swarm.ps1`)

The Windows wrapper exposes interactive wall commands and structured job initialization from PowerShell:

```powershell
# Status & workspace repos (~/code canonical + ~/repos compat)
.\scripts\swarm.ps1 status
.\scripts\swarm.ps1 repos

# Initialize a $0 structured job without respawning the wall
.\scripts\swarm.ps1 job-init -Repo "~/code/my-repo" -TaskId "task-01" -Mode free -Budget 0 -Plan "~/code/plan.json" -Purpose "Implement feature X"
```

Continue in WSL as the operator, using the structured stages in the [[End-to-End Walkthrough|End-to-End-Walkthrough]]. Initialization does not start planning or replace the review and test gates. The new dispatch behavior is mock-tested only.

## 3. Cloud AI -> Legion via GitHub Actions (`legion-wsl`)

A self-hosted GitHub Actions runner (`legion-wsl`) running inside WSL2 pulls jobs outbound from GitHub — zero open inbound ports required.

- **Public-Repo Security Gate**: `.github/workflows/pi-swarm-dispatch.yml` requires **both** `github.actor == 'sumoward'` **and** (`workflow_dispatch` OR `issues` labeled `run-pi-swarm` authored by `sumoward`). Third-party issues cannot trigger execution.
- Uses random `$GITHUB_OUTPUT` delimiters and transient `GIT_ASKPASS`. The local job requests `local_profile` (`basalt` by default or `ollama`), uses the isolated runner, and holds when the selected backend is not ready. It does not switch engines or fall back to cloud.
- Bridged by `wsl/pi-github-dispatch.sh`. See [docs/CLOUD-AI-PI-DISPATCH.md](https://github.com/sumoward/pi-legion-setup/blob/main/docs/CLOUD-AI-PI-DISPATCH.md).

## 4. Background Queue & Headless Supervisor

`~/pi-supervisor.sh` claims queued JSON tasks with on-disk worker leases, runs them headlessly in isolated worktrees, and refills slots as workers finish. Submit from WSL with `~/pi-supervisor.sh submit < task.json` or from Windows with `scripts/swarm.ps1 queue -LocalProfile basalt -Plan plan.json` and the task arguments. An unavailable profile stays queued as `profile_unavailable`.

- The queue owner can `pause`, `drain`, `cancel`, or `resume` with a reason. Pause and drain stop new claims, not submissions. Drain waits for existing jobs and stays paused. Cancel only affects the targeted queue job; it leaves unrelated panes, worktrees and logs alone.
- Only a classified pre-delivery transport failure retries, only for `"idempotent": true`, with at most two retries (2s, then 4s). Verification failures, timeouts and ambiguous outcomes do not retry automatically. Check `status`, `report`, and the preserved attempt receipts.
- The queue's `done` state records a build handoff only (`attempts[].handoff`), not candidate approval or independent review/test receipts. A role stop preserves evidence for inspection rather than replaying the stage.

The routing, leases and controls are mock-tested only. See the [supervisor guide](https://github.com/sumoward/pi-legion-setup/blob/main/docs/SCHEDULING-SUPERVISOR.md) for live acceptance.
