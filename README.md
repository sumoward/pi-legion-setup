# Pi Legion Setup — WSL2 Pi + tmux Swarm + Single Windows Ollama

Self-owned, Devin-inspired coding execution system for Brian's Lenovo Legion Pro 7 (`AMD Ryzen 9 9955HX`, `64 GB RAM`, `RTX 5070 Ti 12 GB VRAM`).

## Watch the swarm running

![Pi Legion Swarm — animated preview (simulation/recreation, not live capture)](docs/assets/swarm-animated-preview.svg)

A 2m08s narrated walkthrough of the tmux wall — lead plans, workers build in
isolated worktrees, shell verifies, Kimi-first with local Qwen/Ollama fallback.
**This is a simulation/recreation of the terminal wall, not a live capture**, so
no private data or secrets are shown. Captions are burned in, with an
[.srt sidecar](docs/assets/pi-legion-swarm-running.srt) and the full
[commentary script](docs/assets/pi-legion-swarm-running-script.txt).

The exact MP4 is preserved in-repo as base64 text
([pi-legion-swarm-running.mp4.b64](docs/assets/pi-legion-swarm-running.mp4.b64),
3.0 MB decoded) because this repo is updated through a text-only API. Decode it with:

```bash
base64 -d docs/assets/pi-legion-swarm-running.mp4.b64 > pi-legion-swarm-running.mp4
# PowerShell: [IO.File]::WriteAllBytes('pi-legion-swarm-running.mp4',[Convert]::FromBase64String((Get-Content -Raw docs/assets/pi-legion-swarm-running.mp4.b64)))
```

### Screenshots

| | |
|---|---|
| ![Title](docs/assets/swarm-01-title.svg) | ![A job arrives at the lead](docs/assets/swarm-02-lead-plans.svg) |
| ![The work fans out](docs/assets/swarm-03-fan-out.svg) | ![Two models, building in parallel](docs/assets/swarm-04-parallel-build.svg) |
| ![Tests in the shell pane](docs/assets/swarm-05-tests.svg) | ![Results merge back](docs/assets/swarm-06-merge.svg) |

![Lead plans, workers build, shell verifies](docs/assets/swarm-07-end.svg)

## Architecture
- **Windows Pi (`1.10.0`)** = Direct desktop chat interface with **`Win+H`** voice typing, connected to local Ollama (`qwen3.5:9b` daily / `qwen3.8:27b` heavy) and Kimi-first failover (`fallback/builder`) or local-only **Free Mode** (`/free` -> `fallback/free`).
- **WSL2 Ubuntu Pi + `tmux`** = 4-pane multi-agent swarm (`~/pi-swarm.sh`: `lead`, `worker1`, `worker2`, `shell` + `ops`) with immutable `@pi_role` pane tagging, Swarm Task Mode (`job-init`, `delegate`, `job-done`), `config/tmux.conf` (`extended-keys on`, 10k scrollback), real git worktrees/branches (`pi/<task-id>-worker1`, `pi/<task-id>-worker2`) on fast WSL ext4 (`~/code/.worktrees/`), and world-readable `.swarm/<task-id>.json` state files.
- **ONE Ollama, on Windows** (`http://localhost:11434`, `OLLAMA_KEEP_ALIVE=30m`). WSL connects to Windows Ollama over mirrored networking — no second Ollama install, no duplicate 17 GB model downloads, native RTX 5070 Ti GPU performance.
- **Voice & Dispatch Layer**: **Pi Swarm Voice** (Antigravity MCP App plugin + Muse web space), `scripts/swarm.ps1` (Windows AI chat dispatcher), GitHub Actions self-hosted runner (`legion-wsl`), SSH/Tailscale, and non-admin Windows logon autostart (`scripts/legion-autostart.ps1`).
- **Audit-First Safety**: `@gotgenes/pi-permission-system` plus self-authored, zero-dependency `damage-control.ts` (`$0.50`/task Kimi budget cap), `free-mode.ts` (`/free`), `purpose-gate.ts` (`/purpose`), and `tilldone.ts` (`/todo`) in `extensions/local-templates/` and `config/damage-control-rules.yaml`. Zero unreviewed third-party code is installed.

