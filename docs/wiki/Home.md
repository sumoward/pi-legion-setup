# Pi Legion Setup Wiki

Welcome to the operational wiki for **Pi Legion Setup** — a self-owned, audit-first multi-agent coding swarm running on Windows 11 + WSL2 Ubuntu (`sumow`) + `tmux`, backed by **one Windows Ollama instance** (`qwen3.5:9b` / `qwen3.8:27b`) and Kimi-first automatic failover (`moonshot/kimi-k3.1-pro`).

## Pages

- **[Swarm Operations & Commands](Swarm-Operations.md)** — 4-pane `tmux` wall (`lead` / `worker1` / `worker2` / `shell`), real git worktrees under `~/code`, `.swarm/<task>.json` state files, Ollama `30m` keep-alive, and `pi-advisor-flow`.
- **[Windows AI -> WSL2 Swarm Dispatch](../WINDOWS-AI-SWARM-DISPATCH.md)** — How a single Windows AI chat (Windows Pi, Antigravity, PyCharm AI, local Devin) orchestrates the WSL2 swarm via `scripts/swarm.ps1`.
- **[Devin -> Legion GitHub Actions Runner](../DEVIN-PI-DISPATCH.md)** — How cloud Devin triggers the WSL2 Pi Swarm via GitHub Issues (`run-pi-swarm` label) or `workflow_dispatch` with zero open inbound ports.
- **[Logon Autostart](../AUTOSTART.md)** — Non-admin Windows logon autostart for native Ollama, WSL2 Ubuntu, 4-pane `tmux` wall, and Tailscale check.
- **[Model Routing](../MODEL-ROUTING.md)** — `fallback/builder` failover chain (`moonshot/kimi-k3.1-pro` -> `ollama/qwen3.8:27b` -> `ollama/qwen3.5:9b`), Antigravity ACP option, and `$0.50`/task Kimi budget cap.
- **[Safety Extensions & Policy](../../SAFETY-EXTENSIONS.md)** — Audit-first policy covering `@gotgenes/pi-permission-system`, `damage-control.ts`, `purpose-gate.ts`, `tilldone.ts`, and `pi-advisor-flow`.
- **[Rollback Guide](../ROLLBACK.md)** — Exact revert commands for Pi extensions, configs, git checkpoints, worktrees, and systemd services.
