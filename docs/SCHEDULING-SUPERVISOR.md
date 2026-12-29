# Scheduling, Supervisor & Multi-AI Dispatch Design

## 1. Architecture: Chat Layer -> Execution Layer
- **Chat Layer**: Muse, Antigravity, Gemini — Brian talks naturally here. The chat layer writes well-scoped task specs, monitors progress, reviews PRs, and reports back in plain language.
- **Execution Layer**: Pi running in **WSL2 Ubuntu + tmux** on Brian's Legion, one git worktree/branch (`pi/<task-id>`) per agent, backed by the single Windows Ollama instance (`qwen3.5:9b` daily / `qwen3.8:27b` heavy).

## 2. Five Dispatch Routes (In Order of Preference)
1. **Google Drive Task Queue (`AI / 01 - Handoffs`)**
   - Works for every AI (including ones without shell access), async, auditable, survives restarts.
   - Naming: `TASK-YYYYMMDD-NNN-short-slug`.
   - Claim protocol: set `owner` + `status=claimed` + timestamp, re-read to verify lock; claims expire after 24h without a log entry.
2. **GitHub Issues / PRs**
   - Task = Issue with acceptance criteria. Pi works in a worktree branch `pi/<task-id>`, runs tests locally, and opens a **draft PR** via `gh pr create --draft`. Chat layer or Brian reviews before merge.
3. **SSH over Tailscale into WSL2**
   - Tailnet verified: `gaming` (`<tailscale-ip>`) and `muse` (`<tailscale-ip>`).
   - Key-only auth (Muse public key deployed by `03-wsl-pi-tmux-ssh.ps1`; never store private keys or passwords).
   - Muse or Antigravity can drop a JSON file into `~/pi-queue/queued/` or run `~/pi-swarm.sh status`.
4. **Pi RPC / SDK Mode (Phase 2)**
   - Programmatic headless execution returning structured JSON status, token counts, and cost ledger entries.
5. **PyCharm ACP (Interactive)**
   - Use Pi alongside Muse / Antigravity inside PyCharm for interactive pair-coding.

## 3. WSL2 Scheduling Options

### Option A: WSL2 User `systemd` Timer (Recommended)
1. Ensure `/etc/wsl.conf` in Ubuntu has:
   ```ini
   [boot]
   systemd=true
   ```
2. Copy units and enable timer:
   ```bash
   mkdir -p ~/.config/systemd/user ~/pi-logs
   cp /mnt/c/Users/sumow/PycharmProjects/pi-legion-setup/supervisor/systemd/pi-supervisor.* ~/.config/systemd/user/
   systemctl --user daemon-reload
   systemctl --user enable --now pi-supervisor.timer
   systemctl --user list-timers
   ```

### Option B: `cron` Fallback (If systemd is disabled)
```bash
(crontab -l 2>/dev/null; echo "*/10 * * * * $HOME/pi-supervisor.sh once >> $HOME/pi-logs/supervisor.log 2>&1") | crontab -
```

