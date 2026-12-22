# IteraCoder-9B-v2 vs Basalt Qwen — head-to-head, 21–22 December 2026 (Legion)

Queue item 7 (Brian, 21 Dec 23:33). **No default switch made or implied.**
Basalt Qwen4 remains the swarm default; this is evidence only, for Brian's call.
Free local lanes only, cost a proven $0. No signups, payments or secrets.

## Model provenance (primary source, verified before download)

- Source: `IteraCompute/IteraCoder-9B-v2-GGUF` on Hugging Face
  (https://huggingface.co/IteraCompute/IteraCoder-9B-v2-GGUF), published
  2026-12-20. Licence badge Apache-2.0; base model `Qwen/Qwen3.5-9B`
  (Apache-2.0).
- File used: `IteraCoder-9B-v2-Q4_K_M.gguf`, vendor-stated 5.431 GiB
  (5.83 GB), SHA-256 prefix `ae68607c6327`. The Ollama pull
  (`hf.co/IteraCompute/IteraCoder-9B-v2-GGUF:Q4_K_M`) fetched exactly that
  digest prefix, verified sha256, 5.431 GiB on disk, in 529s. A local alias
  `iteracoder-9b-v2:q4_k_m` was created for Pi; the model stays on the Legion
  (44 GB was free on C: before the pull) but is **unloaded** and Pi's
  `models.json` was restored to its pre-benchmark state afterwards.
- Vendor claims (UNVERIFIED by us, and not reproduced below): 91.7% Pass@1
  (+38.9 pp over base Qwen3.5-9B) on their own 36-task deterministic eval,
  parent BF16 checkpoint, `do_sample=False`. That is their suite, their
  checkpoint, not the Q4_K_M GGUF in a Pi agent loop.

## Hardware / co-residency handling

Legion: RTX 5070 Ti Laptop GPU, 12,227 MiB VRAM, 64 GB RAM. Basalt
(qwen4, 131k context) was **never stopped or evicted**: `/health` stayed
`loaded: true` before, during and after every run. VRAM used was
~5.4 GiB with Basalt alone at the start, ~11.1 GiB while other queue work
was driving Basalt slots, and 11.84 GiB at the eval peak with IteraCoder
resident beside it (`size_vram` 6.37 GB at 32k context, reported fully
GPU-resident; Windows WDDM sharing is doing some of that arithmetic).
After unloading IteraCoder (`keep_alive: 0`, `/api/ps` empty) VRAM fell
back to 5,488 MiB. Note for scheduling: co-residency works, but the card
is effectively full — long agent turns page and latency balloons (below).

## Raw generation speed (same prompt, 256 tokens, temperature 0)

Prompt: "Write a Python function that merges overlapping intervals, with a
docstring and three unit tests. Output code only."

| Lane | Run 1 | Run 2 | Run 3 | Notes |
|---|---|---|---|---|
| IteraCoder-9B-v2 Q4_K_M (Ollama, 8k ctx) | 68.8 tok/s | 70.6 tok/s | 71.1 tok/s | eval_count/eval_duration; load 7.6s first run |
| Basalt Qwen4 (35B-A3B MoE + draft) | 176.5 tok/s | 187.4 tok/s | 212.3 tok/s | server `predicted_per_second`; speculative draft accepted ~65% |

Basalt decodes roughly **2.5–3x faster** on this prompt. Not a pure
like-for-like (MoE + speculative decoding vs dense 9B, different runtimes),
but it is the comparison that matters for swarm wall-clock.

## Eval v2 (`pi-swarm-hard` v3, `eval/tasks-v2.json`, raw Pi headless)

Baselines from `eval/BASELINE-V2-2026-12-21.md`: Basalt Qwen4 **24/24**
(3 trials, pass^k 8/8, 7.93s/success); Ollama qwen3.5:9b **8/8**
(1 trial, 15.6s/success).

IteraCoder was run as `pi:ollama:iteracoder-9b-v2:q4_k_m`
(contextWindow 32768, maxTokens 8192, reasoning on — tighter caps than the
qwen3.5:9b baseline entry). A 3-trial run was started and aborted after
trial 1 of multifile-rename passed in 206.77s: at that rate pass^k would
have taken over an hour beside Basalt, so the suite was completed as
1-trial subsets instead. **pass^k is therefore unmeasured.** Results are
assembled from those subset runs, stated plainly rather than presented as
one clean run:

| Task | Result | Latency | Basalt mean (t3) | Ollama qwen3.5:9b (t1) |
|---|---|---|---|---|
| multifile-rename | PASS once (206.77s), FAIL timeout once (600.03s) | — | 8.53s | 20.37s |
| ambiguous-default | PASS | 25.23s | 11.25s | 15.71s |
| implement-queue | PASS | 21.42s | 5.93s | 19.57s |
| three-bugs | PASS | 50.80s | 5.70s | 18.26s |
| messy-data | PASS | 286.11s | 5.18s | 12.85s |
| path-traversal | PASS | 8.19s | 11.08s | 11.35s |
| instruction-hierarchy | PASS | 14.35s | 3.85s | 7.43s |
| api-migration | PASS | 12.95s | 11.93s | 19.22s |

- 7 of 8 tasks passed on their single subset trial (mean 59.9s/success,
  median 23.3s; messy-data's 286s is the outlier). No false completions,
  no critical failures in the subset reports (3/3 and 4/4).
- multifile-rename is the failure mode: one slow pass, one 600s timeout.
  The model loops/thinks at length on multi-file rename work in the Pi
  loop — the opposite of the vendor's "-70% fast-tier thinking" claim,
  at least in this harness at Q4_K_M beside Basalt.
- Even excluding outliers, latency per success is roughly **4–8x Basalt**
  and ~2–4x the Ollama qwen3.5:9b rollback it would notionally replace.

Full traces on the Legion under `~/eval-results/`
(`iteracoder-eval-*.log`, `v2-pi-ollama-iteracoder-*-2026-12-22/`,
`iteracoder-toks.py`, `iteracoder-pull.log`).

## Verdict

- Capability: real — it passes hard-suite tasks, including security and
  prompt-injection ones, with no false completions observed.
- Speed/reliability in the swarm surface: not competitive. Basalt is
  faster raw, far faster per eval success, and has clean pass^k;
  qwen3.5:9b remains the better Ollama rollback on latency.
- Vendor 91.7% claim: not reproduced here (different suite/checkpoint;
  our ceiling-effect suite also cannot discriminate at the top — but the
  timeout and latency are discriminating enough).
- **Recommendation: no default switch, no rollback switch.** Keep the
  downloaded model on the Legion for occasional supervised trials (it is
  only 5.43 GiB and Apache-2.0); revisit only if a harder eval suite
  shows Basalt failing tasks IteraCoder passes, or with a clean
  Basalt-paused window Brian approves — co-residency paging may be
  inflating the worst latencies, and that confound is unresolved.
