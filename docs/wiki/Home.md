# Pi Legion Setup Wiki

Welcome to the operational wiki for **Pi Legion Setup**, a Windows 11 + WSL2 multi-agent coding swarm with isolated worktrees, human-only merges and the bundled **Pi Swarm Voice** MCP App.

**New here? Start with [[Using Pi Swarm|Using-Pi-Swarm]].**

On 29 December 2026 the Legion rebooted and brought everything back by itself: Basalt, CPU Whisper, the queue and the agent wall. Queue jobs then ran from start to finish at $0. That is a dated result, not a current health check. See [[Legion Runbooks & Verification|Legion-Runbooks-and-Verification]] for what's merged, what's been exercised on the Legion, and what still needs a live run.

The walkthrough below describes the merged structured job path. It checks the resident Basalt or Ollama profile, runs headless stages in WSL, and leaves the interactive wall alone. The structured workflow has only been tested with stand-ins. The queue is a separate path and has run live.

## Structured Local Job Architecture

```mermaid
flowchart LR
    Operator["Host operator"] --> Plan["Lead plans"]
    Plan --> Build["Worker1 builds"]
    Build --> Freeze["Operator commits and freezes candidate"]
    Freeze --> Review["Worker2 reviews detached snapshot"]
    Freeze --> Test["Shell tests separate detached snapshot"]
    Review --> Gate["Both receipts match frozen SHA"]
    Test --> Gate
    Gate --> Approve["Human confirms exact candidate"]
```

- **Hardware Reference**: gaming laptop (`AMD Ryzen 9 9955HX`, `64 GB RAM`, `RTX 5070 Ti 12 GB VRAM`)
- **One resident local profile**: Basalt by default, or Windows Ollama 9B explicitly. WSL uses mirrored loopback; local dispatch does not switch engines or fall back.
- **WSL2 jobs and interactive wall**: Structured jobs write v3 state and receipts without respawning the wall. The default interactive layout is a lead, three workers, and a plain shell. Tmux adds a separate `ops` window; use `PI_WORKER_COUNT=2` on a fresh tmux start for the legacy layout.
- **Voice & Dispatch Interfaces**: Bundled Pi Swarm Voice MCP App (`plugins/pi-swarm-voice/`), v2 Windows dispatcher (`scripts/swarm.ps1`), headless queue supervisor (`supervisor/pi-supervisor.sh`), owner-gated GitHub Actions runner (`legion-wsl`), and Tailscale SSH.

## Wiki Pages

- **[[Using Pi Swarm|Using-Pi-Swarm]]** — What it is, what it is for, and how to use it, with pictures.
- **[[Legion Runbooks & Verification|Legion-Runbooks-and-Verification]]** — Merged changes and dated live-versus-mocked evidence, including structured handoffs and launcher validation.
- **[[Architecture & State Schema|Architecture-and-State-Schema]]** — Structured v3 state and receipts, legacy v2 example, pane tags, and cost ledger.
- **[[End-to-End Walkthrough|End-to-End-Walkthrough]]** — Local plan, build, frozen candidate, review and tests, then human approval.
- **[[Swarm Operations|Swarm-Operations]]** — Interactive tmux wall, structured jobs, role ceilings, CLI and hotkeys.
- **[[Model Routing & Free Mode|Model-Routing-and-Free-Mode]]** — Stock failover, fail-closed WSL profiles, Kimi rates and budget guardrails.
- **[[Voice & Dispatch Interfaces|Voice-and-Dispatch-Interfaces]]** — Standalone voice page, bundled MCP app, `Win+H` dictation, Windows dispatcher, headless supervisor, and owner-gated GitHub Actions.
- **[[Autostart & Rollback|Autostart-and-Rollback]]** — Non-admin Windows logon autostart (`PiLegionAutostart`), post-reboot checks, and clean rollback commands.
- **[[Safety & Testing|Safety-and-Testing]]** — YAML-backed `damage-control.ts`, bash secret-read blocking, `approve-merge` human gate, `Verify-Repo.ps1`, Bun test suites, and GitHub Actions CI.
- **[[Troubleshooting & FAQ|Troubleshooting-and-FAQ]]** — Fixes for WSL2 `:11434` mirrored networking, `WSL_INTEROP` over SSH/systemd, Kimi cooldown resets, 12 GB VRAM thrashing, and dirty worktree blocks.
- **[[AI Lessons Learned|AI-Lessons-Learned]]** — Top 10 multi-agent, GPU/VRAM, observability, safety, and Windows/WSL2 lessons learned while building Pi Legion.

## Repository Guides

- [Domain model](https://github.com/sumoward/pi-legion-setup/blob/main/docs/DOMAIN-MODEL.md) — Task states, receipt-gated merges, and paid-call checks.
- [pi-vctx evaluation](https://github.com/sumoward/pi-legion-setup/blob/main/docs/VCTX-EVAL-RUNBOOK.md) — Opt-in comparison with vanilla Pi, not a rollout.
- [Agents Panel](https://github.com/sumoward/pi-legion-setup/blob/main/docs/AGENTS-PANEL.md) — Usage and limits from local collector and snapshot files.
