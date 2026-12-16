# Model Routing & Free Mode

## 1. Failover Chains (`config/model-fallback.json`)

| Virtual Model | Chain | Behavior |
|---|---|---|
| **`fallback/builder`** (default) | `moonshot/kimi-k3.1-pro` -> `ollama/qwen3.8:27b` -> `ollama/qwen3.5:9b` | Cloud-first planning/review with automatic 30-minute cooldown (`1800000` ms) on HTTP `429`/`402`/`529`, rate limit, quota, insufficient balance, or overload. |
| **`fallback/free`** (`/free`) | `ollama/qwen3.8:27b` -> `ollama/qwen3.5:9b` | 100% local, zero-cost execution on Windows Ollama. |

Check failover state anytime with `/fallback` or clear cooldowns with `/fallback reset`.

## 2. Free Mode (`/free`)

`extensions/local-templates/free-mode.ts` is a self-authored, zero-dependency Pi extension for guaranteed `$0` local-only runs:

- **Commands**: `/free` (toggle), `/free on`, `/free off`, `/free status`.
- **Headless / Swarm env var**: Set `PI_FREE_MODE=1` (or `PI_BUDGET_CAP_USD=0`) to enforce local-only execution on startup.
- **Hard Cloud Block**: Intercepts `model_select`, `before_agent_start`, and `before_provider_request` to block Moonshot and all cloud providers while active.
- **Visibility & Ledger**: Displays a `FREE $0` status badge and appends `$0` cost entries to `~/.pi/agent/free-mode-cost.jsonl`.

## 3. 12 GB VRAM Discipline & Admission Guard

One Windows native Ollama (`http://localhost:11434`, `OLLAMA_KEEP_ALIVE=30m`) serves both Windows Pi and WSL2 Pi over mirrored networking.

| Tier | Model | Footprint | Recommended Role |
|---|---|---|---|
| `local_fast` | `ollama/qwen3.5:9b` | ~6.1–6.6 GB (100% VRAM) | Fast daily chat (`Win+H`), `worker1` implementation & tests, parallel Free Mode panes |
| `local_heavy` | `ollama/qwen3.8:27b` | ~17 GB (~11 GB VRAM + RAM) | Heavy local debugging, `worker2` offline review (queued, not parallel with 9B) |

- **VRAM Admission Guard**: `~/pi-swarm.sh check-vram <model>` (also called automatically by `job-init` and `spawn`) inspects `http://localhost:11434/api/ps` and warns when `27b` is requested while `9b` is actively serving another busy worker. Pass `--force-27b` or `PI_FORCE_27B=1` to override intentionally.

## 4. Shared Cost Controls & Ledger

- **Shared Per-Task Budget Cap**: `damage-control.ts` enforces `$0.50` per task in hybrid mode (`PI_BUDGET_CAP_USD=0.50`) and `$0.00` in Free Mode (`PI_BUDGET_CAP_USD=0`, blocking any paid cloud request or spend `> $0` while permitting `$0` Ollama turns).
- **Live Sync Across Panes**: Every `turn_end` appends to `~/pi-logs/cost-ledger.jsonl` and atomically updates `.cost` and `.workers[PI_ROLE].cost` in `~/code/.swarm/<task-id>.json` (and `<repo>/.swarm/<task-id>.json`), so `lead` and `worker2` share one cap across separate Pi processes.
- **Secrets Hygiene**: `MOONSHOT_API_KEY` lives strictly in Windows User environment variables, forwards dynamically via `WSLENV=MOONSHOT_API_KEY` (with `/run/WSL/*_interop` auto-discovery over SSH/systemd), and is never stored on disk in WSL.
