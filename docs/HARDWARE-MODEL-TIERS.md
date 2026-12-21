# Hardware / model tiers

Free + local first, on hardware the user already has. Sizes below are
4-bit (Q4_K_M) download sizes from Ollama/Hugging Face listings checked
2026-12-20; runtime memory is weights + KV cache + overhead, so leave
headroom. Capability notes are estimates until the eval gate runs on
the actual machine — `swarm-history/hardware.py` recommends a tier,
then the eval harness proves or demotes it.

| Hardware | Model (free, open licence) | Size | Context | Workers | Honest capability |
|----------|----------------------------|------|---------|---------|-------------------|
| CPU-only / light laptop (Dell Latitude 5310 class, integrated GPU) | Qwen2.5-Coder 1.5B, Qwen3 1.7B (Apache-2.0) — or remote Legion worker over Tailscale | ~1–1.2GB | 8K | 1 | Control plane, dashboard, queue, tiny edits/completion. Not useful autonomous coding; the Dell's real lane is dispatching to the Legion's Basalt at $0. |
| 4GB VRAM | Qwen3 4B, Qwen2.5-Coder 3B (Apache-2.0) | ~1.9–2.5GB | 16K | 1 | Simple functions, explanations, small patches with tests. Escalate multi-file work. |
| 6GB VRAM | Qwen2.5-Coder 7B (Q3) or Qwen3 4B (Apache-2.0) | ~2.5–4.7GB | 16K | 1 | Single-file features, sequential roles. |
| 8GB VRAM | Qwen2.5-Coder 7B (Apache-2.0) | 4.7GB | 32K | 2 | Useful single-feature coding; review sequentially. |
| 12GB VRAM + 64GB RAM (Brian's Legion, RTX 5070 Ti Laptop) | Qwen2.5-Coder 14B (Apache-2.0); Basalt Qwen4-35B-A3B MoE with RAM offload (current default, 128K, ~176 tok/s gate) | 9GB / MoE | 64–128K | 3–4 | Real swarm work: lead/worker1/worker2/shell, eval-proven. MoE + RAM offload is the gaming-laptop trick. |
| 16GB VRAM | Qwen2.5-Coder 14B Q6, Devstral Small 2 24B tight (Apache-2.0) | 9–15GB | 64K | 3 | Stronger repair/refactor; 24B only short context. |
| 24GB VRAM | Qwen3-Coder 30B-A3B (Apache-2.0, 256K native), Devstral Small 2 24B (Apache-2.0) | 15–19GB | 128K | 4 | Best local tier: agentic multi-file work, parallel workers. |
| 48GB+ RAM/unified (future) | Qwen3-Coder-Next 80B-A3B (Apache-2.0) | ~52GB Q4 | 256K | 4+ | Slots in via registry + eval gate; not required. |

Licence notes: Qwen coder/Qwen3 and Devstral Small lines are
Apache-2.0. Devstral 2 (123B) is modified MIT with a revenue cap —
usable but not the default recommendation. Avoid non-commercial
licences (e.g. Codestral) in the default registry.

## Graceful degradation

In order, before giving up or paying:

1. Shrink context (128K → 64K → 32K → 16K → 8K).
2. Fewer parallel workers (4 → 3 → 2 → 1), then sequential roles.
3. Lower quantization (Q6 → Q4 → Q3) or a smaller model in the tier.
4. Split the feature smaller; more eval-gated steps.
5. Remote free worker on the tailnet (Dell → Legion).
6. Free cloud tier, labelled free in the ledger.
7. Paid escalation, only on a defined gate failure, recorded with
   reason and cost.

## Auto-detect flow

`hardware.py` detects GPU/VRAM/RAM, recommends tier/model/quant/
context/workers, then: install model → smoke tool-call test → eval
gate (pass@k, pass^k, false-completion) → ledger entry with the
proven tier. A model that fails the gate is demoted in the registry
for that hardware, whatever its benchmark claims.
