# Changelog

All notable changes to Pi Swarm (`sumoward/pi-legion-setup`) are
documented here. Format follows Keep a Changelog; versioning follows
Semantic Versioning (see `docs/RELEASE-PREP.md`).

## [Unreleased]

Work merged after the v0.1.0 cut belongs here.

### Added

- `cli_proxy.py failover` shows the failover settings and each role's order of AIs. A
  mistyped setting is refused.
- A failed queue job records which AI would be next, and why. Nothing is sent there.
- `cli_proxy.py choose`, `choices` and `unchoose`: pick which AI the plan tries first for a role.
- `scripts/check_excepts.py`: the tests fail if a file gains a catch-all or silent error handler.
- `pi-supervisor.sh guards --run` runs the checks listed in `supervisor/guards.json`. Recording
  a `test` or `check` correction now needs `--guard-id`.
- The queue's lead restates the goal before planning. Testers and judges must show proof of a failure.
- The History, Build Ledger and local Voice pages use the Tokenator colours.
- Tokenator theme on the Switchboard and Live Terminal pages. It is the default; a new Theme
  menu also offers Automatic, Light and Dark.
- Queue jobs can list `files` and `dependsOn`. The supervisor commits a passed
  job to its own branch, and runs dependent jobs in order on top of that work.
- `~/pi-swarm.sh watch` and `scripts/Pi-Swarm-Watch.cmd`: the live view in a plain terminal.
- The live page shows the model, dictation, queue, wall and code version, when each job started
  or finished, and which role is working.
- `docs/wiki/Using-Pi-Swarm.md`, a guide with pictures, and `docs/AGENT-FAILOVER-PLAN.md`, a
  proposal for moving between accounts automatically.
- `wsl/update-legion.sh`: updates the Legion checkout and job scripts, runs one
  disposable job to prove the role verdicts count, then restarts the queue.

### Changed

- The queue waits until a role has been quiet for 5 seconds
  (`PI_HERDR_SETTLE_SEC`) before it starts the next one. Herdr could report a
  builder as done while it was still working.
- Queue jobs are told that Git is read-only for them. Testers and judges were
  failing work for being uncommitted, which no job could avoid.
- Queue jobs that ran without a tester and judge (the headless fallback) end in
  `needs_review`, not `done`. Breaking for scripts that read `~/pi-queue/done`.
- The queue runs from `~/code/pi-legion-setup`, one job at a time, and follows
  the backend in `autostart.env`. `pi-supervisor.sh status` shows the commit.
- Autostart brings up WSL, the dashboards and the queue timer even when the
  model fails to start. Use `pi-supervisor.sh pause` to hold the queue across
  a reboot; stopping the timer lasts only until the next one.
- The Dell route wakes an idle Basalt and answers `[not handled: ...]` rather
  than loading Ollama beside a running Basalt.

### Fixed

- A queue job whose name contains a word like "failure" no longer has its pass thrown out.
- `scripts/uninstall-autostart.ps1` runs in Windows PowerShell 5.1 again. It failed to parse.
- The voice page no longer hangs for minutes when GPU Whisper is off.
- Switching a Basalt that the boot task started now says it needs an administrator PowerShell.
- Autostart and profile switches start Basalt from `basalt_config.json`. Started
  from the model file, it reported the file name instead of `qwen4`, so autostart
  and the agent wall refused it, and it ran one request at a time.
- `wsl/update-legion.sh` installs the Basalt model config and role limits that the
  wall's agents need. Without the config every agent quit at once.
- The agent wall waits until Basalt has loaded its model. Started while it was
  still loading, every agent quit and the wall stayed empty.
- Whisper runs beside Basalt: profile switches leave the CPU copy on port 8766
  alone, and the meeting recorder and voice plugin use it when the GPU copy is
  off. `backend_profile.py` now passes `gpu` to `LegionWhisperService.cmd`, which
  must exit without it so that GPU Whisper no longer starts at sign-in.
- Autostart and profile switches accept the Python child of `basalt.exe` that
  holds port 8080, and stop Basalt as one process tree.
- `wsl/update-legion.sh` exits 1 and says so when the start-up rehearsal fails,
  instead of ending with `FINISHED`.
- A dead job no longer blocks the queue for ever when Herdr does not answer.
- The dashboards share one redaction list and cover more key formats.

### Added

- `scripts/install-wsl-keepalive.ps1` keeps the WSL distro running.
- Correction-to-guard loop: `pi-supervisor.sh correct` records a failed job's
  root cause, fix and a permanent guard (test, check, prompt or routing)
  in `~/pi-logs/corrections.jsonl`; `pi-supervisor.sh guards` lists guards
  and fails while any `failed/` entry has no guard. Exposed as
  `swarm job correct` / `swarm job guards`.
- Plan gate: queue jobs, `job-init` and `dispatch` need a plan (why, how,
  successCriteria, nonGoals, inputs, stopConditions, assumptions) and the
  plan is put in the model prompt. Breaking: planless jobs are refused, and `swarm job master` now needs `--plan`.
