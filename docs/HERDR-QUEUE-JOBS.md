# Visible queue jobs: Legion install and verification

Run from a Bash shell in Legion Ubuntu WSL as `sumow`. Keep Herdr open with
its `pi-swarm` workspace. Do not run another poller while the timer service
is processing jobs. These steps leave the timer settings, backend selection,
and existing worktrees alone.

## Install only the queue files from GitHub

```bash
cd ~/code/pi-legion-setup
git status --short
read -r -p 'GitHub PR number: ' pr
git fetch https://github.com/sumoward/pi-legion-setup.git "refs/pull/$pr/head"
source_sha=$(git rev-parse FETCH_HEAD)
printf 'Queue source: %s\n' "$source_sha"
install_dir="$HOME/.local/share/pi-swarm/supervisor"
systemctl --user cat pi-supervisor.service
realpath ~/pi-supervisor.sh
```

Confirm the service uses `~/pi-supervisor.sh once` and that the script uses
`~/.local/share/pi-swarm/supervisor/pi_supervisor.py` when there is no
`pi_supervisor.py` alongside the script's resolved path. If the launcher
uses another location, stop and identify the real supervisor location before
installing. Stop only the timer, then let any in-flight service run finish:

```bash
systemctl --user stop pi-supervisor.timer
systemctl --user is-active pi-supervisor.service
~/pi-supervisor.sh status
```

Proceed only when the service is `inactive` and the active job count is zero.
The live test below also requires the queue to have no pending jobs and
admission mode to be `running`. Use a quiet window with no other submissions.

```bash
stage=$(mktemp -d "$HOME/pi-supervisor-herdr.XXXXXX")
mkdir "$stage/previous"
for file in herdr_runner.py pi_supervisor.py; do
  git show "$source_sha:supervisor/$file" > "$stage/$file" || break
done
test -s "$stage/herdr_runner.py" && test -s "$stage/pi_supervisor.py" &&
  cp -p "$install_dir/pi_supervisor.py" "$stage/previous/" &&
  install -m 0644 "$stage/herdr_runner.py" "$install_dir/herdr_runner.py" &&
  install -m 0644 "$stage/pi_supervisor.py" "$install_dir/pi_supervisor.py" &&
  cmp "$stage/herdr_runner.py" "$install_dir/herdr_runner.py" &&
  cmp "$stage/pi_supervisor.py" "$install_dir/pi_supervisor.py" &&
  ~/pi-supervisor.sh status
```

Stop if any install check fails. This copies the two files independently
without switching branches, merging, or overwriting the diverged checkout.
Keep `$stage/previous/pi_supervisor.py` for rollback.

## Verify on the Legion

1. Run `~/.local/bin/herdr --version` and `~/.local/bin/herdr workspace list`.
   Confirm the `pi-swarm` label is present (normally `w3`). Check the
   selected backend with
   `python3 ~/.local/share/pi-swarm/wsl/pi_local.py basalt --check`.
   Use `ollama` instead throughout this procedure only if it is the
   approved resident backend. For a non-default socket, verify that
   `HERDR_SOCKET_PATH` also reaches the correct server from the user service.
2. Submit a disposable worktree job to the service, with the timer still stopped:

   ```bash
   key="herdr-live-$(date +%s)"
   profile=basalt
   python3 - "$key" "$PWD" "$profile" <<'PY' | ~/pi-supervisor.sh submit
   import json, sys
   key, repo, profile = sys.argv[1:]
   json.dump(dict(id=key, repo=repo, localProfile=profile, timeoutSec=180,
                  prompt="Run sleep 20 with the bash tool, then report HERDR_QUEUE_OK. Do not edit files."), sys.stdout)
   PY
   systemctl --user start --no-block pi-supervisor.service
   ```

   In the Herdr UI select `pi-swarm` and the tab named by `echo "$key"`.
   Watch the `worker` pane show an interactive Pi turn; capture a redacted
   screenshot while it is running. In WSL, check tab and pane identity with
   `~/.local/bin/herdr tab list --workspace w3` and
   `~/.local/bin/herdr pane list --workspace w3` (substitute the actual ID
   if different). The pane closes after the turn is recorded.
3. After the service returns to `inactive`, inspect the receipt and log:

   ```bash
   python3 - "$HOME/pi-queue/done/$key.json" <<'PY'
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
   under `~/pi-queue`, and `~/pi-logs/supervisor.log`. A successful headless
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
   json.dump(dict(id=key, repo=repo, localProfile=profile, timeoutSec=180,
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

5. Restart the timer and report the source SHA, Herdr version, test IDs,
   observed pane, receipt/log paths and pass/fail to the coordinator. Do
   not post raw pane history or arbitrary prompts.

   ```bash
   systemctl --user start pi-supervisor.timer
   systemctl --user list-timers pi-supervisor.timer
   ```

If rolling back, stop the timer, let the service go inactive, restore the
previous supervisor with
`install -m 0644 "$stage/previous/pi_supervisor.py" "$install_dir/pi_supervisor.py"`,
then start the timer. The prior supervisor does not import the new adapter.
