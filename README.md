# Pi Legion Swarm — my local multi-agent coding team

I built this because I wanted the power of several AI coding agents working in parallel, without handing my code, my budget or my judgement to a black box. This is my own swarm: it runs on my machine, I can watch every pane work, and nothing merges without me.

Give it a job and a lead agent breaks it down and delegates. Workers build and review in separate git worktrees so they cannot trample each other. A shell pane runs the tests. I stay the human in charge — I approve the merge, I set the budget, and I can see exactly what each agent did and what it cost.

**Legion deployment vs. fresh setup:** The [20 Dec handover record](docs/BASALT-DEFAULT-2026-12-20.md) reports Basalt and Herdr as the Legion defaults, with Ollama and tmux kept for rollback. The stock installer below still provisions the Ollama/tmux layout for a fresh setup; on Brian's Legion, Herdr is the default terminal and Basalt Qwen is the default local model, with tmux and Ollama retained as rollback. See the [Legion acceptance and upgrade runbook](docs/LEGION-HARDENING-RUNBOOK.md) before changing an existing installation.

**New here? Start with [Using Pi Swarm](docs/wiki/Using-Pi-Swarm.md):** what it is, what it is good for, and how to use it, with pictures.

![The live page during a real job](docs/assets/using/live-page.png)

## Watch the swarm running

The animation and walkthrough are illustrative, not evidence of current Legion state.

![Pi Legion Swarm — animated preview](docs/assets/swarm-animated-preview.gif)

**Play the narrated walkthrough:**

https://github.com/user-attachments/assets/e833c153-4536-498b-aa95-339985ed296a

## Why I built it this way

- **Parallel, not serial.** One agent planning, two building and reviewing, one verifying — at the same time, in isolated worktrees, instead of one agent doing everything slowly in a single thread.
- **Local first, cloud only by choice.** Basalt or Ollama runs local Qwen models. The supported fail-closed Free Mode launcher is `python3 wsl/pi_local.py basalt` (or `ollama`); the legacy `/free` hook is model selection, not network isolation.
- **One model server, no duplication.** Pi runs in WSL2 (or natively on Linux) and talks to one resident local backend — Basalt Qwen by default on the Legion, Ollama as explicit rollback. No duplicate model downloads, no wasted VRAM.
- **I can see it and stop it.** The default Herdr workspace has a lead, three workers, and a plain shell, plus a voice/control dashboard; tmux remains the fallback wall. No hidden agents doing hidden things.
- **Guardrails by design.** The lead plans and delegates; it cannot edit code itself. Budget caps, secret-read blocking and a human-only merge gate are enforced, not just promised.
- **Mine to keep.** Self-owned, audit-first and reproducible: one-click setup on Windows + WSL2, native setup on Linux, and every script in this repo for me — or you — to read, change and rerun.

That is the value: a small AI team on my own hardware, working in parallel, costing little or nothing, with me watching and me deciding. The rest of this README is how it is put together and how to run it.

## The tooling, and why each piece earns its place

- **Pi** — the agent harness. Lightweight, scriptable and mine to configure, so I can give each pane a different role, model and set of tools instead of accepting one vendor's idea of how an agent should work.
- **Basalt Qwen, locally** — the Legion default local model server (`basalt/qwen4` on loopback), with Ollama kept as rollback. My code and prompts stay local for everyday work, there is no per-token bill, and I am not locked out when a cloud service is down, rate-limited or repriced.
- **Qwen, locally** — fast, capable open models running on my own GPU. The smaller model handles routine building and reviewing at no cost; the larger one is there when a job needs more thought. Free mode is simply this, with the cloud switched off.
- **Kimi, for the heavy lifting** — a strong cloud model I bring in first for harder planning and building, with automatic fallback to local Qwen when limits bite. I get frontier help when it is worth it, without depending on it for everything.
- **Herdr + git worktrees** — Herdr is the default pane manager on the Legion (tmux retained as fallback), so I can see and stop each interactive agent. Structured jobs isolate the writable candidate from the review and test snapshots.

