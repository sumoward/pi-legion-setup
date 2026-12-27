# Model Routing & Cost Controls

## 1. Core Principle: "Ands, Not Ors"
- **Chat / Orchestration Layer**: Antigravity (Pi Swarm Voice MCP App), Muse, PyCharm AI handle high-level planning, voice/UI orchestration, and PR reviews.
- **Owned Execution Layer (Pi)**: The setup targets Pi `1.12.0` on Brian's Legion (Windows for direct `Win+H` chat; WSL2 + Herdr (default; tmux fallback) for parallel worktree agents) with automatic cloud-to-local failover (`fallback/builder`) and a one-command `$0.00` **Free Mode** (`/free` -> `fallback/free`) so Brian is never token-poor.

---

## 2. Verified Legion Hardware & Local Ollama Tiers

- **GPU**: NVIDIA GeForce RTX 5070 Ti Laptop GPU (`12,227 MiB` VRAM)
- **CPU / RAM**: AMD Ryzen 9 9955HX 16-Core, `63.3 GB` RAM
- **Single Ollama Instance**: Windows native Ollama on `http://localhost:11434` (`OLLAMA_KEEP_ALIVE=30m`), shared into WSL2 over mirrored networking (**no second Ollama inside WSL2**).

| Tier | Model | Size | Fit on 12 GB Legion | Speed / Role | Cost |
|---|---|---|---|---|---|
| `local_fast` | `ollama/qwen3.5:9b` | ~6.1–6.6 GB | 100% in 12 GB VRAM | Fast daily chat (`Win+H`), `worker1` builder & tests, parallel Free Mode swarm | `$0.00` |
| `local_heavy` | `ollama/qwen3.8:27b` | ~17 GB | ~11 GB VRAM + ~6 GB RAM | Hard local debugging & offline multi-file review (queue; do not run parallel with 9B) | `$0.00` |
| `cloud_advisor` | `moonshot/kimi-k3.1-pro` | Cloud API | 0 GB VRAM | `lead` planning/delegation & `worker2` review gates via `fallback/builder` | Capped (`$0.50`/task) |

---

## 3. Failover Chains (`config/model-fallback.json`)

Powered by audited `@erikenz/pi-model-fallback` (30-minute cooldown `1800000` ms on HTTP `429`/`402`/`529`, rate limit, quota, insufficient balance, or overload):

| Virtual Model | Chain | Behavior |
|---|---|---|
| **`fallback/builder`** (default hybrid) | `moonshot/kimi-k3.1-pro` -> `ollama/qwen3.8:27b` -> `ollama/qwen3.5:9b` | Kimi-first advisor with automatic free local degradation |
| **`fallback/free`** (`/free` local-only) | `ollama/qwen3.8:27b` -> `ollama/qwen3.5:9b` | Strict `$0.00` local Windows Ollama only |

Check cooldown status anytime with `/fallback` or clear cooldowns with `/fallback reset`.

### 12 GB VRAM Admission Guard (`check-vram`)
Because `qwen3.8:27b` (~17 GB) evicts `qwen3.5:9b` (~6.1 GB) from the 12 GB RTX 5070 Ti:
- Parallel Free Mode (`job-init ... free 0`) shares warm `ollama/qwen3.5:9b` across panes by default.
- `~/pi-swarm.sh check-vram <model>` (also invoked automatically by `job-init` and `spawn`) queries `http://localhost:11434/api/ps` and warns when `27b` is requested while `9b` is actively serving another busy worker (override with `--force-27b` or `PI_FORCE_27B=1`).

---

## 4. Free Mode (`/free`) & Budget Enforcement

For fail-closed local-only Pi, use the [backend profile and isolated WSL launch](BACKEND-PROFILE-RUNBOOK.md). This section describes the legacy routing and budget hooks, not that isolation boundary.

- **`/free` (`extensions/local-templates/free-mode.ts`)**: Selects the local-only fallback, displays a `FREE $0` badge, and logs `$0` turns to `~/.pi/agent/free-mode-cost.jsonl`. Headless/swarm runs activate it via `PI_FREE_MODE=1`. See [Free Mode limits](wiki/Model-Routing-and-Free-Mode.md#2-free-mode-free); the hooks are not a network boundary.
- **Shared Per-Task Budget Cap (`extensions/local-templates/damage-control.ts`)**:
  - Default hybrid cap: **`$0.50` per task** (`PI_BUDGET_CAP_USD=0.50`).
  - Free Mode cap: **`$0.00`** (`PI_BUDGET_CAP_USD=0`), which blocks any paid provider call or spend `> $0.00` while permitting `$0.00` local Ollama turns.
  - Every `turn_end` appends a JSONL entry to `~/pi-logs/cost-ledger.jsonl` and atomically updates `.cost` + `.workers[PI_ROLE].cost` in `~/code/.swarm/<task-id>.json` (and `<repo>/.swarm/<task-id>.json`). Before every `tool_call`, `damage-control.ts` reads shared task spend so `lead` and `worker2` share a single `$0.50` budget cap.
- **Secret Hygiene**: `MOONSHOT_API_KEY` lives strictly in Windows User environment variables, forwards via `WSLENV=MOONSHOT_API_KEY` (with automatic `/run/WSL/*_interop` socket discovery over SSH/systemd), and is never committed or written to WSL disk.

---

## 5. Cost Ledger Format (`~/pi-logs/cost-ledger.jsonl`)

Example with uncached Kimi input:

```json
{"ts":"2026-12-16T09:00:00Z","taskId":"feat-cli","role":"lead","provider":"moonshot","model":"kimi-k3.1-pro","tokensIn":14200,"tokensOut":2100,"totalTokens":16300,"costUsd":0.0494}
```

---

## 6. Planned Future Tier (Plan Only — Not Active)

See **[docs/MISTRAL-API-TIER-PLAN.md](MISTRAL-API-TIER-PLAN.md)** for the Prompt 13 plan covering a proposed Mistral 5 Nano/Flash API tier, daily/per-job spend caps, fail-closed Free Mode compatibility (`wsl/pi_local.py`), and eval criteria. No Mistral provider config, account, key, or cloud call path exists in this repository.