## One-Click Setup (`RUN-ALL.bat`)
Double-click **[RUN-ALL.bat](RUN-ALL.bat)** (or run `.\RUN-ALL.ps1` in PowerShell). All scripts are **idempotent** and safe to re-run:

1. `scripts/01-check.ps1` — Strictly read-only hardware, tool, Ollama, WSL, Tailscale, and BOM diagnostics.
2. `scripts/02-install-wsl-ubuntu.ps1` — Self-elevates via UAC **only** if Ubuntu is missing. Restart if Windows asks, launch Ubuntu once to create your Linux username/password, then double-click `RUN-ALL.bat` again.
3. `scripts/03-wsl-pi-tmux-ssh.ps1` — Normal PowerShell. Writes Windows + WSL `models.json` (**UTF-8 without BOM**), installs `tmux`/`git`/`curl`/`openssh-server`/Node/pinned Pi `1.10.0` in WSL, adds Muse's SSH public key, and probes WSL -> Windows Ollama connectivity.
4. `scripts/04-tmux-launcher.ps1` — Deploys `~/pi-swarm.sh`, `~/pi-worktree.sh`, and `~/pi-supervisor.sh` into WSL (guaranteed LF, no BOM, `bash -n` verified).
5. `scripts/05-verify.ps1` — End-to-end verification checklist; writes a secret-free summary to `output.txt`.

## Quick Commands (Once WSL Ubuntu Is Installed)
```bash
# Start 4-pane tmux swarm (lead / worker1 / worker2 / shell + ops)
~/pi-swarm.sh start

# Atomic Swarm Task Mode: checkpoint + real worktrees + v2 .swarm JSON + @pi_role wall
~/pi-swarm.sh job-init ~/code/my-project my-project free 0 "Build feature and unit tests"
~/pi-swarm.sh delegate worker1 "Implement feature and unit tests" my-project
~/pi-swarm.sh job-done my-project "Ready for human review and merge"

# Legacy/quick dispatch (checkpoint tag + real worktrees + .swarm JSON + 4-pane wall)
~/pi-swarm.sh dispatch ~/code/my-project feat-tests "Add unit tests"

# Check swarm status, active worktrees, Ollama VRAM & queue
~/pi-swarm.sh status

# Attach to live tmux wall or cleanly stop all swarm panes
~/pi-swarm.sh attach
~/pi-swarm.sh kill-all

# Clean up a finished worktree (refuses if uncommitted changes; preserves branch)
~/pi-swarm.sh cleanup ~/code/my-project feat-tests
```

From Windows PowerShell:
```powershell
# Check status or dispatch from any Windows AI / terminal
.\scripts\swarm.ps1 status

# Install non-admin Windows logon autostart (Ollama + WSL2 + tmux swarm + Tailscale check)
.\scripts\install-autostart.ps1 -RunNow

# Run full automated repo verification (syntax, JSON, BOM, LF, secret scan)
.\tests\Verify-Repo.ps1
```