- A queue job shown in Herdr now runs as four roles in one tab: lead,
  builder, tester and judge take turns, each in its own sandboxed pane
  (lead and judge read-only). `timeoutSec` covers all four turns; the
  headless fallback stays single-agent.
- Work trail: every claimed queue attempt appends its inputs, decisions and
  rejected alternatives, commands, test result, evidence, cost and open
  questions to `~/pi-logs/work-trail.jsonl`; `pi-supervisor.sh morning [N]`
  prints the decision log for the latest tasks.
- Domain model (`docs/DOMAIN-MODEL.md`) and a per-PR ripple checklist
  in the pull request template.
- Types that make illegal states fail: `TaskState` (unknown job status
  is refused), `CheckedMerge` (required by `publish_merge`) and
  `PaidCall` (Pi Eval paid requests need a budget check and a
  `paid-calls.jsonl` entry).

- Default interactive wall: lead, three workers, and a plain shell;
  tmux keeps an opt-in legacy two-worker layout (PRs #55, #56).
- Standalone loopback voice page with Herdr-first dispatch, GPU/CPU
  Whisper, `worker3`, persistent send confirmation, and an activity
  log (PRs #54, #56, #58).
- Opt-in pi-vctx evaluation harness and an Agents Panel that reads
  local collector and snapshot files (PR #60).

### Security

- A sandboxed job can no longer replace its worktree's `.git`, and host git
  refuses a worktree whose metadata changed. Secrets in subfolders are masked.
- GitHub dispatch no longer copies model output to public logs or issues.
- Dashboard and voice server (`swarm-history/server.py`) checks `Host`
  on every request (except on a wildcard bind), and `Origin` and
  `Content-Type` on voice POSTs, blocking DNS rebinding and cross-site
  dispatch into swarm panes (PR #68).

### Fixed

- Dashboard/voice server (`swarm-history/server.py`) and status API
  (`swarm-history/status.py`) accept Tailscale Serve MagicDNS
  (`<node>.<tailnet>.ts.net`, HTTPS `Origin` matching `Host` on voice
  POSTs) and explicit `--allow-host` / `SWARM_ALLOWED_HOSTS` entries when
  bound on loopback, resolving 403 errors when proxied over Tailscale
  Serve while keeping DNS-rebinding and cross-origin protections intact.
- Factory ledger reuses unchanged duplicate records and appends a
  superseding revision for changed records without double-counting
  builds or spend (PR #53).

## [0.1.0] - 2026-12-22

First tagged release (pre-1.0: interfaces may still change).
Free + local first: the default lane is the free local Basalt Qwen
model, paid lanes are optional escalation, and $0 is claimed only
where the ledger proves it.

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
- Showcase, blog draft, and release-prep documentation (PR #43).
- T3 lanes, approvals, and worktree-per-thread support (PR #38),
  plus T3 scale-up and Dell-proof live-state documentation with
  exact Brian-present pairing/default steps (PR #46; Legion T3
  verified live, phone pairing and UI defaults still outstanding).
- Hardware install/benchmark flow and onboarding/doctor checks,
  dry-run by default (PR #40).
- Sandbox hardening for worker dispatch (PR #41; runner wiring
  hooks and hard network-namespace enforcement documented, not yet
  wired).
- Legion live deployment: status API on loopback port 8791 under
  systemd, Basalt-only CLI proxy on loopback port 8317, and eval
  v2 results (Basalt 24/24, pass^k 8/8, $0) (PR #42).
- Dell-to-Legion Basalt access design, code, and tunnel proof,
  with Omarchy-on-Dell verification checklist (PR #39; Dell-side
  proof still unverified — the Dell was offline).
- Offline/prepper pack manifest, validator, tier planner, and
  citation gate (PR #44), plus the real-checksum Essentials slice
  with packaging dry-run/build (PR #47).
- Voice save feedback visible beside the Save button and Win+H
  labelled as the reliable fallback; mic blockers classified so
  permission recovery restores Push to Talk (PR #45; native mic
  remains host-frame-blocked, not claimed working).
- Unattended-trust factory features, $0 proven, eval gate 16/16
  with 0% false completion: sandbox dispatch secret-mask wiring
  (PR #48), eval sandbox-policy record (PR #49), and doctor
  eval-gate wiring with tier-model registration/commands (PR #50).
- IteraCoder-9B-v2 vs Basalt benchmark report: slower, 7/8 eval,
  no default switch (PR #51).

### Changed

- Herdr and Basalt documented as Legion defaults; tmux and Ollama
  retained as rollback (PR #21).

### Fixed

- CI secret-scan false positive from a literal CGNAT address in a
  comment (PR #32).
- Housekeeping: `socat` dependency and `.worktrees` handling
  (PR #37).
- Real tailnet addresses removed from docs and code after the CI
  leak scan caught them; placeholders in docs, numeric CGNAT range
  check, tests derive the tailnet host at runtime (PR #39).

## Versioning note

`v0.1.0` is the first tag (pre-1.0: interfaces may still change).
The tag should point at the merge commit of the changelog PR that
introduces this section, once Brian approves tagging; anything
merged after that commit belongs under Unreleased above.