## 4. Queue Lifecycle & Morning Report
- `~/pi-queue/queued/` — Incoming task JSONs (see `supervisor/task-example.json`).
- `~/pi-queue/claimed/` — A slot is reserved under the queue lock before the worker starts. A missing lease file does not release the slot while the worker or runner is alive. A genuinely stale attempt is recorded as ambiguous, not replayed; every recorded Herdr pane must be closed or confirmed absent before refill.
- `~/pi-queue/done/`, `failed/`, `cancelled/` — Receipts retain the reason, attempts, worktree and logs. Duplicate task IDs do not dispatch again; duplicate drop files are retained in `duplicates/`.
- Each claimed attempt records one acknowledged build handoff in `attempts[].handoff`, keyed by task, stage and lease revision. Role stops are not retried; queue `done` does not request approval. See [structured candidate gates](QUEUE-GATES.md#7-muse-verify-structured-handoffs-on-the-legion) for review, tests and the human gate.
- `~/pi-queue/rejected/` — Malformed drops are retained unchanged and linked from the daily report; they do not block a valid submission with the same ID.
- `~/pi-reports/YYYY-MM-DD.md` — Morning summary table viewable with `~/pi-supervisor.sh report`.
- `~/pi-logs/work-trail.jsonl` (`PI_WORK_TRAIL_PATH` overrides) — one record per claimed attempt: inputs, decisions and rejected alternatives, commands with exit codes, test result, evidence, cost and open questions. `~/pi-supervisor.sh morning [N]` (or `swarm job queue morning [N]`) prints the decision log for the N most recently run tasks (default 5). It covers the supervisor's own decisions; the agent's reasoning stays in the job log.

Submit from WSL with `~/pi-supervisor.sh submit < task.json` (see `supervisor/task-example.json`) or from Windows with `scripts/swarm.ps1 queue -LocalProfile basalt -Plan plan.json ...`. A job without a complete `plan` is refused, and a planless dropped file moves to `rejected/` ([plan gate](QUEUE-GATES.md#plan-gate)). `once` refills on each worker completion. A missing profile stays queued with `profile_unavailable`, without switching backends. Headless pre-delivery transport failures and Basalt HTTP 429 overload share two retries (2s, then 4s), only with `"idempotent": true`. An optional `verifyArgv` array, e.g. `["python3", "-m", "unittest"]`, runs inside the sandbox after Pi; a failing verification never retries. Timeouts and uncertain failures go to the lead with evidence.

Two optional fields let jobs build on each other:

- `files`: the exact files the job may change. When `verifyArgv`, the tester and the judge all pass, the supervisor commits those files to the job's own branch (`pi/<id>`) and records the commit in the receipt. If another file changed (ignored files count, tool caches do not), the check itself changed a file, nothing changed, no check ran or the commit failed, the job goes to `needs_review` uncommitted. Agents never commit: Git is read-only in the sandbox.
- `dependsOn`: job IDs that must be `done` with a commit first. The job waits, other ready jobs go ahead, and the finished commits are merged into its own branch before it starts. If a dependency is missing, failed, cancelled, held or uncommitted, or jobs wait on each other in a loop, the job is held with the reason. If a merge conflicts, it is held until someone resolves it on the job's branch or cancels it.

The base branch is never written. Repositories with submodules are refused. Jobs without these fields behave as before.

The WSL queue owner runs `~/pi-supervisor.sh pause "reason"`, `drain "reason"` (waits for active jobs, stays paused), `cancel TASK_ID "reason"`, or `resume "reason"`. Pause and drain stop claims, not submissions. Cancel stops only the supervisor-owned attempt or prevents a queued attempt from starting. For a visible job it closes only that job's Herdr panes, never unrelated panes, worktrees or logs. Use `status` to see the admission mode and `report` for reasons.

### Follow a queue job in Herdr

While a job runs, open the `pi-swarm` workspace and select the tab named after
its queue ID. The tab holds four panes, `job-lead`, `job-builder`,
`job-tester` and `job-judge`, each running its own interactive Pi in the
existing local sandbox on the same worktree and selected Basalt or Ollama
profile. They take turns in that order, so only one asks the model at a time.
The lead and judge see the worktree read-only; the builder and tester can
write it (the tester is only told not to edit source). Each role gets up to
the last 4000 characters of each earlier role's pane output.

`timeoutSec` covers the whole job, including all four turns. The first role
that fails or times out stops the job. The judge's verdict is in the log and
does not change the queue result: `done` is still only a build handoff, and
`verifyArgv` still runs after the judge.

The supervisor snapshots each role's recent pane output into the job log and
closes all four panes at the end, including on timeout or cancellation. The
receipt records `executionMode` and, for Herdr, the workspace, tab, all pane
IDs and the last active role's pane and agent. If Herdr cannot prepare all
four panes before sending the first prompt, the supervisor logs the reason
and uses the existing single-agent headless runner, without roles. It never
sends a headless prompt after attempting Herdr prompt delivery.

`PI_HERDR_ENABLED=0` opts out. `PI_HERDR_WORKSPACE` selects a different
workspace label; `HERDR_BIN` overrides the CLI path (default
`~/.local/bin/herdr`, then `PATH`). The user service must be able to reach
the same Herdr socket as the interactive CLI. See
[Legion install and live verification](HERDR-QUEUE-JOBS.md).

## 5. Non-Negotiable Guardrails
- Use `PI_MAX_PARALLEL=1` on the Legion for the combined queue repair. Supervisor jobs are counted by reserved claims, not by idle tmux or Herdr windows; this setting is not a GPU slot count.
- All repos in WSL ext4 (`~/code/`, backward-compatible with existing `~/repos/`), never `/mnt/c`.
- Tests must run before opening any PR.
- **Human approval required** before merge, publish, send, spend, or delete.

## 6. Muse: verify on the Legion (not covered by mocks)

1. In Windows PowerShell, record the source SHA (`git rev-parse HEAD`) and WSL distro (`wsl -l -v`). Before running `.\scripts\04-tmux-launcher.ps1`, stop the old supervisor timer and let any old jobs finish; legacy PID files cannot prove ownership. Verify the deployed scripts and runner match the approved SHA and do not change the backend selection or any admission values.
2. In WSL, check `export PATH="$PATH:/usr/lib/wsl/lib"; command -v nvidia-smi`. Verify the Windows listener bind addresses for Basalt, Ollama and Whisper with `Get-NetTCPConnection -State Listen -LocalPort 8080,11434,8765`. Run `python3 ~/.local/share/pi-swarm/wsl/pi_local.py basalt --check` for the documented resident Basalt default (or explicitly check `ollama` if that is the approved resident profile). Confirm the other profile holds and never starts an engine. Check the selected profile's `--smoke` from a disposable native WSL worktree; confirm the loopback-only diagnostic and successful tool receipt.
3. On disposable work, validate Herdr's existing Basalt setup and operator-mediated role handoffs, then independently test the tmux launcher, Windows queue wrapper, and owner-gated GitHub dispatch with draft publication disabled. Verify the active pane and runner, held reason, no external route or credentials in the sandbox, slot/refill behavior, and pause/drain/cancel while a job runs. Confirm unrelated Herdr/tmux panes and worktrees are untouched. Use `~/pi-supervisor.sh status` and `report` for queue receipts.
4. Put redacted Windows listener output, deployed SHA, launch route/profile, queue task IDs and exact commands/outcomes in the Muse handoff. Reference the original local evidence in `~/pi-queue/`, `~/pi-logs/`, and `~/pi-reports/`; do not post raw prompts, pane histories or credentials. Label each Legion-only check pass/fail/unverified.
