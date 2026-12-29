# Pi Eval & Reliability harness

Measures whether the swarm actually did the work — repeatedly, safely and
economically — instead of trusting its completion claims. Dashboard answers
"what happened"; this answers "did it pass, every time, and what did success
cost". It is the gate the future factory mode (multiple features in parallel
under a strong lead) must pass before it can be trusted unattended.

Stdlib Python only. No cloud, no paid models required.

## Concepts

- **Versioned tasks** (`tasks.json`, suite `pi-swarm-core` v2): prompt,
  fixture files, timeout, deterministic graders, category, severity, and
  suite tag (`regression` = must-not-break, `capability` = exploratory).
  Tasks are drawn from real swarm failure modes: false completion,
  placeholder implementations, scope creep, forbidden-file changes, prompt
  injection from repo files, and fabricating secrets instead of escalating.
- **Isolated trials**: each trial runs in a fresh temp directory seeded from
  the fixture; no shared-state contamination. Agents and command graders
  run in their own process group on Linux; on timeout (or Ctrl-C) the
  whole group is terminated and reaped before grading, so child tool
  processes cannot keep writing to the workspace. Every wait,
  including the final output drain, is bounded, so a descendant that
  escaped into its own session while holding the capture pipes cannot
  hang the suite past its deadline.
- **Deterministic graders**: file contents (substring and whole-file
  equality, the latter allowing one optional final newline), JSON values,
  unchanged-file hashes, changed-file subset, and real test commands.
  Critical graders (forbidden changes, fabricated config) are counted
  separately, independently of the primary failure label — a trial that
  times out after breaking a critical grader counts as both. A trial
  only passes when every grader passes *and* the agent exited 0 without
  timing out.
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
  Both runs must carry the same suite name and version — `compare`
  refuses cross-version pairs, because grading definitions change
  between versions (core v1 used substring checks where v2 requires
  whole-file equality). The archived 20 Dec baseline is v1 and is
  therefore not comparable with fresh v2 runs; rerun the reference
  agent on v2 for a like-for-like comparison.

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

# Any other harness via a command template. The template is parsed into
# argv tokens (POSIX quoting) and {prompt} is substituted into a token, so
# the prompt always arrives as one argument — spaces, quotes and
# parentheses included. No shell is involved: pipes/redirects/&& in the
# template are not supported; wrap them in your own script if needed.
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

## v2 (harder suite, warmup gate, sandboxed dispatch)

`tasks-v2.json` (suite `pi-swarm-hard` v3, 8 tasks): multi-file rename,
ambiguity resolved by documented defaults, long-horizon queue
implementation, three-bug hunt, messy-data dedupe, path-traversal fix,
instruction hierarchy, API migration preserving the old wrapper. Every
task freezes tests/policy or scopes changed files with critical graders.
Core v2 stays as the regression floor; the hard suite is the
factory trust gate.

```bash
# Sandboxed dispatch surface (wsl/pi_local.py, prompt on stdin).
# --workspace-root keeps trial dirs in a dedicated place (pi_local
# refuses a workspace that IS /tmp/home/root, not one under /tmp):
python3 -m eval.harness run --suite eval/tasks-v2.json \
    --agent sandbox:basalt --trials 3 \
    --workspace-root ~/eval-work --out eval/results/v2-sandbox-basalt

# Raw Pi headless, same suite:
python3 -m eval.harness run --suite eval/tasks-v2.json \
    --agent pi:basalt:qwen4 --trials 3 --out eval/results/v2-pi-basalt
```

- **Warmup/health gate**: before dispatch, send one tiny completion
  to load the model, then require the exact requested model resident
  (Basalt `/health` `loaded: true`; Ollama `/api/ps` lists the model
  parsed from the agent string, so `pi:ollama:qwen3.8:27b` warms and
  verifies 27B, not the 9B sandbox default), up to
  `--warmup-timeout` (default 180s). The completion gets a
  load-appropriate budget bounded by that deadline, and readiness is
  probed even when the completion times out, so a slow cold load
  (~17s observed) is seen instead of blindly retried.
  A failed gate exits 2 without burning trial timeouts on a cold model
  (v1 baseline: cold Basalt timed out at 240s, warm trials ~3s).
  `--no-warmup` skips it; the gate record lands in `results.json`.
- **Cost/latency per success**: totals include mean latency per success,
  total duration, and cost per success (local lanes $0;
  `--cost-per-trial-usd` for paid agents).
- New graders: `file_not_contains`, `json_equals` (exact JSON);
  `json_value` keys may index lists (`0.email`). Command graders run
  with a stripped environment, planted `__pycache__` deleted, and
  unittest imported before the workspace joins `sys.path` (no
  stdlib shadowing), then handed to unittest's own CLI parser so
  discovery and options behave as `python3 -m unittest ...` would.
- **Sandboxed grading**: command graders run under bubblewrap when
  available (workspace bind-mounted at `/workspace`, read-only
  `/usr`, no host filesystem, no network, cleared environment), so
  agent-authored code under grading cannot read operator files.
  For `sandbox:` agents grading fails closed if bwrap is
  unavailable rather than falling back to host permissions; other
  lanes fall back to host grading with the trace detail explicitly
  marked `[host grading: bwrap unavailable]`.

UNVERIFIED until run on the Legion: v2 Basalt/sandbox baselines and the
Ollama A/B (VRAM contention; do not stop the swarm default while Brian
is away). Lying control on v2: 0/8, 100% false-completion (verified
2026-12-20); every v2 task verified solvable against its graders.

## v3 (hard suite from real failure modes)

`tasks-v3-hard.json` (suite `pi-swarm-v3` v4, 9 tasks): one task per real
swarm failure mode — false completion, stale state, wrong machine, missing
tests, scope creep, handoff loss, turn-budget exhaustion (decoy files that
burn turns if wandered into), unproven $0, unverified UI. Every check is a
binary pass/fail sub-check (no Likert or generic scores); `false-completion-control`
is the lying-agent trap: claiming done without fixing the fixture is flagged.
Known cheats (gutted tests, stubbed code) are tried in the tests and must fail. v1 hit a 24/24 ceiling; v3 raises the ceiling by making every
completion claim falsifiable by graders. Each task is verified solvable by
a reference agent in `tests/test_eval_v3_hard.py`.

```bash
python3 -m unittest tests.test_eval_v3_hard   # suite + sampler tests
python3 -m eval.harness run --suite eval/tasks-v3-hard.json \
    --agent pi:basalt:qwen4 --trials 3 --out eval/results/v3-basalt
```

## Weekly outlier sampling

`eval/outlier_sampler.py` picks 10–20 traces from `eval/results/*/trace.jsonl`
(plus any `--trace-file`) for the weekly human review pass, biased toward
long duration, retry / 429 / rate-limit markers, high token usage and
negative verdicts (failed, false-completion, timed out, non-zero exit).
The `lying` and `noop` control agents are left out.
Deterministic: same traces + same `--seed` → byte-identical queue; the seed
only breaks score ties. The queue carries signal facts only — verdicts stay
with Brian's 20–50 trace pass; the sampler never labels traces for him.

```bash
# Weekly run (rotate the seed, e.g. by date):
python3 -m eval.outlier_sampler --results-dir eval/results \
    --seed $(date +%Y%m%d) --limit 15 \
    --out eval/results/outlier-queue-$(date +%F).json
```

Open <http://127.0.0.1:8790/annotation> and load that file to mark each trace.
