# Pi Legion Setup Wiki

Welcome to the operational wiki for **Pi Legion Setup** — a self-owned, audit-first multi-agent coding swarm running on Windows 11 + WSL2 Ubuntu + `tmux`, backed by **one Windows Ollama instance** (`qwen3.5:9b` / `qwen3.8:27b`), Kimi-first automatic failover (`fallback/builder`), engine-enforced `lead` delegation (`--exclude-tools write,edit`), one-command `$0.00` **Free Mode** (`/free` -> `fallback/free`), and the bundled **Pi Swarm Voice** MCP App (`plugins/pi-swarm-voice/`).

These guides describe the repo's stock Ollama/tmux setup. The [20 Dec deployment record](https://github.com/sumoward/pi-legion-setup/blob/main/docs/BASALT-DEFAULT-2026-12-20.md) reports Basalt and Herdr as Legion defaults, with Ollama and tmux retained for rollback. Current live state is unverified.

For upgrades, see the [Legion acceptance runbook](https://github.com/sumoward/pi-legion-setup/blob/main/docs/LEGION-HARDENING-RUNBOOK.md). The stock `/free` hook is not network isolation; use the [WSL Free Mode launcher](https://github.com/sumoward/pi-legion-setup/blob/main/docs/BACKEND-PROFILE-RUNBOOK.md).

## Architecture at a Glance

```mermaid
flowchart LR
    Human["Human / AI Dispatcher\n(Pi Swarm Voice / swarm.ps1 / GitHub)"] --> Swarm["WSL2 tmux 'pi:wall'\n(~/pi-swarm.sh, @pi_role)"]
    Swarm --> Lead["lead\n(--exclude-tools write,edit)"]
    Lead -->|delegate| W1["worker1 (wt1)\nollama/qwen3.5:9b"]
    Lead -->|delegate| W2["worker2 (wt2)\nfallback/builder or 9b"]
    Lead -->|delegate| Shell["shell (bash)\ntests & lint"]
    W1 --> State[".swarm/<task>.json\n+ cost-ledger.jsonl"]
    W2 --> State
    Swarm --> Ollama["Single Windows Ollama :11434"]
    State --> Approve["Human-Only Merge Gate\n~/pi-swarm.sh approve-merge"]
```

- **Hardware Reference**: gaming laptop (`AMD Ryzen 9 9955HX`, `64 GB RAM`, `RTX 5070 Ti 12 GB VRAM`)
- **Single Windows Ollama (`:11434`)**: Native Windows GPU inference (`OLLAMA_KEEP_ALIVE=30m`) shared into WSL2 over mirrored networking — no second Ollama install.
- **WSL2 Ubuntu `tmux` Swarm (`session: pi`)**: 4-pane wall (`lead`, `worker1`, `worker2`, `shell`) + live `ops` dashboard, isolated git worktrees under `~/code/.worktrees/`, and world-readable `.swarm/<task-id>.json` v2 state files.
- **Voice & Dispatch Interfaces**: Bundled Pi Swarm Voice MCP App (`plugins/pi-swarm-voice/`), v2 Windows dispatcher (`scripts/swarm.ps1`), headless queue supervisor (`supervisor/pi-supervisor.sh`), owner-gated GitHub Actions runner (`legion-wsl`), and Tailscale SSH.

## Wiki Pages

- **[[Architecture & State Schema|Architecture-and-State-Schema]]** — Full `.swarm/<task-id>.json` v2 schema, `ACTIVE` pointer, `@pi_role` pane tags, `cost-ledger.jsonl`, and Windows/WSL file map.
- **[[End-to-End Walkthrough|End-to-End-Walkthrough]]** — Step-by-step 3-minute `$0.00` Free Mode tutorial from `job-init` through parallel build/review/test to human `approve-merge`.
- **[[Swarm Operations|Swarm-Operations]]** — 4-pane `tmux` wall, Swarm Task Mode (`job-init`, `delegate`, `job-done`, `approve-merge`), strict `lead` mode, `--fresh` worktrees, and `check-vram`.
- **[[Model Routing & Free Mode|Model-Routing-and-Free-Mode]]** — `fallback/builder` failover chain (`Kimi K3.1 Pro -> Qwen 27B -> Qwen 9B`), `/free` local-only extension (`fallback/free`), 12 GB VRAM discipline, and shared `$0.50` / `$0.00` budget caps.
- **[[Voice & Dispatch Interfaces|Voice-and-Dispatch-Interfaces]]** — Bundled Pi Swarm Voice MCP App, `Win+H` dictation, v2 `scripts/swarm.ps1`, headless `pi-supervisor.sh`, and owner-gated GitHub Actions (`legion-wsl`).
- **[[Autostart & Rollback|Autostart-and-Rollback]]** — Non-admin Windows logon autostart (`PiLegionAutostart`), post-reboot checks, and clean rollback commands.
- **[[Safety & Testing|Safety-and-Testing]]** — YAML-backed `damage-control.ts`, bash secret-read blocking, `approve-merge` human gate, `Verify-Repo.ps1`, Bun test suites, and GitHub Actions CI.
- **[[Troubleshooting & FAQ|Troubleshooting-and-FAQ]]** — Fixes for WSL2 `:11434` mirrored networking, `WSL_INTEROP` over SSH/systemd, Kimi cooldown resets, 12 GB VRAM thrashing, and dirty worktree blocks.
- **[[AI Lessons Learned|AI-Lessons-Learned]]** — Top 10 multi-agent, GPU/VRAM, observability, safety, and Windows/WSL2 lessons learned while building Pi Legion.