None of this is radical, and that is the point. I combined good, open, inspectable tools in a way that suits how I work, rather than betting on one closed product. If a better model or harness appears, I swap that piece and keep the rest.

## Architecture

Windows runs the GPU services on IPv4 loopback: Basalt `127.0.0.1:8080`, Ollama
`127.0.0.1:11434`, and GPU Whisper `127.0.0.1:8765`, as residency permits. CPU Whisper
on `127.0.0.1:8766` uses no graphics memory and runs beside Basalt. WSL runs Pi
and the panes, using mirrored networking without opening a LAN port. In a
structured job, the **lead** plans, **worker1** builds in the sole writable
candidate worktree, and the operator freezes its committed SHA. **Worker2**
reviews and the **shell** tests independent snapshots of that SHA. Both
must produce passing receipts before **Brian** decides what merges.
Herdr is the Legion default terminal; tmux is the fallback. The stock Windows
wrapper offers tmux wall commands and separate headless job commands.

The [backend profile switch](docs/BACKEND-PROFILE-RUNBOOK.md) manages Basalt-only
and Ollama 9B + Whisper rollback. The [VRAM scheduler](docs/VRAM-SCHEDULER-RUNBOOK.md)
adds explicit residency modes and local evidence. [Strata](docs/STRATA-TRIAL-RUNBOOK.md)
is a separate pinned, opt-in trial, not an automatic fallback. The diagram
shows the **interactive tmux layout**, including legacy hybrid routing.

```mermaid
flowchart LR
    User["User (Voice / Win+H / Chat / GitHub)"] --> Voice["Pi Swarm Voice MCP App\n(plugins/pi-swarm-voice)"]
    User --> LocalVoice["Standalone /voice\n(127.0.0.1:8790)"]
    User --> PS["Windows Dispatcher\n(scripts/swarm.ps1)"]
    User --> GHA["GitHub Actions Runner\n(legion-wsl, owner-gated)"]

    Voice --> Swarm["WSL2 Ubuntu tmux 'pi:wall'\n(~/pi-swarm.sh, @pi_role)"]
    LocalVoice -->|"tmux fallback when Herdr is unavailable"| Swarm
    PS --> Swarm
    GHA --> Dispatch["~/pi-github-dispatch.sh\n(GIT_ASKPASS + worktree)"]

    subgraph Wall["Default 5-Pane Interactive Wall (~/code ext4)"]
        Lead["lead\n(--exclude-tools write,edit\nplan & delegate ONLY)"]
        W1["worker1\n(build + tests)"]
        W2["worker2\n(review + docs)"]
        W3["worker3\n(build + tests)"]
        Shell["shell\n(bash tests & lint)"]
    end

    Swarm --> Wall

    Wall --> State["Separate ops window\n(pane, task and model status)"]
    Wall -->|"Mirrored localhost:11434"| Ollama["Single Windows Ollama\n(qwen3.5:9b / qwen3.8:27b)"]
    Wall -->|"Hybrid fallback/builder\n($0.50/task cap)"| Kimi["Moonshot Kimi K3.1 Pro\n(blocked in /free mode)"]
```

### Swarm Task Lifecycle

```mermaid
sequenceDiagram
    actor Human
    participant CLI as pi-swarm.sh / Pi Swarm Voice
    participant Lead as lead (--exclude-tools write,edit)
    participant W1 as worker1 (wt1)
    participant W2 as worker2 (review snapshot)
    participant Shell as shell (bash)

    Human->>CLI: job-init my-task
    CLI->>CLI: Tag checkpoint and create writable wt1
    Human->>Lead: delegate plan
    Human->>W1: delegate build
    Human->>CLI: Commit candidate and run job-freeze
    Human->>W2: delegate independent review of frozen SHA
    Human->>Shell: delegate JSON test argv on separate snapshot
    Human->>CLI: job-done checks both receipts
    Human->>CLI: approve-merge with cleanup
    CLI->>Human: merged into main
```