## Documentation & Wiki
- **[GitHub Wiki](https://github.com/sumoward/pi-legion-setup/wiki)** (source in [docs/wiki/](docs/wiki/)) — Operational hub covering architecture, 4-pane swarm operations, model routing & `/free` mode, Pi Swarm Voice & dispatchers, logon autostart, safety guardrails, rollback, and **AI Lessons Learned**.
- **[AI Lessons Learned](docs/AI-LESSONS-LEARNED.md)** — Practical lessons from building and running Pi Legion (preventing Lead Solo hoarding, `@pi_role` tagging, stale-capture safety, 12 GB VRAM discipline, `/free` fallback, worktrees, and PowerShell 5.1/WSL2 pitfalls).

## Repo Map
- [RUN-ALL.bat](RUN-ALL.bat) / [RUN-ALL.ps1](RUN-ALL.ps1) — Idempotent one-click orchestrator
- [scripts/](scripts/) — Step scripts `01`–`05`, Windows AI swarm dispatcher (`swarm.ps1`), non-admin logon autostart (`install-autostart.ps1`, `legion-autostart.ps1`, `uninstall-autostart.ps1`), shared PowerShell 5.1 library (`lib/Common.ps1`), and `audit-extension.ps1`
- [wsl/](wsl/) — `pi-swarm.sh` (v2 4-pane wall + `@pi_role` tagging + `job-init`/`delegate`/`job-done` + `dispatch` + `status`), `pi-worktree.sh` (git worktree + checkpoint tags), `pi-github-dispatch.sh` (GitHub Actions runner bridge)
- [supervisor/](supervisor/) — `pi-supervisor.sh`, `systemd/` timer+service units, `task-example.json`
- [config/](config/) — `models.windows.json`, `models.wsl.json`, `model-fallback.json` (`fallback/builder` & `fallback/free`), `model-routing.yaml`, `damage-control-rules.yaml`, `tmux.conf`, `wslconfig.example`
- [extensions/local-templates/](extensions/local-templates/) — Self-authored, zero-dependency `damage-control.ts`, `free-mode.ts` (`/free`), `purpose-gate.ts` (`/purpose`), `tilldone.ts` (`/todo`)
- [docs/wiki/](docs/wiki/) — Wiki source pages (`Home.md`, `_Sidebar.md`, `Swarm-Operations.md`, `Model-Routing-and-Free-Mode.md`, `Voice-and-Dispatch-Interfaces.md`, `Autostart-and-Rollback.md`, `Safety-and-Testing.md`, `AI-Lessons-Learned.md`)
- [docs/AI-LESSONS-LEARNED.md](docs/AI-LESSONS-LEARNED.md) — Engineering & multi-agent lessons learned while building Pi Legion
- [docs/PI-SWARM-HANDOVER.txt](docs/PI-SWARM-HANDOVER.txt) & [docs/REBOOT-RECOVERY-CHECKLIST.txt](docs/REBOOT-RECOVERY-CHECKLIST.txt) — Operational handover, Swarm Task Mode guide, merge approval flow, and post-reboot recovery checklist
- [docs/PI-SWARM-VOICE.md](docs/PI-SWARM-VOICE.md) — Pi Swarm Voice architecture (voice/Win+H dispatch, confirmed-only log, terminal wall snapshots; Antigravity MCP plugin installed locally at `~/.gemini/config/plugins/pi-swarm-voice`)
- [docs/WINDOWS-AI-SWARM-DISPATCH.md](docs/WINDOWS-AI-SWARM-DISPATCH.md) — Playbook for any Windows AI to trigger and orchestrate the WSL2 Pi Swarm from a single chat
- [docs/DEVIN-PI-DISPATCH.md](docs/DEVIN-PI-DISPATCH.md) — GitHub Actions self-hosted runner (`legion-wsl`) guide for Devin / cloud AIs via Issues or `workflow_dispatch`
- [docs/AUTOSTART.md](docs/AUTOSTART.md) — Non-admin Windows logon autostart for Ollama, WSL2, 4-pane `tmux` swarm, and Tailscale
- [docs/MODEL-ROUTING.md](docs/MODEL-ROUTING.md) — Local/cloud tiers, token-poor mode, budget caps, 12 GB VRAM discipline
- [docs/SCHEDULING-SUPERVISOR.md](docs/SCHEDULING-SUPERVISOR.md) — Queue, systemd/cron, 5 dispatch routes
- [docs/VOICE-OPTIONS.md](docs/VOICE-OPTIONS.md) — `Win+H`, local Whisper, code-stripping TTS
- [docs/ROLLBACK.md](docs/ROLLBACK.md) — Clean rollback for every component
- [SAFETY-EXTENSIONS.md](SAFETY-EXTENSIONS.md) — Audit-first policy, shortlist table, and human approval gates
- [tests/Verify-Repo.ps1](tests/Verify-Repo.ps1) & [tests/safety-templates.test.ts](tests/safety-templates.test.ts) — Automated syntax, JSON, BOM, LF, secret-scan, and extension safety tests
- [OVERNIGHT-LOG.md](OVERNIGHT-LOG.md) — Timestamped overnight build log (Done / Blocked / Next)

## No Secrets Policy
Never commit API keys, tokens, passwords, or private keys. Only Muse's SSH **public** key (`hatch`) is included in `03-wsl-pi-tmux-ssh.ps1`.
