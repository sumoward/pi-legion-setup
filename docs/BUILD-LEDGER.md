# Build/model ledger

Brian, 20 Dec 2026: record ongoing what the swarm builds and with
which LLM/model/provider, paid vs free, so he can see how much was
built without spending money.

## What already existed (reused, not duplicated)

- `~/pi-logs/cost-ledger.jsonl` — turn-level provider/model/tokens/cost
  from the Pi extension and queue supervisor. Grouped by task + role +
  provider + model into build entries; supervisor completion rows set
  the outcome.
- `~/pi-queue/{done,failed,cancelled}/*.json` — dispatch outcomes.
  Every terminal receipt is aggregated (only recent/display lists are
  capped), timestamped by `result.completedAt` with `at`/`updatedAt`
  fallbacks. The supervisor persists the resolved provider/model as
  result evidence once execution starts (empty when it never started);
  older receipts fall back to the resolved `result.profile` mapped
  only where established (basalt → basalt/qwen4, ollama →
  ollama/qwen3.5:9b). The requested `localProfile` alone proves
  nothing. Cost is $0 only for an established local provider+model;
  anything else has unknown cost.
- `eval/results/*/results.json` — eval agent, pass counts, cost.
- Dashboard sessions already show models/tokens per session; the ledger
  adds the build/feature view across sources.

## What is new

- `swarm-history/build_ledger.py` — append-only explicit records in
  `~/pi-logs/build-ledger.jsonl` (features, PRs, commits, artifacts),
  importers for the sources above, summary, CLI report, and a visible
  in-app ledger page. Explicit records win over imports with the same
  id, so verified backfill can correct attribution.
- The T3 status payload (`/api/status`, PR #26) now carries a
  `buildLedger` summary; the ledger page serves at `/ledger` and JSON
  at `/api/ledger` on port 8792 beside the dashboard (8790) and status
  API (8791), same FT look, read-only, loopback/Tailscale only, with
  the same Host-header guard as the status API (DNS-rebinding
  defence; `--allow-remote` overrides bind and Host checks).

## Recording

Automatic: cost-ledger turns, queue outcomes, and eval results are
imported on every read — no new hook needed for those paths.

Factory completion reuses an unchanged duplicate. A changed record is
appended with a `:vN` ID and a `supersedes` link to the active record.
History is preserved in JSONL, but reports count only the latest record
in that chain, so a correction does not double-count builds or spend.

Explicit builds (a feature, PR, or artifact):

```bash
python3 swarm-history/build_ledger.py record \
  --title "T3 status API" --provider meta --model muse-spark \
  --classification subscription --outcome pr_open \
  --pr-url https://github.com/sumoward/pi-legion-setup/pull/26 \
  --tests "10/10"
python3 swarm-history/build_ledger.py report
python3 swarm-history/build_ledger.py import-file \
  docs/build-ledger-backfill-2026-12-20.jsonl
```

Classification: `free` / `local` / `subscription` / `paid` /
`unknown`. Local is also free but counted separately. Unknown cost
stays `null` (`costKnown: false`) and is never invented; a $0 build is
only a build whose recorded cost is explicitly 0 (including an
established local queue build). Supervisor completion markers with no
usage — held/retry dispatches in particular — are outcome evidence,
not build contributions. Failed/cancelled work is not counted as
builds, but its known charges are included in known spend
(`knownCostUsd`) with a visible `failedOrCancelledKnownCostUsd`
subtotal in the report, API and page. Summary shows total builds,
free/local, $0, paid, subscription, unknown, known spend and its
subtotals, cost by provider/model, and recent builds.

## Backfill

`docs/build-ledger-backfill-2026-12-20.jsonl` contains only verified
recent builds (PRs #23–#26, provenance `github-pr-verified`, cost
unknown). Import is idempotent by id. Older builds are not guessed;
they appear only where cost-ledger/queue/eval records prove them.
