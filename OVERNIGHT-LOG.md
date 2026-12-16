# Overnight Build Log — Pi Legion Setup

**Date**: 2026-12-16 (08:39–08:48 UTC)
**Host**: Lenovo Legion Pro 7 (`LENOVO 83RU`, AMD Ryzen 9 9955HX 16-Core, 63.3 GB RAM, NVIDIA GeForce RTX 5070 Ti Laptop GPU 12,227 MiB VRAM, Driver `616.56`)
**Repo**: `C:\Users\sumow\PycharmProjects\pi-legion-setup`
**Mode**: Autonomous, non-admin, zero UAC, zero restarts, zero purchases, zero secrets.

---

## 1. Host Verification Snapshot (Live Verified)
- **Windows CLI tools**: `node v26.15.0`, `npm 11.21.3`, `pi 1.10.0`, `ollama 0.40.21`, `git 2.45.1`, `gh 2.106.1`, `bun 1.3.10`, `tailscale 1.106.4`.
- **Single Windows Ollama (`http://localhost:11434`)**: Running & verified. Both models downloaded and ready:
  - `qwen3.5:9b` (`6.6 GB`) — daily/fast, fits 100% in 12 GB VRAM.
  - `qwen3.8:27b` (`17 GB`) — heavy, completed download ~9h ago, fits ~11 GB VRAM + ~6 GB RAM.
- **Windows Pi (`1.10.0`)**: `pi --list-models ollama` lists both `qwen3.5:9b` and `qwen3.8:27b`. `C:\Users\sumow\.pi\agent\models.json` verified UTF-8 **no BOM** and valid JSON (timestamped backup created before update). `C:\Users\sumow\.pi\damage-control-rules.yaml` installed.
- **Tailscale**: Connected (`gaming` `100.111.205.17`, `muse` `100.79.44.46`, `brians-s24-ultra` `100.118.37.60`; `sumow-vm` `100.107.112.1` offline 20h ago).
- **VirtualBox VMs**: `Omarchy` present (kept untouched for Omarchy plugin testing, per plan).
- **WSL2**: Default version is `2`, but **no Linux distribution is installed yet** (`wsl --list --verbose` reports no installed distributions). `.wslconfig` not present yet.

---

## 2. Done & Verified Overnight
1. **Shared PowerShell 5.1 Library (`scripts/lib/Common.ps1`)**:
   - `Write-Utf8NoBom` (fixes PowerShell 5.1 BOM bug), `Refresh-SessionPath` (fixes stale PATH), `Test-FileHasBom`, `Test-IsAdmin`, `Test-WslUbuntuInstalled`, `Test-WslUbuntuInitialized`, `Backup-FileIfDifferent`.
2. **Idempotent One-Click Orchestrator & Step Scripts**:
   - `RUN-ALL.bat` & `RUN-ALL.ps1` (self-elevates ONLY for step 02 if Ubuntu is missing; supports `-NoElevate`; pauses cleanly at UAC/restart/Ubuntu user setup with exit code 10).
   - `scripts/01-check.ps1` (fixed old script that ran `winget install` inside a check script; now 100% read-only).
   - `scripts/02-install-wsl-ubuntu.ps1` (idempotent WSL2 + Ubuntu installer).
   - `scripts/03-wsl-pi-tmux-ssh.ps1` (Windows + WSL UTF-8 no-BOM `models.json`, WSL package/Node/pinned Pi `1.10.0` install, mirrored/NAT Ollama auto-detection, Muse SSH public key idempotent setup, `-WindowsOnly` flag).
   - `scripts/04-tmux-launcher.ps1` (deploys LF-only, `bash -n` verified scripts into WSL).
   - `scripts/05-verify.ps1` (full verification checklist + paste-ready `output.txt`).
3. **WSL2 tmux Swarm & Git Worktree Scripts**:
   - `wsl/pi-worktree.sh` (enforces WSL ext4 `~/repos/`, rejects `/mnt/c`, one branch `pi/<task-id>` + worktree per task, refuses removal if dirty, never deletes branches/repos).
   - `wsl/pi-swarm.sh` (`start`, `spawn`, `status`, `attach`, `stop`, `cleanup`, `kill-all`, live `ops` dashboard window, concurrency cap `PI_MAX_PARALLEL=2`, per-agent log piping).
