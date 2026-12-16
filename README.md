# Pi Legion Setup — WSL2 Pi + tmux Swarm + Single Windows Ollama

Self-owned, Devin-inspired coding execution system for Brian's Lenovo Legion Pro 7 (`AMD Ryzen 9 9955HX`, `64 GB RAM`, `RTX 5070 Ti 12 GB VRAM`).

## Architecture
- **Windows Pi (`1.10.0`)** = Direct desktop chat interface with **`Win+H`** voice typing, connected to local Ollama (`qwen3.5:9b` daily / `qwen3.8:27b` heavy).
- **WSL2 Ubuntu Pi + `tmux`** = Multi-agent swarm (`~/pi-swarm.sh`), one Pi agent per tmux window, one git worktree/branch (`pi/<task-id>`) per task on fast WSL ext4 (`~/repos/`).
- **ONE Ollama, on Windows** (`http://localhost:11434`). WSL connects to Windows Ollama — no second Ollama install, no duplicate 17 GB model downloads, native RTX 5070 Ti GPU performance.
- **Chat / Dispatch Layer**: Muse, Antigravity, Devin, and Gemini plan, dispatch tasks (via Drive `01 - Handoffs`, GitHub Issues/PRs, SSH/Tailscale, or PyCharm ACP), and review PRs.
- **Audit-First Safety**: Damage Control, Purpose Gate, and Tilldone templates are staged in `extensions/local-templates/` and `config/damage-control-rules.yaml`. Zero unreviewed third-party code is installed.

## One-Click Setup (`RUN-ALL.bat`)
Double-click **[RUN-ALL.bat](RUN-ALL.bat)** (or run `.\RUN-ALL.ps1` in PowerShell). All scripts are **idempotent** and safe to re-run:

1. `scripts/01-check.ps1` — Strictly read-only hardware, tool, Ollama, WSL, Tailscale, and BOM diagnostics.
2. `scripts/02-install-wsl-ubuntu.ps1` — Self-elevates via UAC **only** if Ubuntu is missing. Restart if Windows asks, launch Ubuntu once to create your Linux username/password, then double-click `RUN-ALL.bat` again.
3. `scripts/03-wsl-pi-tmux-ssh.ps1` — Normal PowerShell. Writes Windows + WSL `models.json` (**UTF-8 without BOM**), installs `tmux`/`git`/`curl`/`openssh-server`/Node/pinned Pi `1.10.0` in WSL, adds Muse's SSH public key, and probes WSL -> Windows Ollama connectivity.
4. `scripts/04-tmux-launcher.ps1` — Deploys `~/pi-swarm.sh`, `~/pi-worktree.sh`, and `~/pi-supervisor.sh` into WSL (guaranteed LF, no BOM, `bash -n` verified).
5. `scripts/05-verify.ps1` — End-to-end verification checklist; writes a secret-free summary to `output.txt`.

## Quick Commands (Once WSL Ubuntu Is Installed)
```bash
# Start tmux swarm (ops dashboard + main Pi window)
~/pi-swarm.sh start

# Spawn an isolated agent in its own git worktree & branch (pi/feat-tests)
~/pi-swarm.sh spawn ~/repos/my-project feat-tests ollama/qwen3.5:9b "Add unit tests"

# Check swarm status, active worktrees, Ollama & queue
~/pi-swarm.sh status

# Clean up a finished worktree (refuses if uncommitted changes; preserves branch)
~/pi-swarm.sh cleanup ~/repos/my-project feat-tests
```

## Repo Map
- [RUN-ALL.bat](RUN-ALL.bat) / [RUN-ALL.ps1](RUN-ALL.ps1) — Idempotent one-click orchestrator
- [scripts/](scripts/) — Step scripts `01`–`05`, Windows AI swarm dispatcher (`swarm.ps1`), shared PowerShell 5.1 library (`lib/Common.ps1`), and `audit-extension.ps1`
- [docs/WINDOWS-AI-SWARM-DISPATCH.md](docs/WINDOWS-AI-SWARM-DISPATCH.md) — Playbook for any Windows AI to trigger and orchestrate the WSL2 Pi Swarm from a single chat
- [docs/DEVIN-PI-DISPATCH.md](docs/DEVIN-PI-DISPATCH.md) — GitHub Actions self-hosted runner (`legion-wsl`) guide for Devin / cloud AIs to trigger the swarm via Issues or `workflow_dispatch`
- [docs/AUTOSTART.md](docs/AUTOSTART.md) — Non-admin Windows logon autostart (`install-autostart.ps1`, `legion-autostart.ps1`, `uninstall-autostart.ps1`) for Ollama, WSL2, 4-pane `tmux` swarm, and Tailscale
- [wsl/](wsl/) — `pi-swarm.sh` and `pi-worktree.sh`
- [supervisor/](supervisor/) — `pi-supervisor.sh`, `systemd/` timer+service units, `task-example.json`
- [config/](config/) — `models.windows.json`, `models.wsl.json`, `model-routing.yaml`, `damage-control-rules.yaml`, `wslconfig.example`
- [extensions/local-templates/](extensions/local-templates/) — Self-authored, zero-dependency `damage-control.ts`, `purpose-gate.ts`, `tilldone.ts` (staged for review, NOT auto-installed)
- [SAFETY-EXTENSIONS.md](SAFETY-EXTENSIONS.md) — Audit-first policy, shortlist table, and human approval gates
- [docs/MODEL-ROUTING.md](docs/MODEL-ROUTING.md) — Local/cloud tiers, token-poor mode, budget caps
- [docs/SCHEDULING-SUPERVISOR.md](docs/SCHEDULING-SUPERVISOR.md) — Queue, systemd/cron, 5 dispatch routes
- [docs/VOICE-OPTIONS.md](docs/VOICE-OPTIONS.md) — `Win+H`, local Whisper, code-stripping TTS
- [docs/ROLLBACK.md](docs/ROLLBACK.md) — Clean rollback for every component
- [tests/Verify-Repo.ps1](tests/Verify-Repo.ps1) — Automated syntax, JSON, BOM, LF, secret-scan, and live-host test suite
- [OVERNIGHT-LOG.md](OVERNIGHT-LOG.md) — Timestamped overnight build log (Done / Blocked / Next)

## No Secrets Policy
Never commit API keys, tokens, passwords, or private keys. Only Muse's SSH **public** key (`hatch`) is included in `03-wsl-pi-tmux-ssh.ps1`.
