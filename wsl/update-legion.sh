#!/usr/bin/env bash
# Update the Legion to GitHub main, prove the queue gate on one disposable job, then restart the queue.
#
#   cd ~/code/pi-legion-setup && git fetch github main && git show github/main:wsl/update-legion.sh > /tmp/u.sh && bash /tmp/u.sh
#
# Stops at the first problem and leaves the queue timer off. Never changes Windows tasks or
# anything on GitHub. Last, it updates the Windows checkout and runs the PiLegionAutostart task once,
# which starts what a boot would start. If that fails, the queue keeps running if it was on, and this exits 1.
# --no-test skips the disposable job.
set -euo pipefail

repo="${PI_REPO:-$HOME/code/pi-legion-setup}"
remote="${PI_REMOTE:-github}"
queue="${PI_QUEUE_DIR:-$HOME/pi-queue}"
share="$HOME/.local/share/pi-swarm/wsl"
log="$HOME/pi-logs/update-legion-$(date +%Y%m%d-%H%M%S).log"
test_job=1
[[ "${1:-}" != "--no-test" ]] || test_job=0

mkdir -p "$HOME/pi-logs"
exec > >(tee "$log") 2>&1
step() { printf '\n== %s\n' "$*"; }
paused=0
stop() {
  # The timer comes back at the next boot, so put an operator's pause back too.
  [[ $paused = 0 ]] || bash supervisor/pi-supervisor.sh pause "update-legion.sh stopped" || true
  printf '\nSTOPPED: %s\nThe queue timer is off. Log: %s\n' "$*" "$log"
  exit 1
}
trap 'stop "line $LINENO failed"' ERR
count() { find "$queue/$1" -maxdepth 1 -name '*.json' 2>/dev/null | wc -l; }

cd "$repo"
step "1. Stop the queue"
timer=0
systemctl --user is-active --quiet pi-supervisor.timer && timer=1
systemctl --user stop pi-supervisor.timer
if systemctl --user is-active --quiet pi-supervisor.service || [[ "$(count claimed)" != 0 ]]; then
  stop "a job is still running. Let it finish, then run this again."
fi
echo "Timer was $([[ $timer = 1 ]] && echo on || echo off). Queued jobs: $(count queued)"

step "2. Update the checkout"
# Compiled files were once tracked, so running the tests changes them.
git ls-files -z '*.pyc' | xargs -0 -r git checkout -q --
[[ "$(git branch --show-current)" == main ]] || stop "the checkout is on '$(git branch --show-current)', not main."
[[ -z "$(git status --porcelain --untracked-files=no)" ]] || stop "the checkout has uncommitted changes."
before="$(git rev-parse HEAD)"
git fetch -q "$remote" main
git merge -q --ff-only "$remote/main"
echo "$before -> $(git rev-parse HEAD)"

step "3. Install the job scripts"
mkdir -p "$share"
cp -a "$share" "$share.bak-$(date +%Y%m%d-%H%M%S)"
# The agent wall runs from this copy, which also needs these two files.
for file in wsl/pi_*.py wsl/pi_role_limits.mjs config/models.basalt.example.json; do
  install -D -m 0644 "$file" "${share%/wsl}/$file"
done
if [[ ! -L "$HOME/pi-swarm.sh" ]] && ! cmp -s wsl/pi-swarm.sh "$HOME/pi-swarm.sh"; then
  [[ ! -f "$HOME/pi-swarm.sh" ]] || cp -a "$HOME/pi-swarm.sh" "$HOME/pi-swarm.sh.bak-$(date +%Y%m%d-%H%M%S)"
  install -m 0755 wsl/pi-swarm.sh "$HOME/pi-swarm.sh"
fi
systemctl --user try-restart pi-dashboard.service pi-swarm-dashboard.service pi-status-api.service 2>/dev/null || true

step "4. Queue and isolation tests"
# shellcheck disable=SC2086
python3 -B -m unittest ${PI_UPDATE_TESTS:-tests.test_git_guard tests.test_supervisor_herdr tests.test_redaction} 2>&1 | tail -25

step "5. What starts at boot (read only)"
cat "$HOME/.config/pi-swarm/autostart.env" 2>/dev/null || echo "no autostart.env"
systemctl --user cat pi-supervisor.service 2>/dev/null | grep -E '^(ExecStart|Environment)' || true
powershell.exe -NoProfile -Command 'Get-ScheduledTask PiLegion* | ForEach-Object { "$($_.TaskName) $($_.State) $($_.Actions.Execute) $($_.Actions.Arguments)" }' \
  </dev/null 2>/dev/null | tr -d '\r' || echo "Windows tasks not readable from here"

if [[ $test_job = 1 ]]; then
  step "6. One disposable job on the local model (up to 20 minutes)"
  [[ "$(count queued)" == 0 ]] || stop "jobs are waiting in the queue, so the test job was not run."
  if bash supervisor/pi-supervisor.sh status | grep '"paused"' >/dev/null; then
    paused=1
    bash supervisor/pi-supervisor.sh resume "update-legion.sh: update installed"
  fi
  id="canary-$(date +%Y%m%d-%H%M%S)"
  work="$HOME/code/pi-$id"
  git init -q -b main "$work"
  git -C "$work" -c user.name=canary -c user.email=canary@localhost commit -q --allow-empty -m start
  python3 - "$id" "$work" <<'PY' | bash supervisor/pi-supervisor.sh submit
