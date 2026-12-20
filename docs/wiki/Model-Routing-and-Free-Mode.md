# Model Routing & Free Mode

The legacy fallback chains below are for the stock Ollama setup. The Legion's dated Basalt deployment is documented under [[Legion Runbooks & Verification|Legion-Runbooks-and-Verification]].

## 1. Failover Chains (`config/model-fallback.json`)

| Virtual Model | Chain | Behavior |
|---|---|---|
| **`fallback/builder`** (default) | `moonshot/kimi-k3.1-pro` -> `ollama/qwen3.8:27b` -> `ollama/qwen3.5:9b` | Cloud-first planning/review with automatic 30-minute cooldown (`1800000` ms) on HTTP `429`/`402`/`529`, rate limit, quota, insufficient balance, or overload. |
| **`fallback/free`** (`/free`) | `ollama/qwen3.8:27b` -> `ollama/qwen3.5:9b` | 100% local, zero-cost execution on Windows Ollama. |

Check failover state anytime with `/fallback` or clear cooldowns with `/fallback reset`.

## 2. Free Mode (`/free`)

`extensions/local-templates/free-mode.ts` selects and checks a local route:

- **Commands**: `/free` (toggle), `/free on`, `/free off`, `/free status`.
- **Headless / Swarm env var**: Set `PI_FREE_MODE=1` and choose the local-only `fallback/free` chain. `PI_BUDGET_CAP_USD=0` sets the budget; it does not enable the Free Mode extension.
- **Limits**: Treat these hooks as guardrails, not a network boundary. Pi 1.10.0 catches request-hook exceptions and returns the payload, so do not rely on a throw to stop cloud traffic. The updated hook recognises Ollama and Basalt as local; keep paid providers out of a local-only configuration.
- **Visibility & Ledger**: Displays a `FREE $0` status badge and appends `$0` cost entries to `~/.pi/agent/free-mode-cost.jsonl`.

### Fail-closed WSL Free Mode (Prompt 9)

The [backend profile runbook](https://github.com/sumoward/pi-legion-setup/blob/main/docs/BACKEND-PROFILE-RUNBOOK.md) separates Windows backend switching from the WSL Pi launcher. The Basalt profile uses `basalt/qwen4` with Whisper off; the Ollama rollback profile uses `ollama/qwen3.5:9b` with Whisper. They are explicit switches, not per-request failover.

From a trusted WSL worktree, follow the prerequisites and smoke test for `python3 wsl/pi_local.py basalt --smoke` (or `ollama --smoke` for the rollback profile). The launcher uses an isolated network namespace and a bridge to the selected loopback model endpoint; it refuses to fall back to an unrestricted launch. The WSL sandbox, not the stock hook or budget, supplies the network boundary. Prompt 9's live profile switch and sandbox acceptance were not run.

### Resident Profiles for Local Jobs

Merged wall, queue and GitHub dispatch paths use the checked resident profile, not the legacy interactive fallback chain. Basalt is the default; select Ollama explicitly when it is the approved resident backend. `pi_local.py <profile> --check` checks readiness without switching engines; an unavailable profile holds the job instead of falling back. Basalt’s relay sends a per-pane affinity key, but real slot and prefix-cache reuse still need evidence. The [reviewer role template](https://github.com/sumoward/pi-legion-setup/blob/main/config/pi-roles.example.json) is an opt-in example, not installed automatically. These efficiency changes are mock-tested only.

## 3. 12 GB VRAM Discipline & Admission Guard

One Windows native Ollama (`http://localhost:11434`, `OLLAMA_KEEP_ALIVE=30m`) serves both Windows Pi and WSL2 Pi over mirrored networking.

| Tier | Model | Footprint | Recommended Role |
|---|---|---|---|
| `local_fast` | `ollama/qwen3.5:9b` | ~6.1–6.6 GB (100% VRAM) | Fast daily chat (`Win+H`), `worker1` implementation & tests, parallel Free Mode panes |
| `local_heavy` | `ollama/qwen3.8:27b` | ~17 GB (~11 GB VRAM + RAM) | Heavy local debugging, `worker2` offline review (queued, not parallel with 9B) |

- **VRAM Admission Guard**: `~/pi-swarm.sh check-vram <model>` inspects `http://localhost:11434/api/ps` and warns when `27b` is requested while `9b` is actively serving another busy worker. Pass `--force-27b` or `PI_FORCE_27B=1` to override intentionally. Structured `job-init` instead checks the selected resident local profile.

## 4. Shared Cost Controls & Ledger

- **Shared Per-Task Budget**: `damage-control.ts` tracks paid turns and applies its tool gate at `PI_BUDGET_CAP_USD` (`$0.50` by default). Budget tracking is not a provider-side spend limit.
- **Live Sync Across Panes**: Every `turn_end` appends to `~/pi-logs/cost-ledger.jsonl` and atomically updates `.cost` and `.workers[PI_ROLE].cost` in `~/code/.swarm/<task-id>.json` (and `<repo>/.swarm/<task-id>.json`), so `lead` and `worker2` share one cap across separate Pi processes.
- **Secrets Hygiene**: `MOONSHOT_API_KEY` lives strictly in Windows User environment variables, forwards dynamically via `WSLENV=MOONSHOT_API_KEY` (with `/run/WSL/*_interop` auto-discovery over SSH/systemd), and is never stored on disk in WSL.
- **Kimi K3.1 Pro rates (PR #9)**: The Windows, WSL and Basalt example model configs use **$2.00 uncached input**, **$10.00 output**, **$0.20 cache read**, and **$2.00 default five-minute cache write**, each per million tokens. The VRAM dashboard estimates savings using uncached input/output only and makes no Kimi request; the ledger can also reflect cache usage. These are configured rates, not a live bill.

## 5. Opt-in Mistral API Tiers (Prompt 13)

[PR #10](https://github.com/sumoward/pi-legion-setup/pull/10) adds opt-in **Tier 1** (`mistral/mistral-5-nano-2612`) and **Tier 2** (`mistral/mistral-5-flash-2612`). **Tier 0 local Qwen remains the default** in the tier policy (Basalt or Ollama); Kimi is the Tier 3 comparison. Neither Mistral model belongs in the fallback chains or local profiles.

- The trial defaults are `$0.50` per eval job (`PI_BUDGET_CAP_USD`) and **`$1/day` UTC** (`PI_DAILY_BUDGET_CAP_USD`). A client-side cap is not a provider billing limit.
- Pi Eval acceptance used a loopback mock only. No live cloud verification or spend is recorded. The [rollout runbook](https://github.com/sumoward/pi-legion-setup/blob/main/docs/MISTRAL-API-TIER-RUNBOOK.md) requires the formal Basalt benchmark, live fail-closed WSL verification and explicit approval before paid evaluation or adoption.
