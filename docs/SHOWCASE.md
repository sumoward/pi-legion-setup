# Pi Swarm showcase — draft, not published

> Status: draft prepared 21 December 2026 for Brian's review.
> Nothing in this file has been published as a blog post or release.
> Verified against `main` at `1a619c5` (merge of PR #36).

## The pitch in one line

Pi Swarm is a free + local first multi-agent coding swarm that runs on
the gaming laptop / machine I already have: a lead plans, workers build
in isolated worktrees, tests and an eval gate check the result, a
ledger records which model built what and what it cost, and I decide
what merges. Paid models are optional escalation, never the default.

**Motto: Pi Swarm enhancing Pi Swarm.**

## What is actually in the repo at `1a619c5`

- **Factory mode** (PR #29): supervised multi-feature runs,
  worktree-per-feature, file-ownership hints, cost caps, kill switch,
  and an eval-gated merge queue. Single-feature split mode stays the
  default; factory mode is opt-in.
- **Build/model ledger** (PR #27, `docs/BUILD-LEDGER.md`): every build
  records provider, exact model, free/local/subscription/paid
  classification, cost, tokens/duration when available, and outcome.
  Unknown cost stays unknown (`null`); **$0 is claimed only when the
  recorded cost is explicitly 0**, including an established local lane.
- **Free + local roadmap and hardware tiers** (PR #28,
  `docs/ROADMAP.md`, `docs/HARDWARE-MODEL-TIERS.md`): lighter models
  for lesser machines, graceful degradation, CPU-only/control-plane
  honesty for small laptops.
- **Eval harness + eval v2** (PRs #24, #33): harder multi-file tasks,
  warm-up/health gate, sandboxed dispatch, blocked runs unscored
  rather than counted as passes or failures.
- **T3 status API** (PR #26, `docs/T3-STATUS-API.md`): read-only
  queue/task/handoff/blocked/PR-ready status, plus the factory summary
  (`docs/STATUS-FACTORY.md`, PR #36) and ledger summary.
- **Free-first provider registry** (PR #22), **CLI proxy routing**
  (PR #30, localhost policy layer, budgets, terms gate, direct
  fallback), and **Omarchy surface** (PR #31, read-only widget/panel).
- **Herdr + Basalt defaults** (PR #21), with tmux/Ollama kept as
  rollback. Default worker shape is lead + 3 workers, configurable.

## Ledger numbers I can stand over today

- Live supervised factory runs on the Legion, 21 December 2026:
  **8 factory features, $0 proven** in the ledger (free local lane,
  `basalt/qwen4`, lead + 3, no paid lane touched), all merged after
  stopping at the merge queue for a human merge decision:
  3 in this repo (PRs #34, #35, #36) and 5 Spot Ghost Buses
  features in `sumoward/spot-ghost-buses` (merged via PRs #4–#7;
  the dashboard + reports API PR carries two of the five features,
  so feature count and PR count differ).
- PRs #21–#36 (except #25, superseded by #33) merged 20–21 December
  2026. That is a merge count, not a cost claim: several of those PRs
  were built with subscription/paid assistance and are **not** claimed
  as $0.

### Verification note before any wider claim

The 3 + 5 split above is the provenance for "8": keep it in any
published version so readers do not expect eight PRs in this repo.
Attach a ledger export (`build_ledger.py report`) to the release
notes if the $0 claim is repeated there.

## What I am not claiming

- Not unattended trust: factory mode is supervised, eval-gated, and
  stops at a human merge queue.
- Not "free" in the sense of no hardware or electricity: free means
  no per-token bill for the local lane, on hardware I already own.
- Not a replacement for a general orchestrator, T3, or a hosted
  review service: Pi Swarm is a thin policy/routing/eval/ledger layer
  over existing components.
- Screenshots/animations in the README are illustrative unless a
  caption says they are live evidence.

## Suggested showcase order (when Brian approves publishing)

1. Blog draft: `docs/BLOG-DRAFT-2026-12-21.md` (first person, draft).
2. README hero + this showcase linked from the repo front page.
3. Community note: existing `docs/COMMUNITY-DRAFT.md`, updated with
   the verified numbers above.
4. Tagged release: only after the checklist in
   `docs/RELEASE-PREP.md` is signed off by Brian.