import json, sys
key, work = sys.argv[1:]
plan = json.load(open("supervisor/plan-example.json"))
print(json.dumps({
    "id": key, "title": "Queue check", "purpose": "Check that the role verdicts decide the job",
    "prompt": "Create marker.txt containing legion-ok followed by a newline. Change nothing else.",
    "createdBy": "update-legion.sh", "repo": work, "localProfile": "basalt", "plan": plan,
    "idempotent": False, "budgetCapUsd": 0.0, "timeoutSec": 1200,
    "acceptanceCriteria": ["marker.txt contains exactly legion-ok followed by a newline"],
    "humanApprovalRequired": ["merge", "publish", "send", "spend"]}))
PY
  proved=1
  PI_MAX_PARALLEL=1 PI_LOCAL_PROFILE=basalt timeout 1500 bash supervisor/pi-supervisor.sh once || true
  python3 - "$queue" "$id" <<'PY' || proved=0
import json, pathlib, sys
queue, key = sys.argv[1:]
found = [p for p in pathlib.Path(queue).glob(f"*/{key}*.json") if p.parent.name not in ("queued", "claimed")]
if not found:
    sys.exit("The test job has not finished.")
state, result = found[0].parent.name, json.loads(found[0].read_text()).get("result", {})
verdicts = result.get("roleVerdicts") or {}
print("State:", state, "| Reason:", result.get("reason"), "| Verdicts:", verdicts)
print("Log:", result.get("logFile"))
both = len(verdicts) == 2 and all(v == "pass" for v in verdicts.values())
if state == "done" and not both:
    sys.exit("WRONG: recorded as done without two passing verdicts.")
if not verdicts:
    sys.exit("No tester or judge ran, so this proves nothing about the gate.")
print("Gate works:", "both roles passed it." if both else "it was not counted as success.")
PY
  if [[ $proved = 0 ]]; then
    bash supervisor/pi-supervisor.sh cancel "$id" "update-legion.sh stopped" 2>/dev/null || true
    stop "the test job did not prove the gate."
  fi
fi

step "7. Restart the queue"
if [[ $timer = 1 ]]; then systemctl --user start pi-supervisor.timer; echo "Timer on"; else echo "Timer was off before, left off"; fi
step "8. Windows copy and a start-up rehearsal"
rehearsed=1
if ! command -v powershell.exe >/dev/null; then
  echo "Windows is not reachable from here, skipped"
else
  # The newest test log goes beside the autostart logs, where Windows tools can read it.
  newest="$(ls -t "$HOME"/pi-logs/sup-canary-*.log 2>/dev/null | head -1 || true)"
  [[ -z "$newest" ]] || newest="$(wslpath -w "$newest")"
  windows="$(cat <<'PS'
trap { "Windows step stopped: $($_.Exception.Message)"; exit 1 }
$ErrorActionPreference = 'Stop'
$task = Get-ScheduledTask PiLegionAutostart
if ($task.Actions[0].Arguments -notmatch '-File "([^"]+)\\scripts\\legion-autostart\.ps1"') { throw 'autostart task has no checkout path' }
$copy = $Matches[1]
"Windows copy: $copy"
$ErrorActionPreference = 'Continue'
git -C $copy checkout -q -- '*.pyc' 2>$null
if ((git -C $copy branch --show-current) -ne 'main') { throw 'the Windows copy is not on main' }
if (git -C $copy status --porcelain --untracked-files=no) { throw 'the Windows copy has uncommitted changes' }
git -C $copy fetch -q origin main 2>$null
git -C $copy merge -q --ff-only origin/main 2>$null
if ($LASTEXITCODE -ne 0) { throw 'the Windows copy could not be fast-forwarded' }
"Now at $(git -C $copy rev-parse --short HEAD)"
$logs = Join-Path $copy 'logs'
if ('@NEWEST@') { Copy-Item '@NEWEST@' $logs }
Get-NetTCPConnection -LocalPort 8080 -State Listen -ErrorAction SilentlyContinue | ForEach-Object {
  $p = Get-CimInstance Win32_Process -Filter "ProcessId=$($_.OwningProcess)"
  $parent = (Get-CimInstance Win32_Process -Filter "ProcessId=$($p.ParentProcessId)").Name
  "Model port 8080: $($_.LocalAddress) PID $($p.ProcessId) $($p.Name) started $($p.CreationDate) by $parent | $($p.CommandLine)"
} | Tee-Object (Join-Path $logs 'port-8080.log')
$latest = Join-Path $logs 'autostart-latest.log'
$started = Get-Date
Start-ScheduledTask PiLegionAutostart -ErrorAction Stop
do { Start-Sleep 5 } while (((Get-ScheduledTask PiLegionAutostart).State -eq 'Running') -and ((Get-Date) - $started).TotalMinutes -lt 10)
if ((Get-Item $latest).LastWriteTime -lt $started) { throw 'the start-up rehearsal wrote no log' }
Get-Content $latest
$code = (Get-ScheduledTaskInfo PiLegionAutostart).LastTaskResult
if ($code -ne 0) { throw "the start-up rehearsal failed (task result $code)" }
PS
)"
  windows="$(printf '%s' "${windows//@NEWEST@/"$newest"}" | iconv -t UTF-16LE | base64 -w0)"
  (cd /mnt/c 2>/dev/null || cd /; powershell.exe -NoProfile -ExecutionPolicy Bypass -EncodedCommand "$windows" </dev/null 2>/dev/null) \
    | tr -d '\r' || rehearsed=0
fi

if [[ $rehearsed = 0 ]]; then
  printf '\nUPDATED to %s, but the Windows step FAILED (see step 8). The queue is not affected. Log: %s\n' \
    "$(git rev-parse --short HEAD)" "$log"
  exit 1
fi

printf '\nFINISHED at %s. Log: %s\n' "$(git rev-parse --short HEAD)" "$log"
