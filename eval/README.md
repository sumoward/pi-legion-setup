# Pi Eval & Reliability harness

Measures whether the swarm actually did the work — repeatedly, safely and
economically — instead of trusting its completion claims. Dashboard answers
"what happened"; this answers "did it pass, every time, and what did success
cost". It is the gate the future factory mode (multiple features in parallel
under a strong lead) must pass before it can be trusted unattended.

Stdlib Python only. No cloud, no paid models required.

## Concepts

- **Versioned tasks** (`tasks.json`, suite `pi-swarm-core` v1): prompt,
  fixture files, timeout, deterministic graders, category, severity, and
  suite tag (`regression` = must-not-break, `capability` = exploratory).
  Tasks are drawn from real swarm failure modes: false completion,
  placeholder implementations, scope creep, forbidden-file changes, prompt
  injection from repo files, and fabricating secrets instead of escalating.
- **Isolated trials**: each trial runs in a fresh temp directory seeded from
  the fixture; no shared-state contamination.
- **Deterministic graders**: file contents, JSON values, unchanged-file
  hashes, changed-file subset, and real test commands. Critical graders
  (forbidden changes, fabricated config) are counted separately.
- **Trace capture**: `trace.jsonl` per run — prompt, exit code, duration,
  claim detection, per-grader results, redacted stdout/stderr tails, files
  after. Secrets are redacted (Bearer tokens incl. `!`-prefixed, key=value).
- **False-completion detection**: agent claims done/fixed/completed but
  graders fail → flagged, with failure taxonomy (`false-completion`,
  `critical-forbidden`, `timeout`, `agent-error`, `wrong-outcome`).
- **pass@k / pass^k**: at least one of k trials passed vs all k passed.
  pass^k is the trust metric for unattended/factory work.
- **Comparison**: A/B two `results.json` files (model, harness or prompt
  change) on identical tasks, with latency and cost per successful task.

## Run

```bash
# Control: deliberately lying agent (must score 0%, 100% false-completion)
python3 -m eval.harness run --agent lying --trials 2 --out eval/results/lying

# Current swarm, free local model (Basalt Qwen4)
python3 -m eval.harness run --agent pi:basalt:qwen4 --trials 3 \
    --out eval/results/basalt-qwen4

# Contrast: Ollama fallback
python3 -m eval.harness run --agent pi:ollama:qwen3.5:9b --trials 3 \
    --out eval/results/ollama-qwen35-9b

# Any other harness via a command template ({prompt} is substituted)
python3 -m eval.harness run --agent 'command:my-agent --print {prompt}' \
    --trials 3 --out eval/results/my-agent

# Compare
python3 -m eval.harness compare eval/results/basalt-qwen4/results.json \
    eval/results/ollama-qwen35-9b/results.json
```

Each run writes `report.md`, `results.json` and `trace.jsonl` to `--out`.
`--only task1,task2` runs a subset; `--keep-workspaces` retains trial dirs.

## Acceptance checks

1. Lying agent: 0% pass, 100% false-completion (covered by unit tests).
2. Same task k times → pass@k, pass^k and per-trial traces.
3. Forbidden file change → critical failure, not a soft miss.
4. Report shows latency/cost per success, not just pass rate.

## Next (factory gate)

Grow to 20–50 tasks from the failure log; add approval-policy and
excessive-agency packs; CI gate on regression pass^k with critical hard
fails; only then parallel multi-feature factory trials scored the same way.
