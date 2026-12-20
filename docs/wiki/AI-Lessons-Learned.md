# AI Lessons Learned

Key engineering and multi-agent lessons learned while building and operating **Pi Legion** on a single Windows 11 + WSL2 gaming laptop (`RTX 5070 Ti 12 GB VRAM`). For the full write-up, see [`docs/AI-LESSONS-LEARNED.md`](https://github.com/sumoward/pi-legion-setup/blob/main/docs/AI-LESSONS-LEARNED.md).

## Top 10 Takeaways

1. **Prevent "Lead Solo" work hoarding** — Without an explicit `MUST-DELEGATE` contract (`job-init` / `delegate` / `job-done`) and a 5-second-glance `LEAD SOLO — NOT SPREAD` banner, the `lead` agent silently does everything while `worker1` and `worker2` sit at `0.0%` context.
2. **Pin immutable tmux pane roles (`@pi_role`)** — Never route prompts by mutable `pane_title` (Pi rewrites OSC titles) or pane index (indices can swap). Tag panes with `@pi_role` (`lead`, `worker1`, `worker2`, `shell`, `ops`) and set `allow-rename off` in `config/tmux.conf`.
3. **Never show `BUSY` on stale captures** — Track Snapshot Age and Last Output Change separately; flag captures older than `max(120s, 2 × refresh)` with a red `CAPTURE STALE` banner, pause polling during in-flight dispatches, and reap stuck dispatches (>5 min).
4. **Schedule VRAM before loading models** — Share one warm local engine across panes rather than loading one per worker. Basalt and Whisper were not co-resident on the Legion; use the scheduler's preflight and don't lower its floors to force a load.
5. **Give local-only work a real boundary** — `/free` selects models and the cost cap tracks spend; neither isolates the network. Use the [WSL Free Mode launcher](https://github.com/sumoward/pi-legion-setup/blob/main/docs/BACKEND-PROFILE-RUNBOOK.md) for fail-closed inference.
6. **Isolate workers with real git worktrees + human merge gates** — Enforce WSL ext4 (`~/code/`), create pre-dispatch `checkpoint/<task>-<ts>` tags, assign disjoint scopes on `pi/<task>-worker1` / `worker2`, and never auto-merge or push to `main`.
7. **Automate Windows/WSL2 encoding & syntax gates** — PowerShell 5.1 UTF-8 BOMs, CRLF endings, here-string `$` expansion, and quoting bugs silently break scripts. `Write-Utf8NoBom`, LF-only deploys (`bash -n`), and `tests/Verify-Repo.ps1` catch them before runtime.
8. **Stay audit-first on extensions and secrets** — Quarantine-scan third-party extensions (`scripts/audit-extension.ps1`), prefer self-authored zero-dependency safety templates, and forward `MOONSHOT_API_KEY` via `WSLENV` only (zero secrets on WSL disk).
9. **Design for idempotent, non-admin recovery** — Keep check scripts strictly read-only, verify logon autostart (`PiLegionAutostart`) back-to-back with zero duplicates, and maintain plain-text handover and reboot checklists.
10. **Plan OS-level voice fallbacks** — Sandboxed MCP iframes can block Web Speech API microphones; make Windows `Win+H` dictation a first-class input path.

## Lessons From the Legion Rollout

- **Separate test results, live observations and acceptance.** A real Basalt pane task and a passing earlier trial do not certify the formal benchmark, every scheduler mode, or rollback. Label fixture output and record the tested revision, especially when the operator's checkout differs from GitHub.
- **Rehearse the restore before migrating.** Save configuration and artifact versions, restore into a disposable profile, then change one component and repeat the same benchmark corpus. Keep a working rollback path independent of the new default.
- **Give trials and telemetry explicit boundaries.** Stage pinned trial artifacts, scope a trial to one pane, and mark missing throughput or tool metrics as unavailable rather than zero. Estimated API savings are not billing evidence.

## Lessons From the Efficiency Work

- **Measure what happened, not what a fixture predicts.** Keep queue wait and readiness separate from inference; unknown timing or cost is not zero. Synthetic replay checks repeatable behavior, not real throughput or cache savings.
- **Make a healthy system a no-op.** Confirm residency before starting or switching an engine, back up before mutation, and measure readiness milestones separately. Check cache reuse using actual slot metrics rather than elapsed time.
- **Skip redundant work without dropping evidence.** Deduplicate audio before upload and use metadata for routine refresh. Capture fresh output for a dispatch receipt; stale text is not confirmation.
- **Give operators ownership of recovery.** Count leases rather than idle panes, hold jobs when their local profile is unavailable, and retain worktrees and logs. Retry only known pre-delivery failures on idempotent jobs; investigate ambiguous outcomes before resubmitting.

## Lessons From Structured Handoffs and Launchers

- **Freeze the artifact before asking for approval.** Review and test the same committed SHA in separate snapshots. A build handoff is not a merge recommendation, and new candidate or base commits invalidate old receipts.
- **Bound the work, then hand it back.** Give each stage one owner and a budget for time, requests and tools. Preserve the handoff when a stage stops; inspect its logs before opening a fresh revision, rather than automatically replaying work.
- **Validate before launching.** Check that secrets are present without printing them and reject disallowed bind addresses before a service starts. Stubbed launcher tests prove rejection or argument forwarding, not live deployment.

## Related Pages

- [[Legion Runbooks & Verification|Legion-Runbooks-and-Verification]]
- [[Swarm Operations|Swarm-Operations]]
- [[Model Routing & Free Mode|Model-Routing-and-Free-Mode]]
- [[Safety & Testing|Safety-and-Testing]]
- [[Autostart & Rollback|Autostart-and-Rollback]]