4. **Model Configs & Routing**:
   - `config/models.windows.json`, `config/models.wsl.json` (Pi `1.10.0` schema, UTF-8 no BOM, \$0 local cost).
   - `config/wslconfig.example` (Win11 `networkingMode=mirrored` + `memory=32GB` so Windows Ollama keeps RAM for 27B).
   - `config/model-routing.yaml` & `docs/MODEL-ROUTING.md` (local fast/heavy tiers, token-poor mode, budget caps, chat-layer dispatch; Kimi/OpenRouter disabled by default, zero purchases/keys).
5. **Audit-First Safety & Extension Templates**:
   - `SAFETY-EXTENSIONS.md` (audit protocol, shortlist evaluation table, human approval gates).
   - `config/damage-control-rules.yaml` (blocks `rm -rf`, force-push, direct push to `main`/`master`, `git reset --hard`, `curl|bash`, `gh pr merge`, `npm publish`, `wsl --unregister`, secret file reads, outside-workspace writes).
   - `scripts/audit-extension.ps1` (clones candidate repos into gitignored `quarantine/` with hooks disabled and runs static risk scan without executing anything).
   - Self-authored, zero-dependency templates in `extensions/local-templates/`: `damage-control.ts`, `purpose-gate.ts`, `tilldone.ts` (NOT auto-installed into `~/.pi` — staged for Brian's review).
6. **Supervisor, Scheduling, Voice, Rollback & README**:
   - `supervisor/pi-supervisor.sh`, `supervisor/systemd/pi-supervisor.{service,timer}`, `supervisor/task-example.json`, `docs/SCHEDULING-SUPERVISOR.md`.
   - `docs/VOICE-OPTIONS.md` (`Win+H`, local Whisper CUDA/CPU, code-stripping TTS).
   - `docs/ROLLBACK.md` & full `README.md`.
7. **Automated Verification (`tests/Verify-Repo.ps1` + `tests/safety-templates.test.ts`)**:
   - 9/9 PowerShell 5.1 AST syntax checks PASS (caught and fixed a double-quoted here-string bug in `03` and a StrictMode array-count bug in `01`!).
   - 3/3 JSON validity + UTF-8 no-BOM checks PASS.
   - 3/3 Bash LF-only + no-BOM checks PASS.
   - Secret scan: 0 secrets across entire repo PASS.
   - 6/6 Bun unit tests for Damage Control, Purpose Gate, and Tilldone templates PASS.

---

## 3. Blocked (Stopped Safely Per Rules)
1. **WSL2 Ubuntu Installation (`scripts/02-install-wsl-ubuntu.ps1`)** — **BLOCKED: Requires UAC / Admin + possible Windows restart + interactive Ubuntu username/password creation.**
   - Consequently, live execution inside WSL Ubuntu (`03` WSL phase, `04-tmux-launcher.ps1`, `~/pi-swarm.sh` live test, Muse SSH test) is paused until Brian runs `RUN-ALL.bat`.
2. **Third-Party Pi Extensions** — **NOT INSTALLED by policy** (audit-first; run `scripts\audit-extension.ps1` and review before enabling).
3. **Cloud Model API Keys / Subscriptions (Kimi / OpenRouter)** — **NOT CONFIGURED by policy** (no purchases, no keys in repo/Drive).

---

## 4. Exact Next Steps for Brian (Morning Checklist)
1. **Optional (recommended for Win11 mirrored networking)**: Copy `config\wslconfig.example` to `C:\Users\sumow\.wslconfig`.
2. **Double-click `RUN-ALL.bat`** in `C:\Users\sumow\PycharmProjects\pi-legion-setup`:
   - Approve the single UAC prompt for `02-install-wsl-ubuntu.ps1`.
   - Restart Windows if prompted.
   - Open **Ubuntu** from Start Menu once and create your Linux username/password (never share it).
3. **Double-click `RUN-ALL.bat` a second time** — it will skip finished steps, configure WSL Pi `1.10.0` + `tmux` + SSH + `models.json` + `~/pi-swarm.sh`, and run `05-verify.ps1`.
4. **Test the swarm in Ubuntu**:
   ```bash
   ~/pi-swarm.sh start
   ```
   Then inside Pi run `/model` -> `ollama/qwen3.5:9b`, test `Win+H` voice input, and paste `output.txt` to Muse.
5. **Review safety templates**: Inspect `extensions/local-templates/*.ts` (or audit `disler/pi-vs-claude-code` via `.\scripts\audit-extension.ps1`) before enabling them in `~/.pi/agent/extensions/`.
6. **Commit the repo**: Review `git status` and commit when satisfied (no commits were pushed automatically).