- **Windows Pi** = Direct desktop chat, with **`Win+H`** as a separate OS dictation option. Native Pi and the optional Kimi-first route (`fallback/builder`) are not isolated; launch fail-closed Free Mode through WSL.
- **WSL2 Ubuntu Pi + Herdr (default) / `tmux` (fallback)** — The default interactive wall has `lead`, `worker1`, `worker2`, `worker3`, and a plain `shell`. Tmux uses immutable `@pi_role` tags and a separate `ops` window; start a new wall with `PI_WORKER_COUNT=2` for the legacy four-pane layout. Structured jobs use revisioned v3 `.swarm/<task-id>.json` state and do not respawn the wall.
- **Basalt by default, Ollama rollback** — Basalt serves Qwen4 on `127.0.0.1:8080`; Ollama on Windows (`http://localhost:11434`, `OLLAMA_KEEP_ALIVE=30m`) is the explicit rollback backend, shared into WSL2 over mirrored networking with a 12 GB VRAM admission guard (`check-vram`). GPU Whisper stays off while Basalt serves; dictation, the voice page and the meeting recorder use CPU Whisper instead.
- **Local Whisper Dictation** — Beside Basalt it runs on the processor (`127.0.0.1:8766`; a few seconds a clip). With Ollama it can use the graphics card (`127.0.0.1:8765`): resident Windows `faster-whisper large-v3-turbo` (`~1.6–1.8 GiB` VRAM, `0.254 s` on 10s clips) + non-admin `Right Ctrl` / `F13` hold-to-talk (`Esc` cancel, zero auto-send, `ClipboardAll` preserved). Co-resides cleanly in VRAM alongside `qwen3.5:9b` (`1.84 GiB` headroom) and yields VRAM on demand via `/admin/unload`. See **[docs/WHISPER-DICTATION.md](docs/WHISPER-DICTATION.md)**.
- **Bundled Voice & Control Plugin** — Complete Antigravity MCP App in **[plugins/pi-swarm-voice/](plugins/pi-swarm-voice/)** (deployed via `scripts/06-install-voice-plugin.ps1`), plus Windows dispatcher (`scripts/swarm.ps1`), headless background queue supervisor (`supervisor/pi-supervisor.sh`), owner-gated GitHub Actions runner (`legion-wsl`), and non-admin logon autostart (`scripts/legion-autostart.ps1`).
- **Audit-First Safety** — Self-authored, zero-dependency `damage-control.ts` (loads `config/damage-control-rules.yaml`, blocks bash secret reads & split-flag `rm -r -f`, enforces `$0.50` / `$0.00` shared task budget caps, persists `~/pi-logs/cost-ledger.jsonl`), `free-mode.ts` (`/free`), `purpose-gate.ts` (`/purpose`), `tilldone.ts` (`/todo`), plus pinned `@gotgenes/pi-permission-system@58.1.0` and `@erikenz/pi-model-fallback`. See [permission changes](SAFETY-EXTENSIONS.md#permission-system-5810) and [backed-up migration and rollback](docs/wiki/Autostart-and-Rollback.md#permission-system-upgrade-and-rollback) before updating an existing Legion profile.

---

## One-Click Setup (`RUN-ALL.bat`)

Before starting, install Windows Python 3.10+ (`py -3`) for the configuration
backup. Before verification, install Windows Node.js/npm and native Windows Pi
(`npm install -g @earendil-works/pi-coding-agent@1.12.0`) so `node`, `npm`, and
`pi` are on your Windows PATH, and start a reviewed Windows Ollama release on
`127.0.0.1:11434`. Step 03 configures Windows Pi but installs the Pi CLI only
inside WSL.

Run **[RUN-ALL.bat](RUN-ALL.bat)** (or `.\RUN-ALL.ps1` in PowerShell). The
orchestrator backs up existing allowlisted configs into each user's private
`.pi-legion-backups` directory before changing them.

1. `scripts/01-check.ps1` — Strictly read-only hardware, tool, Ollama, WSL, Tailscale (redacted), and BOM diagnostics.
2. `scripts/02-install-wsl-ubuntu.ps1` — The runner elevates this step via UAC **only** if Ubuntu is missing. Restart if asked and launch Ubuntu once to create your non-root Linux user. Install the reviewed Linux-native Node.js and npm **inside Ubuntu** (Windows Node/npm do not count), then re-run `RUN-ALL.bat` to continue with step 03.
3. `scripts/03-wsl-pi-tmux-ssh.ps1` — Writes Windows + WSL Pi config and local extensions, installs Ubuntu packages and pinned Pi `1.12.0`, optionally installs the pinned npm extensions (`-SkipNpmExtensions` to skip), and probes mirrored Ollama loopback. SSH setup is opt-in via `PI_SSH_PUBKEY`.
4. `scripts/04-tmux-launcher.ps1` — Deploys `~/pi-swarm.sh`, `~/pi-worktree.sh`, `~/pi-github-dispatch.sh`, `~/pi-supervisor.sh`, `~/.tmux.conf`, `model-fallback.json`, `damage-control-rules.yaml`, local `.ts` extensions, and systemd user units (`-EnableSupervisorTimer` to enable timer).
5. `scripts/05-verify.ps1` — End-to-end verification checklist (including extensions & `model-fallback.json`); writes a secret-free summary to `output.txt`.
6. *(Optional)* `scripts/06-install-voice-plugin.ps1` — Syncs, builds, and tests `plugins/pi-swarm-voice/` into `~/.gemini/config/plugins/pi-swarm-voice` while preserving `data/state.json`.

---

## Native Linux Setup

I also run this natively on Linux, with no Windows or WSL involved. This
quickstart uses Ollama. Prerequisites: a reviewed Ollama release running
locally, Bash, Git, tmux, curl, Node.js 22.19.0 or newer, npm, Python 3,
Bubblewrap (`bwrap`), `socat`, and `jq`.

```bash
bash linux/setup.sh --check
bash linux/setup.sh
PI_LOCAL_PROFILE=ollama ~/pi-swarm.sh start
```

See [docs/LINUX.md](docs/LINUX.md) for options (`--yes`, `--skip-ollama`).

## Quick Commands

### Inside WSL2 Ubuntu
```bash
# Start the stock tmux wall (lead + three workers + shell; separate ops window)
~/pi-swarm.sh start

# Structured Swarm Task Mode ($0.00, local): plan, build, freeze, review and test
~/pi-swarm.sh job-init --plan ~/code/my-project.plan.json ~/code/my-project my-project free 0 "Build feature and unit tests"
~/pi-swarm.sh delegate lead "Plan feature and tests"
~/pi-swarm.sh delegate worker1 "Implement feature, docs and unit tests"
# Operator commits worker1's changes in the worktree shown by 'state my-project'.
~/pi-swarm.sh job-freeze my-project
~/pi-swarm.sh delegate worker2 "Review the frozen candidate independently"
~/pi-swarm.sh delegate shell '["python3","-m","unittest","discover","-v"]'
~/pi-swarm.sh job-done my-project "All tests green; ready for human merge"

# Human-only interactive merge gate (hard-refuses if PI_ROLE is set; requires /dev/tty [y/N])
~/pi-swarm.sh approve-merge my-project --cleanup

# Watch what is running in a plain terminal (read only)
~/pi-swarm.sh watch

# Check status, active worktrees, Ollama VRAM guard, or attach
~/pi-swarm.sh status
~/pi-swarm.sh check-vram ollama/qwen3.8:27b
~/pi-swarm.sh attach
```

See the [Muse runbook](docs/QUEUE-GATES.md#7-muse-verify-structured-handoffs-on-the-legion)
for stage limits, revision recovery and receipt locations.

### From Windows PowerShell
```powershell
# Check status, launch a Swarm Task, delegate, peek, or approve merge
.\scripts\swarm.ps1 status
.\scripts\swarm.ps1 dispatch ~/code/my-project feat-tests "Add unit tests" -Plan "~/code/plan.json"
.\scripts\swarm.ps1 job-init -Repo "~/code/my-project" -TaskId "feat-cli" -Mode free -Budget 0 -Plan "~/code/plan.json" -Purpose "Build CLI"
.\scripts\swarm.ps1 peek worker1 -Lines 80
.\scripts\swarm.ps1 approve-merge -TaskId "feat-cli" -Cleanup

# Sync & build the bundled Pi Swarm Voice MCP App plugin
.\scripts\06-install-voice-plugin.ps1

# Install non-admin Windows logon autostart (select just one local backend)
.\scripts\install-autostart.ps1 -BackendProfile basalt -RunNow

# Run Windows repo verification (see CI checks below for the full test matrix)
.\tests\Verify-Repo.ps1

# Publish docs/wiki/*.md cleanly to GitHub Wiki
.\scripts\sync-wiki.ps1 -DryRun
```

---

## Customizing for Your Hardware

| GPU VRAM | Recommended `local_fast` (`worker1`) | Recommended `local_heavy` (`worker2` / offline) | Recommended `PI_MAX_PARALLEL` |
|---|---|---|---|
| **8 GB VRAM** | `ollama/qwen3.5:4b` or `qwen2.5-coder:7b` (Q4) | `ollama/qwen3.5:9b` (spills partially to RAM) | `1` |
| **12 GB VRAM** *(Reference gaming-laptop RTX 5070 Ti)* | `ollama/qwen3.5:9b` (~6.1 GB, 100% VRAM) | `ollama/qwen3.8:27b` (~17 GB, queue separately) | `2` (sharing `9b`) |
| **24 GB+ VRAM** | `ollama/qwen3.5:9b` or `qwen3.8:27b` | `ollama/qwen3.8:27b` or `32b` models | `2–3` |

Environment overrides supported across scripts:
- `PI_CODE_DIR` (default `~/code`) — Canonical WSL ext4 workspace directory (existing `~/repos/` paths remain supported).
- `PI_TMUX_SESSION` (default `pi`) — Target `tmux` session name.
- `PI_SSH_PUBKEY` — Custom SSH public key to authorize in `scripts/03-wsl-pi-tmux-ssh.ps1`.
- `PI_LEAD_ALLOW_EDITS=1` — Escape hatch to disable `--exclude-tools write,edit` / `PI_LEAD_STRICT=1` on `lead`.
- `PI_BUDGET_CAP_USD` (default `0.50`; `0` in Free Mode) — Shared per-task paid spend cap enforced by `damage-control.ts`.
- `PI_FORCE_27B=1` — Bypass the 12 GB VRAM guard warning when loading `27b` alongside warm `9b`.

---

## Documentation & GitHub Wiki

- **[Using Pi Swarm](docs/wiki/Using-Pi-Swarm.md)** — What it is and how to use it. Start here.
- **[Agent failover plan](docs/AGENT-FAILOVER-PLAN.md)** — A proposal for moving between accounts automatically. Not built.
- **[Pi Swarm retrospective](docs/PI-SWARM-BLOG.md)** — What we built on the Legion, what Muse verified live, and what's next to test.
- **[Backend profile and Free Mode runbook](docs/BACKEND-PROFILE-RUNBOOK.md)** — Switch Basalt/Ollama, verify isolated Pi, and restore Whisper on rollback.
- **[Legion acceptance and upgrade](docs/LEGION-HARDENING-RUNBOOK.md)** — Fresh setup, config backup/restore, migration + re-benchmark, and evidence to collect.
- **[Supply-chain and security audit](docs/SUPPLY-CHAIN.md)** — What is pinned, what Muse must verify on the host, and settings for Brian.
- **[Mistral 5 Nano/Flash evaluation](docs/MISTRAL-API-TIER-RUNBOOK.md)** — Opt-in tooling is implemented in [`scripts/mistral_tier.py`](scripts/mistral_tier.py) and tested against a loopback mock. Local Qwen remains the default. Live setup and paid evaluation require Brian's approval; the runbook covers caps and evaluation gates.
- **[Standalone voice page](docs/VOICE-PAGE.md)** — Local recording, transcription, and Herdr-first dispatch outside the Muse frame.
- **[Domain model](docs/DOMAIN-MODEL.md)** — Task states, receipt-gated merges, and paid-call checks.
- **[pi-vctx evaluation runbook](docs/VCTX-EVAL-RUNBOOK.md)** — Opt-in comparison with vanilla Pi; not a rollout or a measured improvement.
- **[Agents Panel](docs/AGENTS-PANEL.md)** — Usage and limits from local collector and snapshot files, not live provider queries.
- **[GitHub Wiki](https://github.com/sumoward/pi-legion-setup/wiki)** (source in [docs/wiki/](docs/wiki/), published via `scripts/sync-wiki.ps1`) — 12 operational pages including **Architecture & State Schema**, **End-to-End Walkthrough**, **Troubleshooting & FAQ**, **Swarm Operations**, **Model Routing & Free Mode**, **Voice & Dispatch Interfaces**, **Autostart & Rollback**, **Safety & Testing**, and **AI Lessons Learned**.
- **[AI Lessons Learned](docs/AI-LESSONS-LEARNED.md)** — Engineering lessons from building and running Pi Legion.
- **[Historical trial logs](docs/archive/README.md)** — December Legion, Herdr, and Basalt trial records, not current setup instructions.

Treat [`docs/wiki/`](docs/wiki/) as the source of truth if the published wiki lags. Publishing is a separate maintainer step; preview with `scripts/sync-wiki.ps1 -DryRun`.

## Run the CI tests locally

With Node.js 22.24.0, Python 3.12.16, and Bun 1.5.0:

```bash
npm ci
npm run typecheck
npm test
npm run test:meeting
npm run test:python
(cd plugins/pi-swarm-voice && bun install --frozen-lockfile && bun test && bun run build)
```

These checks use local fixtures and stubs, not the Legion. See [the CI workflow](.github/workflows/ci.yml) for the syntax, encoding, config and leak scans.

## Repo Map

- [RUN-ALL.bat](RUN-ALL.bat) / [RUN-ALL.ps1](RUN-ALL.ps1) — Idempotent one-click orchestrator
- [scripts/](scripts/) — Steps `01`–`06` (`06-install-voice-plugin.ps1`), Windows dispatcher (`swarm.ps1`), Wiki publisher (`sync-wiki.ps1`), non-admin logon autostart (`install-autostart.ps1`, `legion-autostart.ps1`, `uninstall-autostart.ps1`), shared PowerShell 5.1 library (`lib/Common.ps1`), and `audit-extension.ps1`
- [wsl/](wsl/) — `pi-swarm.sh` (tmux wall and structured job CLI), `pi_handoff.py` (v3 stage receipts and merge gate), `pi-worktree.sh` (worktrees, checkpoints and `--fresh`), `pi-github-dispatch.sh` (GitHub Actions runner bridge)
- [plugins/pi-swarm-voice/](plugins/pi-swarm-voice/) — Bundled Antigravity MCP App voice/wall dashboard (TypeScript + Bun + unit tests)
- [supervisor/](supervisor/) — `pi-supervisor.sh` (headless queue runner with timeout, budget enforcement, `done/`/`failed/`), `systemd/` units, `task-example.json`
- [config/](config/) — `models.windows.json`, `models.wsl.json`, `model-fallback.json`, `model-routing.yaml`, `damage-control-rules.yaml`, `tmux.conf`, `wslconfig.example`
- [extensions/local-templates/](extensions/local-templates/) — Self-authored, zero-dependency `damage-control.ts`, `free-mode.ts`, `purpose-gate.ts`, `tilldone.ts`
- [.github/workflows/](.github/workflows/) — `ci.yml` (`ubuntu-latest` CI quality, syntax, secret & Tailscale IP gate) and `pi-swarm-dispatch.yml` (owner-gated `legion-wsl` dispatcher)
- [docs/](docs/) & [docs/wiki/](docs/wiki/) — Operational guides (`WHISPER-DICTATION.md`, `VOICE-OPTIONS.md`), handover, reboot checklist, and full GitHub Wiki source
- [tests/](tests/) — `Verify-Repo.ps1` & `safety-templates.test.ts`

## No Secrets Policy
Never commit API keys, tokens, passwords, private keys, or Tailscale `100.x.y.z` IPs (enforced automatically by `tests/Verify-Repo.ps1` and `.github/workflows/ci.yml`).
