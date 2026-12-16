# Scheduling, Supervisor & Multi-AI Dispatch Design

## 1. Architecture: Chat Layer -> Execution Layer
- **Chat Layer**: Muse, Antigravity, Devin, Gemini — Brian talks naturally here. The chat layer writes well-scoped task specs, monitors progress, reviews PRs, and reports back in plain language.
- **Execution Layer**: Pi running in **WSL2 Ubuntu + tmux** on Brian's Legion, one git worktree/branch (`pi/<task-id>`) per agent, backed by the single Windows Ollama instance (`qwen3.5:9b` daily / `qwen3.8:27b` heavy).

## 2. Five Dispatch Routes (In Order of Preference)
1. **Google Drive Task Queue (`AI / 01 - Handoffs`)**
   - Works for every AI (including ones without shell access), async, auditable, survives restarts.
   - Naming: `TASK-YYYYMMDD-NNN-short-slug`.
   - Claim protocol: set `owner` + `status=claimed` + timestamp, re-read to verify lock; claims expire after 24h without a log entry.
2. **GitHub Issues / PRs**
   - Task = Issue with acceptance criteria. Pi works in a worktree branch `pi/<task-id>`, runs tests locally, and opens a **draft PR** via `gh pr create --draft`. Chat layer or Brian reviews before merge.
3. **SSH over Tailscale into WSL2**
   - Tailnet verified: `gaming` (`<tailscale-ip>`) and `muse` (`<tailscale-ip>`).
   - Key-only auth (Muse public key deployed by `03-wsl-pi-tmux-ssh.ps1`; never store private keys or passwords).
   - Muse or Antigravity can drop a JSON file into `~/pi-queue/queued/` or run `~/pi-swarm.sh status`.
4. **Pi RPC / SDK Mode (Phase 2)**
   - Programmatic headless execution returning structured JSON status, token counts, and cost ledger entries.
5. **PyCharm ACP (Interactive)**
   - Use Pi alongside Muse / Antigravity / Devin inside PyCharm for interactive pair-coding.

## 3. WSL2 Scheduling Options

### Option A: WSL2 User `systemd` Timer (Recommended)
1. Ensure `/etc/wsl.conf` in Ubuntu has:
   ```ini
   [boot]
   systemd=true
   ```
2. Copy units and enable timer:
   ```bash
   mkdir -p ~/.config/systemd/user
   cp /mnt/c/Users/sumow/PycharmProjects/pi-legion-setup/supervisor/systemd/pi-supervisor.* ~/.config/systemd/user/
   systemctl --user daemon-reload
   systemctl --user enable --now pi-supervisor.timer
   systemctl --user list-timers
   ```

### Option B: `cron` Fallback (If systemd is disabled)
```bash
(crontab -l 2>/dev/null; echo "*/10 * * * * $HOME/pi-supervisor.sh once >> $HOME/pi-logs/supervisor.log 2>&1") | crontab -
```

## 4. Queue Lifecycle & Morning Report
- `~/pi-queue/queued/` — Incoming task JSONs (see `supervisor/task-example.json`).
- `~/pi-queue/claimed/` — Atomically claimed via `mv -n` (prevents double dispatch).
- `~/pi-queue/done/` — Completed tasks with PR link + test summary.
- `~/pi-queue/failed/` — Invalid payloads or failed spawns (never silently dropped).
- `~/pi-reports/YYYY-MM-DD.md` — Morning summary table viewable with `~/pi-supervisor.sh report`.

## 5. Non-Negotiable Guardrails
- Max 2 parallel agent windows (`PI_MAX_PARALLEL=2`) to respect 12 GB VRAM / 64 GB RAM.
- All repos in WSL ext4 (`~/code/`, backward-compatible with existing `~/repos/`), never `/mnt/c`.
- Tests must run before opening any PR.
- **Human approval required** before merge, publish, send, spend, or delete.
