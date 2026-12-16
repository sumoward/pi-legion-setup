# Pi Swarm Voice — Antigravity MCP App & Muse Voice Control Surface

**Pi Swarm Voice** is the interactive voice and multi-pane control dashboard for the **Pi Legion** WSL2 `tmux` swarm. Its complete TypeScript/Bun MCP App source is version-controlled in **[plugins/pi-swarm-voice/](../plugins/pi-swarm-voice/)** and deployed to `~/.gemini/config/plugins/pi-swarm-voice` via **[scripts/06-install-voice-plugin.ps1](../scripts/06-install-voice-plugin.ps1)** (with a companion Muse web space over Tailscale SSH).

---

## 1. Architecture

```text
Brian (Web Speech / Win+H dictation / typed input)
  -> Pi Swarm Voice MCP App (plugins/pi-swarm-voice/src/server.ts + client.ts)
       * Single Pane Mode:  parse "<role>, <task>" -> lead | worker1 | worker2 | shell
       * Swarm Task Mode:   Option B fan-out (explicit role clauses -> parallel delegate)
                            OR strict lead must-delegate kickoff via ~/pi-swarm.sh job-init
       * Live Shells Tab:   fast single-pane interactive poll + special keys (Ctrl-C, Enter, y/n)
  -> Local WSL2 (`wsl.exe -d Ubuntu`) OR Tailscale SSH (`ssh sumow@gaming`)
       * Resolves panes by immutable `@pi_role` tmux option (immune to OSC title rewrites)
       * Captures 200-line snapshots + reads ~/code/.swarm/*.json + ACTIVE + worktrees
       * Queries Windows Ollama (`http://localhost:11434/api/ps` & `/api/tags`)
  -> 5-Second-Glance Terminal Wall + Confirmed-Only Dispatch Log + Windows Terminal Launcher
```

---

## 2. Core Features & Honesty Guardrails

- **Two Dispatch Modes (Console Mode Switcher)**:
  - **Single Pane (`dispatch_task`)**: Sends a quick one-off prompt to `lead`, `worker1`, `worker2`, or `shell` (with optional `/model` switch) without resetting worktrees or other panes.
  - **Swarm Task (`dispatch_swarm_task`)**: Runs `~/pi-swarm.sh job-init` in-place (creating checkpoint tag, real git worktrees `wt1`/`wt2`, v2 `.swarm/<task-id>.json`, and respawning panes at `0%` context without killing `tmux`). Uses **Option B routing**: if your spec includes explicit role clauses (`Lead, ... Worker one, ... Worker two, ... Shell, ...`), fans them out directly; otherwise sends a strict must-delegate prompt to `lead` (which runs with `--exclude-tools write,edit`).
- **5-Second-Glance Wall Visibility Banners**:
  - Per-pane **`BUSY` / `IDLE` / `ERROR` / `STALE`** badges, live context usage (`4.8%/262k`), parsed active model & cost, inference error snippet, `.swarm` assignment/branch/commit, Snapshot Age, and Last Output Change age.
  - **Red `CAPTURE STALE` banner** when snapshot age exceeds `max(120s, 2 × refresh)` or disconnected — never shows a false `BUSY` badge on stale data.
  - **Amber `LEAD SOLO — NOT SPREAD` banner** (plus optional spoken alert) if `lead` is active/high-context while both `worker1` and `worker2` sit idle at `0.0%` with no delegated work.
- **Confirmed-Only Dispatch Log**: Never fakes dispatch confirmation. A dispatch is marked `CONFIRMED` only after re-capturing the target pane and seeing either the text or a hash change; stale unconfirmed dispatches older than 5 minutes are automatically reaped to `failed`. Every entry carries copy-paste PowerShell and `tmux` fallback commands.
- **Server-Enforced Free Mode**: Toggling **Free Mode: ON ($0)** hides cloud models, forces `mode=free` and `budget=$0`, and routes exclusively to local Windows Ollama Qwen models.
- **Voice Input & `Win+H` Dictation**: Supports Web Speech API (`en-IE -> en-GB -> en-US`) with mic level diagnostics and automatically promotes **Windows dictation (`Win+H`)** when sandboxed MCP/browser iframes block microphone access.
- **Active Swarm Job Card & Human Merge Gate**: Displays task status (`planning -> delegated -> running -> done -> merged`), live spend vs budget cap, worker commits/branches, and copy-paste **`~/pi-swarm.sh approve-merge <task-id>`** commands (never auto-merges or pushes).
- **Resilience**: Pauses wall auto-refresh while dispatches are in flight, applies exponential backoff (`2x/4x/8x`) on poll errors, and checks Windows User Registry presence for `MOONSHOT_API_KEY` without ever reading or displaying the secret value.

---

## 3. Role Defaults & 12 GB VRAM Alignment

| Role | Worktree / Dir | Hybrid Default | Free Mode Default | Notes |
|---|---|---|---|---|
| `lead` | `~/code/<repo>` | `fallback/builder` | `ollama/qwen3.5:9b` | Engine-enforced `--exclude-tools write,edit` in Swarm Task Mode |
| `worker1` | `~/code/.worktrees/<repo>/<id>-worker1` | `ollama/qwen3.5:9b` | `ollama/qwen3.5:9b` | Primary builder & unit tests (fits 100% in 12 GB VRAM) |
| `worker2` | `~/code/.worktrees/<repo>/<id>-worker2` | `fallback/builder` | `ollama/qwen3.5:9b` | Reviewer & docs (or queue `ollama/qwen3.8:27b` offline) |
| `shell` | `wt1` | `bash` | `bash` | Tests, linters, `git diff`, logs |
| `ops` | `pi:ops` window | `bash` | `bash` | Live 5-second ops summary |

---

## 4. Building, Testing & Syncing the Plugin

```powershell
# Sync plugins/pi-swarm-voice -> ~/.gemini/config/plugins/pi-swarm-voice, rebuild dist/, and run unit tests
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\06-install-voice-plugin.ps1

# Run plugin unit tests directly in repo
cd plugins\pi-swarm-voice
bun test src/swarm.test.ts
```

Runtime state (`data/state.json`), `node_modules/`, `dist/`, and `backups/` are excluded from Git and preserved in place by `06-install-voice-plugin.ps1`.
