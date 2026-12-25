# Factory mode (supervised, free first)

Queue item 5. Single-feature free mode — one request split across
workers — stays the default forever. Factory mode is opt-in for
several independent features at once, and it never merges anything
itself.

## Shape

- **Workers are free local by default** (Basalt/Qwen4 on the Legion,
  or the best free tier the hardware supports).
- **Lead is optional.** A paid or subscription lead
  (architect/reviewer) is allowed, but a paid lane requires explicit
  run + daily cost caps and a per-feature cost estimate before
  planning. Unknown spend is not planned.
- **Supervised first, lead + 3 workers by default** on the current
  Legion (Basalt serves 4 slots): the queue can hold many features,
  but active model calls are capped at 4 (lead + 3 workers).
  `--worker-count` configures it per run. Unattended factory waits
  for eval v2 pass^k + false-completion evidence.

## Worker-count benchmark (Legion, 2026-12-20)

`swarm-history/worker_benchmark.py` against Basalt `qwen4`
(4 slots, 128K), coding-generation prompt, concurrency 2/3/4:

| Active calls | Calls/min | Tokens/s | Median latency | Passed | Failures |
|--------------|-----------|----------|----------------|--------|----------|
| 2 | 10.8 | 242 | 10.8s | 2/2 | 0 |
| 3 | 16.2 | 376 | 9.0s | 2/3 | 0 |
| 4 | 18.1 | 407 | 11.3s | 3/4 | 0 |

Small sample, one round; exact-marker pass was imperfect at every
concurrency (a model/prompt effect, not a concurrency failure — no
call failed or timed out). Throughput rose monotonically to 4
active calls with latency roughly flat, so the evidence supports
using all 4 Basalt slots: **lead + 3 workers** as the Legion
default, configurable, re-benchmarked per machine
(`worker_benchmark.py --concurrency 2,3,4 --rounds 2`). The default
interactive Herdr and tmux layouts now have a lead, three workers,
and a plain shell; the shell consumes no model slot. The structured
job path still uses worker1 for the candidate and worker2 for review.
Context-length failure modes at 4×128K are
UNVERIFIED — benchmark prompts were short; watch KV pressure in the
first live supervised run.
- **One worktree + branch per feature** (`factory/<id>`,
  `.worktrees/<id>`), with declared file-ownership hints; overlapping
  ownership refuses the plan instead of colliding mid-run.
- **Merge queue with eval gate:** a feature reaches the queue only
  with recorded eval evidence — suite fully passing, zero critical
  failures, false-completion rate at/under threshold (default 0).
  A named human approves; merging stays a human action.
- **Cost caps + kill switch:** recorded actual cost breaching the
  run or daily cap trips the kill switch and blocks running
  features. `kill`/`resume` are explicit operator actions.
- **Ledger:** feature completion/merge appends a build-ledger record
  with provider/model/classification and known-or-unknown cost
  (unknown stays `null`, never invented).
- **Visibility:** the T3 status payload (`/api/status`) carries a
  `factory` summary — counts, merge queue, daily spend, per-feature
  lane/model/cost/eval — allowlisted like the rest of the payload.
- **Grouped threads stay put (Brian UX note, T3 video 2026-12-20):**
  once a thread/feature is in a group, it stays in that group and
  shows its working status in place. It must not be moved into a
  separate "Working" section — grouped threads disappearing and
  reappearing as they start/stop working is annoying. Factory state
  carries a stable `group` per feature and the status summary emits
  it unchanged across state transitions; any T3/dashboard grouping
  UI must render status in place, never relocate the row.

## Use

```bash
cat > features.json <<'JSON'
[{"title": "Alpha widget", "ownership": ["src/alpha"]},
 {"title": "Beta widget", "ownership": ["src/beta"]}]
JSON
python3 swarm-history/factory.py plan --features features.json
python3 swarm-history/factory.py start alpha-widget
# ... dispatch the feature through the existing queue/Herdr/T3 lane,
# in its worktree, on the free local worker ...
python3 swarm-history/factory.py complete alpha-widget --cost-usd 0 \
  --pr-url https://github.com/sumoward/pi-legion-setup/pull/NN
python3 swarm-history/factory.py eval alpha-widget --passed 8 --total 8
python3 swarm-history/factory.py merge-next
python3 swarm-history/factory.py approve-merge alpha-widget \
  --approved-by Brian
# Brian merges the PR; then:
python3 swarm-history/factory.py mark-merged alpha-widget --commit <sha>
python3 swarm-history/factory.py status
python3 swarm-history/factory.py kill --reason "stop the line"
python3 swarm-history/factory.py resume
```

Paid lead example (caps are mandatory):

```bash
python3 swarm-history/factory.py plan --features features.json \
  --lead-json '{"provider":"moonshot","model":"kimi",
                "classification":"paid","estimatedCostUsd":1.50}' \
  --run-cost-cap-usd 10 --daily-cost-cap-usd 20
```

State: `~/pi-factory/state.json` (atomic writes, symlinks refused).
Dispatch/execution stays with the existing queue, Herdr panes, and
T3 threads; factory mode is the policy layer — planning, caps, gate,
queue, ledger — not another orchestrator.

## Not yet

- Live supervised 2–3 feature run on the Legion (needs the merged
  stack on the Legion checkout; Legion main checkout's uncommitted
  socat fixes are untouched by this work).
- Automatic dispatch from factory state into queue/Herdr/T3.
- Unattended mode (gated on eval evidence, above).
