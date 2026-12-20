# Pi Legion Setup Wiki

Welcome to the operational wiki for **Pi Legion Setup**, a Windows 11 + WSL2 multi-agent coding swarm with isolated worktrees, human-only merges and the bundled **Pi Swarm Voice** MCP App.

Muse's 2026-12-20 evidence confirms a real Pi pane task on **Basalt** in **Herdr**; Ollama and tmux were retained for rollback. That is a dated observation, not a current health check. See [[Legion Runbooks & Verification|Legion-Runbooks-and-Verification]] for what's merged, what's been exercised on the Legion, and what still needs a live run.

The walkthrough below is for the stock Ollama/tmux path. Its `/free` hook is not network isolation; use the [WSL Free Mode launcher](https://github.com/sumoward/pi-legion-setup/blob/main/docs/BACKEND-PROFILE-RUNBOOK.md) when inference must stay local.

## Stock Ollama/tmux Architecture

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

- **[[Legion Runbooks & Verification|Legion-Runbooks-and-Verification]]** — Review fixes, Prompts 8–13, Kimi pricing, and the dated live-versus-mocked evidence.
- **[[Architecture & State Schema|Architecture-and-State-Schema]]** — Full `.swarm/<task-id>.json` v2 schema, `ACTIVE` pointer, `@pi_role` pane tags, `cost-ledger.jsonl`, and Windows/WSL file map.
- **[[End-to-End Walkthrough|End-to-End-Walkthrough]]** — Step-by-step 3-minute `$0.00` Free Mode tutorial from `job-init` through parallel build/review/test to human `approve-merge`.
- **[[Swarm Operations|Swarm-Operations]]** — 4-pane `tmux` wall, Swarm Task Mode (`job-init`, `delegate`, `job-done`, `approve-merge`), strict `lead` mode, `--fresh` worktrees, and `check-vram`.
- **[[Model Routing & Free Mode|Model-Routing-and-Free-Mode]]** — Stock failover, fail-closed WSL profiles, Kimi rates and budget guardrails.
- **[[Voice & Dispatch Interfaces|Voice-and-Dispatch-Interfaces]]** — Bundled Pi Swarm Voice MCP App, `Win+H` dictation, v2 `scripts/swarm.ps1`, headless `pi-supervisor.sh`, and owner-gated GitHub Actions (`legion-wsl`).
- **[[Autostart & Rollback|Autostart-and-Rollback]]** — Non-admin Windows logon autostart (`PiLegionAutostart`), post-reboot checks, and clean rollback commands.
- **[[Safety & Testing|Safety-and-Testing]]** — YAML-backed `damage-control.ts`, bash secret-read blocking, `approve-merge` human gate, `Verify-Repo.ps1`, Bun test suites, and GitHub Actions CI.
- **[[Troubleshooting & FAQ|Troubleshooting-and-FAQ]]** — Fixes for WSL2 `:11434` mirrored networking, `WSL_INTEROP` over SSH/systemd, Kimi cooldown resets, 12 GB VRAM thrashing, and dirty worktree blocks.
- **[[AI Lessons Learned|AI-Lessons-Learned]]** — Top 10 multi-agent, GPU/VRAM, observability, safety, and Windows/WSL2 lessons learned while building Pi Legion.
