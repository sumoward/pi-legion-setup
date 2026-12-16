# Pi Legion Setup Wiki

Welcome to the operational wiki for **Pi Legion Setup** — a self-owned, audit-first multi-agent coding swarm running on Windows 11 + WSL2 Ubuntu (`sumow`) + `tmux`, backed by **one Windows Ollama instance** (`qwen3.5:9b` / `qwen3.8:27b`), Kimi-first automatic failover (`fallback/builder`), and one-command local-only **Free Mode** (`/free` -> `fallback/free`).

## Architecture at a Glance

- **Hardware**: Lenovo Legion Pro 7 (`AMD Ryzen 9 9955HX`, `64 GB RAM`, `RTX 5070 Ti 12 GB VRAM`)
- **Single Windows Ollama (`:11434`)**: Native Windows GPU inference (`OLLAMA_KEEP_ALIVE=30m`) shared into WSL2 over mirrored networking — no second Ollama install.
- **WSL2 Ubuntu `tmux` Swarm (`session: pi`)**: 4-pane wall (`lead`, `worker1`, `worker2`, `shell`) + live `ops` dashboard, isolated git worktrees under `~/code/.worktrees/`, and `.swarm/<task-id>.json` state files.
- **Voice & Dispatch Interfaces**: Pi Swarm Voice (Antigravity MCP App + Muse space), Windows AI `scripts/swarm.ps1`, GitHub Actions self-hosted runner (`legion-wsl`), and Tailscale SSH.

## Wiki Pages

- **[[Swarm Operations|Swarm-Operations]]** — 4-pane `tmux` wall, atomic `dispatch` workflow, real git worktrees, `.swarm/<task>.json` state files, and `pi-advisor-flow`.
- **[[Model Routing & Free Mode|Model-Routing-and-Free-Mode]]** — `fallback/builder` failover chain (`Kimi K3.1 Pro -> Qwen 27B -> Qwen 9B`), `/free` local-only extension (`fallback/free`), 12 GB VRAM discipline, and `$0.50`/task budget cap.
- **[[Voice & Dispatch Interfaces|Voice-and-Dispatch-Interfaces]]** — Pi Swarm Voice (Antigravity MCP App & Muse space), `Win+H` dictation, `scripts/swarm.ps1`, and Devin/GitHub Actions (`legion-wsl`) dispatch.
- **[[Autostart & Rollback|Autostart-and-Rollback]]** — Non-admin Windows logon autostart (`PiLegionAutostart`), post-reboot checks, and clean rollback commands.
- **[[Safety & Testing|Safety-and-Testing]]** — Audit-first extension policy, `@gotgenes/pi-permission-system`, `damage-control.ts`, `purpose-gate.ts`, `tilldone.ts`, `free-mode.ts`, and automated test suites.
- **[[AI Lessons Learned|AI-Lessons-Learned]]** — Top 10 multi-agent, GPU/VRAM, observability, safety, and Windows/WSL2 lessons learned while building Pi Legion.
