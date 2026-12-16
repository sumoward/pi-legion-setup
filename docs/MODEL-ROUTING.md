# Model Routing & Cost Controls

## 1. Core Principle: "Ands, Not Ors"
- **80% Leader / Chat Layer**: Muse, Antigravity (Gemini / Google AI Pro), and Devin handle high-level planning, personal workflows, browser/IDE tasks, and hard PR reviews.
- **20% Owned Execution Layer (Pi)**: Pi runs locally on Brian's Legion (Windows for direct voice chat; WSL2 + tmux for parallel worktree agents) with a **zero-cost local fallback** so Brian is never token-poor.

## 2. Verified Legion Hardware & Local Ollama Tiers
Verified on 2026-12-16:
- **GPU**: NVIDIA GeForce RTX 5070 Ti Laptop GPU (`12,227 MiB` VRAM, driver `616.56`)
- **CPU / RAM**: AMD Ryzen 9 9955HX 16-Core, `63.3 GB` RAM
- **Single Ollama Instance**: Windows native `ollama 0.40.21` on `http://localhost:11434` (NO second Ollama inside WSL2).

| Tier | Model | Size | Fit on Legion | Speed / Role | Cost |
|---|---|---|---|---|---|
| `local_fast` | `ollama/qwen3.5:9b` | 6.6 GB | 100% in 12 GB VRAM | Fast daily chat (Win+H), scouting, tests, small edits | \$0 |
| `local_heavy` | `ollama/qwen3.8:27b` | 17 GB | ~11 GB VRAM + ~6 GB RAM | Slower, stronger: hard local debugging & multi-file diffs | \$0 |

> **VRAM Rule**: Keep `max_concurrent_local_llm_requests: 1` when running `qwen3.8:27b`, or run 2 parallel `qwen3.5:9b` worktree agents only when they are staggered (Ollama queues inference requests automatically, preventing OOM, but switching between 9B and 27B repeatedly causes reload latency).

## 3. Cloud & Chat-Layer Routing (No Purchases Made)
- **Antigravity & Devin**: Not Pi `/login` providers. They act as the **Chat / Dispatch Layer**, writing task specs to Google Drive (`01 - Handoffs`), GitHub Issues, or dispatching via SSH/Tailscale into WSL2 tmux.
- **Kimi K3.1 / OpenRouter (Optional Future)**: Explicitly **disabled by default** in `config/model-routing.yaml`. No subscription or API credits have been purchased. If Brian later chooses to enable Kimi or OpenRouter:
  1. Verify provider ToS for automated/CLI usage.
  2. Enter the API key **directly in Pi** or local environment variables — **never** commit keys to this repo, Google Drive, or chat logs.

## 4. Token-Poor Mode
When cloud quotas are exhausted, offline, or daily spend hits the cap (\$5/day default):
1. Router automatically forces `ollama/qwen3.5:9b` (escalating to `ollama/qwen3.8:27b` for complex reasoning).
2. **Tilldone** + **Purpose Gate** + **Damage Control** stay mandatory — deterministic hook-enforced task lists compensate for smaller local models.

## 5. Cost Ledger Format
Every Pi supervisor run appends a single JSON line to `~/pi-logs/cost-ledger.jsonl`:
```json
{"ts":"2026-12-16T09:00:00Z","taskId":"TASK-20261216-001","provider":"ollama","model":"qwen3.5:9b","tokensIn":14200,"tokensOut":2100,"costUsd":0.0}
```
