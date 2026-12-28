# Visible queue jobs and lease repair: combined Legion runbook

Run from Legion Ubuntu WSL as the queue owner. Use the reviewed combined
head of [#76](https://github.com/sumoward/pi-legion-setup/pull/76), which
includes [#75](https://github.com/sumoward/pi-legion-setup/pull/75). Do not
install either PR separately over the other. Keep the original Herdr server
and its `pi-swarm` workspace available for reconciliation.

## 1. Pause, quiesce, and back up

Confirm that the service uses `~/pi-supervisor.sh once` and that the resolved
wrapper uses the default installed supervisor below. Check whether
`PI_LOCAL_RUNNER`, the wrapper, or a service override points elsewhere. If
so, identify the effective files and use those destinations instead; compare
the staged versions before overwriting any Legion-specific edits.

```bash
systemctl --user cat pi-supervisor.service
realpath ~/pi-supervisor.sh
~/pi-supervisor.sh pause "installing combined Herdr and lease repair"
systemctl --user stop pi-supervisor.timer
systemctl --user is-active pi-supervisor.service
ps -u "$(id -u)" -o pid,ppid,pgid,comm
~/.local/bin/herdr pane list
```

Disable any queue cron entry or manual refill as well. Let in-flight work
finish, or have the operator stop only the identified supervisor-owned
processes and panes after inspecting their receipts, worktrees and logs.
Proceed only when the service is inactive and no old queue poller, worker,
runner or Pi process is still running, including orphaned Pi for pstack-04/05.
Do not kill unrelated Herdr panes. The old `status` can mutate claims, so
do not use it to establish quiescence.

## 2. Stage and install the three runtime files together

Compare the printed source SHA with the reviewed combined PR head. Stop if
any command fails or an installed file has local changes that need preserving.

```bash
cd ~/code/pi-legion-setup
git fetch https://github.com/sumoward/pi-legion-setup.git refs/pull/76/head
source_sha=$(git rev-parse FETCH_HEAD)
git merge-base --is-ancestor cec64ff902de646fe54389c96b76a56164e64116 "$source_sha"
printf 'Queue source: %s\n' "$source_sha"
stage=$(mktemp -d "$HOME/pi-queue-combined.XXXXXX")
printf 'Keep rollback directory: %s\n' "$stage"
runtime="$HOME/.local/share/pi-swarm"
dropin="$HOME/.config/systemd/user/pi-supervisor.service.d/90-combined-queue.conf"
cp -a ~/pi-queue "$stage/queue-before"
cp -a ~/pi-logs "$stage/logs-before"
files=(supervisor/herdr_runner.py wsl/pi_local.py supervisor/pi_supervisor.py)
(
  set -eu
  mkdir -p "$stage"/{new,previous}/{supervisor,wsl}
  for file in "${files[@]}"; do
    git show "$source_sha:$file" > "$stage/new/$file"
    test -s "$stage/new/$file"
    if [[ -e "$runtime/$file" ]]; then
      cp -p "$runtime/$file" "$stage/previous/$file"
      diff -u "$runtime/$file" "$stage/new/$file" || test "$?" -eq 1
    fi
  done
  if [[ -e "$dropin" ]]; then cp -p "$dropin" "$stage/previous/90-combined-queue.conf"; fi
)
```

After reviewing each diff:

```bash
(
  set -eu
  for file in "${files[@]}"; do
    install -m 0644 "$stage/new/$file" "$runtime/$file"
    cmp "$stage/new/$file" "$runtime/$file"
  done
  mkdir -p "$(dirname "$dropin")"
  printf '[Service]\nEnvironment=PI_MAX_PARALLEL=1\n' > "$dropin"
  systemctl --user daemon-reload
  systemctl --user show pi-supervisor.service -p Environment --value |
    tr ' ' '\n' | grep -x 'PI_MAX_PARALLEL=1'
  PI_MAX_PARALLEL=1 ~/pi-supervisor.sh status
)
```

This does not switch branches or overwrite the diverged checkout. Do not run
the Windows installer for this repair; its only relevant change is deploying
`supervisor/herdr_runner.py`, already included above. No wrapper or base unit
replacement is needed.

## 3. Reconcile while admission is paused

- Preserve failed receipts and log/worktree evidence for pstack-04/05 (old
  stale-lease receipts), pstack-01/06 (old HTTP 429 receipts), and pstack-07 if
  still claimed. Check `~/pi-queue/{claimed,failed}`, `~/pi-logs/sup-*.log`,
  and `git -C ~/code/.worktrees/pi-legion-setup/<id> status --short` and
  `diff` for each worktree. Do not move failed JSON back to `queued/` or delete
  a lease as a way to release capacity.
- After verifying no old Pi remains, run
  `PI_MAX_PARALLEL=1 ~/pi-supervisor.sh once --sync` while still paused to
  reconcile truly stale claims without starting queued work. If Herdr cannot
  confirm a recorded pane is closed, the claim stays reserved; restore access
  to the original Herdr server and check that pane before retrying recovery.
- Resubmit only operator-approved work under a new ID after checking side
  effects. The headless Basalt path uses `backend_overloaded` for an upstream
  HTTP 429; idempotent jobs share a three-attempt cap with transport failures.
  Visible interactive Herdr jobs do not expose the headless runner's structured
  exit code; inspect the captured pane transcript if a visible job stalls.

## 4. Verify and resume

1. Run `~/.local/bin/herdr --version` and `~/.local/bin/herdr workspace list`.
   Confirm the `pi-swarm` label is present (normally `w3`). Check the
   selected backend with
   `python3 ~/.local/share/pi-swarm/wsl/pi_local.py basalt --check`.
   Use `ollama` instead throughout this procedure only if it is the
   approved resident backend. For a non-default socket, verify that
   `HERDR_SOCKET_PATH` also reaches the correct server from the user service.
2. Submit a disposable worktree job to an isolated queue, with the timer
   still stopped and the production queue paused:

   ```bash
   key="herdr-live-$(date +%s)"
   profile=basalt
   smoke_queue="$stage/herdr-queue"
   python3 - "$key" "$PWD" "$profile" <<'PY' | PI_QUEUE_DIR="$smoke_queue" ~/pi-supervisor.sh submit
   import json, sys
   key, repo, profile = sys.argv[1:]
   plan = dict(why="smoke test", how="one turn per role", **{k: ["none"] for k in ("successCriteria", "nonGoals", "inputs", "stopConditions", "assumptions")})
   json.dump(dict(id=key, repo=repo, localProfile=profile, timeoutSec=900, plan=plan,
                  prompt="Run sleep 20 with the bash tool, then report HERDR_QUEUE_OK. Do not edit files."), sys.stdout)
   PY
   PI_MAX_PARALLEL=1 PI_QUEUE_DIR="$smoke_queue" PI_LOG_DIR="$stage/herdr-logs" \
     PI_REPORT_DIR="$stage/herdr-reports" ~/pi-supervisor.sh once
   ```

   In the Herdr UI select `pi-swarm` and the tab named by `echo "$key"`.
   Watch the `job-lead`, `job-builder`, `job-tester` and `job-judge` panes take
   turns, one at a time; capture a redacted screenshot while it is running. In WSL, check tab and pane identity with
   `~/.local/bin/herdr tab list --workspace w3` and
   `~/.local/bin/herdr pane list --workspace w3` (substitute the actual ID
   if different). The panes close after the judge's turn is recorded.
3. After the smoke poller exits, inspect the receipt and log:

   ```bash
   python3 - "$smoke_queue/done/$key.json" <<'PY'
   import json, pathlib, sys
   result = json.loads(pathlib.Path(sys.argv[1]).read_text())["result"]
   for field in ("status", "executionMode", "herdrWorkspace", "herdrTab",
                 "herdrPane", "herdrAgent", "provider", "model", "worktree", "logFile"):
       print(f"{field}: {result[field]}")
   assert result["status"] == "done" and result["executionMode"] == "herdr"
   assert "HERDR_QUEUE_OK" in pathlib.Path(result["logFile"]).read_text(errors="replace")
   PY
   ```

   If there is no done receipt, check `failed/$key.json` and `queued/$key.json`
   under `$smoke_queue`, and the logs under `$stage/herdr-logs`. A successful headless
   receipt on this test is not a Herdr pass; inspect its fallback reason.
4. Verify fallback without stopping Herdr or dispatching other jobs. Use an
   isolated queue and deliberately point the CLI at an absent executable:

   ```bash
   fallback="herdr-fallback-$(date +%s)"
   (
     export PI_QUEUE_DIR="$stage/fallback-queue" PI_LOG_DIR="$stage/fallback-logs"
     export PI_REPORT_DIR="$stage/fallback-reports" HERDR_BIN="$stage/no-herdr"
     python3 - "$fallback" "$PWD" "$profile" <<'PY' | ~/pi-supervisor.sh submit
   import json, sys
   key, repo, profile = sys.argv[1:]
   plan = dict(why="smoke test", how="one turn", **{k: ["none"] for k in ("successCriteria", "nonGoals", "inputs", "stopConditions", "assumptions")})
   json.dump(dict(id=key, repo=repo, localProfile=profile, timeoutSec=180, plan=plan,
                  prompt="Report HEADLESS_QUEUE_OK. Do not edit files."), sys.stdout)
   PY
     ~/pi-supervisor.sh once --sync
     python3 - "$PI_QUEUE_DIR/done/$fallback.json" <<'PY'
   import json, pathlib, sys
   result = json.loads(pathlib.Path(sys.argv[1]).read_text())["result"]
   assert result["executionMode"] == "headless" and "herdrPane" not in result
   assert "falling back to headless runner" in pathlib.Path(result["logFile"]).read_text()
   print(f"Headless fallback: {result['status']}, log: {result['logFile']}")
   PY
   )
   ```

5. After reconciliation and operator approval, resume and restart the timer.
   Report the source SHA, Herdr version, test IDs,
   observed pane, receipt/log paths and pass/fail to the coordinator. Do
   not post raw pane history or arbitrary prompts.

   ```bash
   ~/pi-supervisor.sh resume "combined Herdr and lease repair verified"
   systemctl --user start pi-supervisor.timer
   systemctl --user list-timers pi-supervisor.timer
   ```

## 5. Roll back as a set

Pause, stop the timer and all other refill, and verify the same quiescence as
in step 1. Set `stage`, `runtime` and `dropin` to the exact locations from step 2.

```bash
(
  set -eu
  for file in supervisor/pi_supervisor.py wsl/pi_local.py supervisor/herdr_runner.py; do
    if [[ -e "$stage/previous/$file" ]]; then
      install -m 0644 "$stage/previous/$file" "$runtime/$file"
    elif [[ "$file" == supervisor/herdr_runner.py ]]; then
      rm -f -- "$runtime/$file"
    else
      exit 1
    fi
  done
  if [[ -e "$stage/previous/90-combined-queue.conf" ]]; then
    cp -p "$stage/previous/90-combined-queue.conf" "$dropin"
  else
    rm -f -- "$dropin"
  fi
  systemctl --user daemon-reload
)
```

Leave admission paused and the timer stopped. Do not overwrite current queue
state with the pre-install backup; reconcile new receipts and worktrees first.
