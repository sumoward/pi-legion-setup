# Release prep — draft, do not publish or tag without Brian's approval

Prepared 21 December 2026 against `main` at `1a619c5`.
This file prepares a first tagged release and community launch.
**No tag, GitHub Release, blog post, or community post is authorised
by this file.** Each needs Brian's separate explicit go-ahead.

## Proposed version

- Proposed first tag: **`v0.1.0`** — pre-1.0, honest about changing
  interfaces (status API is `schemaVersion: 1`, factory summary has
  its own schema version; both may evolve).
- Semantic Versioning after that: patch = fixes/docs, minor =
  backward-compatible features, major = breaking changes to the
  status/ledger/factory schemas or launcher contracts. Pre-1.0,
  breaking changes bump the minor version and are called out here
  and in `CHANGELOG.md`.
- Tag format: annotated tag `vX.Y.Z` on the exact release commit,
  matching a `CHANGELOG.md` heading `## [X.Y.Z] - YYYY-MM-DD`.
- Blocked check: confirm existing tags/releases on GitHub before
  tagging (not verified in this prep pass — the read tools used here
  do not list tags/releases). If a tag already exists, renumber.

## Draft release notes for v0.1.0 (edit before use)

> ## Pi Swarm v0.1.0 — free + local first
>
> Pi Swarm is a multi-agent coding swarm that runs on the machine
> you already have. A lead plans, workers build in isolated
> worktrees, tests and an eval gate check the result, a ledger
> records which model built what and what it cost, and a human
> decides what merges. Motto: **Pi Swarm enhancing Pi Swarm.**
>
> Highlights: factory mode (supervised, eval-gated, lead + 3 by
> default), build/model ledger ($0 claimed only when explicitly
> recorded), eval harness v2, T3 read-only status API, free-first
> provider registry, CLI proxy routing, Omarchy read-only surface,
> Herdr/Basalt defaults with tmux/Ollama rollback.
>
> Live supervised factory runs (21 Dec 2026): 8 features, $0 proven
> in the ledger, from the free local lane (`basalt/qwen4`) — 3 in
> this repo (PRs #34–#36) and 5 Spot Ghost Buses features
> (`sumoward/spot-ghost-buses` PRs #4–#7) — stopping at the human
> merge queue.
>
> Pre-1.0: expect interface changes. Supervised use; factory mode
> is opt-in and stops at a human merge queue by design.

Keep the 3 + 5 provenance split with the "8 features" number, and
attach a ledger export if the $0 claim is repeated in the notes.

## Pre-tag checklist (Brian gates marked)

1. [ ] Brian approves version number and release commit.
2. [ ] Confirm no existing tags/releases conflict (see blocked
       check above); check repo About text is current
       (Herdr/Basalt, free + local first — not tmux/Ollama/Kimi-first).
3. [ ] CI green on the exact release commit; full test suite run
       recorded with counts (fresh run, not a remembered number).
4. [ ] `CHANGELOG.md`: move Unreleased items under the version
       heading with the release date; keep an empty Unreleased.
5. [ ] README quickstart followed from a clean checkout on at
       least one non-Legion path (stock installer) or labelled
       UNVERIFIED for that path.
6. [ ] Screenshots/assets labelled live vs illustrative; no
       secrets, private paths, or personal data in any asset.
7. [ ] Licence, code of conduct, contributing, security policy,
       and accessibility files present and linked (community
       standards); wiki/Pages links checked.
8. [ ] Ledger export attached or linked if any $0/feature-count
       claim appears in the notes.
9. [ ] Brian approves the final release-notes text.
10. [ ] Only then: create annotated tag + GitHub Release, publish
        blog draft (`docs/BLOG-DRAFT-2026-12-21.md`), and post the
        community note (`docs/COMMUNITY-DRAFT.md`, updated with
        verified numbers) — each as its own approved step.

## Community prep

- Venue and timing: Brian's choice; nothing posted by this prep.
- Lead with the honest numbers and the supervision model; invite
  reproducible, redacted reports (commit, model digest, runtime
  versions, fixture vs real hardware) per `CONTRIBUTING.md`.
- Security reports stay private per `SECURITY.md`; do not invite
  public disclosure of vulnerabilities in launch posts.
- Prepare answers for: hardware minimums (see
  `docs/HARDWARE-MODEL-TIERS.md`), why local-first, what "free"
  does and does not mean, and how the ledger proves $0.

## Blocked / unverified in this prep pass

- Existing tags/releases: not verified (see above).
- "8 factory features $0 proven": 3 in this repo (PRs #34–#36) +
  5 Spot features (`spot-ghost-buses` PRs #4–#7); attach the
  ledger export at release time to back the $0 claim.
- Fresh full-suite test count on the release commit: to be recorded
  at tag time, not carried over from earlier runs.
- Blog/community publication and tagging: blocked on Brian.
