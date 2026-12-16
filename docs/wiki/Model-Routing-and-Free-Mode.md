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
- **Headless / Swarm env var**: Set `PI_FREE_MODE=1` to force Free Mode on startup.
- **Hard Cloud Block**: Intercepts `model_select`, `before_agent_start`, and `before_provider_request` to block Moonshot and all cloud providers while active.
- **Visibility & Ledger**: Displays a `FREE $0` status badge and appends `$0` cost entries to `~/.pi/agent/free-mode-cost.jsonl`.

## 3. 12 GB VRAM Discipline (Legion RTX 5070 Ti)

One Windows native Ollama (`http://localhost:11434`, `OLLAMA_KEEP_ALIVE=30m`) serves both Windows Pi and WSL2 Pi over mirrored networking.

| Tier | Model | Footprint | Recommended Role |
|---|---|---|---|
| `local_fast` | `ollama/qwen3.5:9b` | ~6.1–6.6 GB (100% VRAM) | Fast daily chat (`Win+H`), `worker1` implementation & tests |
| `local_heavy` | `ollama/qwen3.8:27b` | ~17 GB (~11 GB VRAM + RAM) | Heavy local debugging, `worker2` offline review |

> **Rule**: Avoid running `qwen3.8:27b` and `qwen3.5:9b` in parallel — keep `worker1` on `9b` and queue `27b` for heavy/offline review to prevent constant model reload latency.

## 4. Cost Controls & Advisor Flow

- **Per-task Kimi budget cap**: `$0.50` enforced by `damage-control.ts` (`PI_BUDGET_CAP_USD=0.50`).
- **Advisor Flow (`pi-advisor-flow`)**: Uses `ollama/qwen3.5:9b` as executor and `moonshot/kimi-k3.1-pro` (falling back to `ollama/qwen3.8:27b`) only at plan, failure, and completion gates, with secret redaction enabled.
- **Secrets hygiene**: `MOONSHOT_API_KEY` is never committed to git or stored on disk in WSL; it lives in Windows User env and forwards dynamically via `WSLENV=MOONSHOT_API_KEY`.
