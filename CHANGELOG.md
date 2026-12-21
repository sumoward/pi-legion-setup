# Changelog

All notable changes to Pi Swarm (`sumoward/pi-legion-setup`) are
documented here. Format follows Keep a Changelog; versioning follows
Semantic Versioning once Brian approves the first tagged release
(see `docs/RELEASE-PREP.md`). No release has been tagged yet —
everything below is **Unreleased** until Brian approves a tag.

## [Unreleased]

### Added

- Factory mode: supervised multi-feature runs, worktree-per-feature,
  file-ownership hints, cost caps, kill switch, eval-gated merge
  queue; lead + 3 workers by default, configurable (PR #29).
- Build/model ledger with in-app page, JSON API, CLI report, and
  honest cost rules: unknown cost stays `null`, $0 only when
  explicitly recorded as 0 (PR #27).
- Free + local roadmap, hardware/model tiers, and offline/prepper
  track documentation (PR #28).
- Eval harness and eval v2: harder multi-file suite, warm-up/health
  gate, sandboxed dispatch, blocked runs unscored (PRs #24, #33;
  #25 superseded by #33).
- T3 read-only status API including build-ledger and factory
  summaries (PRs #26, #36).
- Free-first provider registry for all AI accounts (PR #22).
- CLI proxy routing: localhost policy layer, budgets, terms gate,
  direct fallback (PR #30).
- Omarchy surface: read-only bar widget, panel, and service
  (PR #31).
- Live supervised factory features from the free local lane
  (`basalt/qwen4`), $0 proven in the ledger: 8 features merged
  21 Dec 2026 — 3 in this repo (Ghost factory runbook checklist
  PR #34, ledger zero-cost proof test PR #35, status factory
  summary PR #36) and 5 Spot Ghost Buses features in
  `sumoward/spot-ghost-buses` (PRs #4–#7).
- Showcase, blog, and release-prep drafts (this change; drafts only,
  nothing published).

### Changed

- Herdr and Basalt documented as Legion defaults; tmux and Ollama
  retained as rollback (PR #21).

### Fixed

- CI secret-scan false positive from a literal CGNAT address in a
  comment (PR #32).

## Versioning note

Proposed first tag: `v0.1.0` (pre-1.0: interfaces may still change).
Brian to confirm the number, the release commit, and the notes in
`docs/RELEASE-PREP.md` before any tag or GitHub Release is created.
