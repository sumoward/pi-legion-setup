# Prompt 12: Legion acceptance and upgrades

**Live acceptance pending.** Muse runs this on the Windows + WSL Legion.
CI tests clean-home setup with stubbed tools, config restore with temporary
files, and engine/network behavior with fixtures; none prove live readiness.
Do not dispatch or steer while Monitor's `getSwarmControl` reports
`shouldDispatch=false`. Do not use a paid provider, alter Smart App Control,
enable remote access or publish evidence.

## 1. Record the baseline and back up

Finish active work; pause automatic dispatch/restarts without killing the
fallback tmux session. Use clean Windows and WSL checkouts at the same
reviewed SHA. Inspect the [pin and listener checklist](SUPPLY-CHAIN.md).
In Windows PowerShell:

```powershell
Set-Location (Read-Host 'Windows checkout path')
$sha = (git rev-parse HEAD).Trim()
git remote get-url origin
if (git status --porcelain) { throw 'Windows checkout is dirty' }
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$out = Join-Path $env:USERPROFILE "pi-hardening-evidence\$stamp"
New-Item -ItemType Directory -Path $out -Force | Out-Null
$ports = 8080,11434,8765,8081
$listeners = @(Get-NetTCPConnection -State Listen | Where-Object { $_.LocalPort -in $ports })
$listeners | Select-Object LocalAddress,LocalPort | Export-Csv -NoTypeInformation (Join-Path $out 'listeners.csv')
if ($listeners | Where-Object { $_.LocalAddress -ne '127.0.0.1' }) { throw 'Non-loopback model listener' }
nvidia-smi --query-gpu=memory.used,memory.total,temperature.gpu --format=csv |
  Set-Content (Join-Path $out 'gpu.csv')
wsl.exe --version | Set-Content (Join-Path $out 'wsl-version.txt')
$stamp; $sha; $env:USERPROFILE; $out
```

In WSL use the printed Windows profile path, timestamp and SHA. Keep both
backups on WSL ext4, outside the checkout. Inspect the files listed in
`scripts/config_backup.py` first: env references are fine; if any actual
secret was stored inline, stop and migrate it out rather than copying it.
The backup is private, **not encrypted**; do not share it.

```bash
cd ~/code/pi-legion-setup
git remote get-url origin
read -r -p 'Expected SHA from PowerShell: ' sha
test "$(git rev-parse HEAD)" = "$sha" && test -z "$(git status --porcelain)" || exit 1
read -r -p 'Windows profile path: ' windows_profile
win_home=$(wslpath -u "$windows_profile") || exit 1
read -r -p 'Timestamp from PowerShell: ' stamp
umask 077
out="$HOME/pi-hardening-evidence/$stamp"
install -d -m 700 "$out"
python3 scripts/config_backup.py backup windows "$out/windows.json" --home "$win_home" || exit 1
python3 scripts/config_backup.py backup wsl "$out/wsl.json" || exit 1
for platform in windows wsl; do
  mkdir "$out/rehearsal-$platform" || exit 1
  python3 scripts/config_backup.py restore "$platform" "$out/$platform.json" --home "$out/rehearsal-$platform" || exit 1
  python3 scripts/config_backup.py backup "$platform" "$out/rehearsal-$platform.json" --home "$out/rehearsal-$platform" || exit 1
  cmp "$out/$platform.json" "$out/rehearsal-$platform.json" || exit 1
  printf 'Restore rehearsal matched: %s\n' "$platform" | tee -a "$out/rehearsal.txt"
done
{ node --version; npm --version; pi --version; ~/.local/bin/herdr --version; sha256sum ~/.local/bin/herdr;
  tmux list-panes -t pi -F '#{pane_index} #{pane_current_command}';
} > "$out/wsl-baseline.txt" 2>&1
```

## 2. Fresh clone test (disposable Windows + WSL test profile only)

Use a separate test profile/distro with no credentials, no production
scheduled tasks, no shared live state and exclusive access to test engines.
Provision the reviewed binaries (including Windows Pi), mirrored WSL networking,
native WSL Node/npm and Ollama model digests from the pin checklist first. Do not run the stock
installer against the deployed Basalt/Herdr profile.

```powershell
$fresh = Join-Path $env:USERPROFILE 'pi-legion-fresh-check'
git clone https://github.com/sumoward/pi-legion-setup.git $fresh
Set-Location $fresh
git checkout --detach (Read-Host 'Reviewed SHA')
$freshLog = Join-Path $env:USERPROFILE 'pi-hardening-fresh-setup.txt'
Remove-Item Env:PI_SSH_PUBKEY -ErrorAction SilentlyContinue
foreach ($step in @('03-wsl-pi-tmux-ssh.ps1','04-tmux-launcher.ps1','05-verify.ps1')) {
  $options = @()
  if ($step -eq '03-wsl-pi-tmux-ssh.ps1') { $options = @('-SkipNpmExtensions') }
  if ($step -eq '05-verify.ps1') { $options = @('-NoOutputFile') }
  & powershell.exe -NoProfile -File (Join-Path '.\scripts' $step) @options 2>&1 |
    Tee-Object -FilePath $freshLog -Append
  if ($LASTEXITCODE -ne 0) { throw "Setup step failed: $step" }
}
```

In the test WSL home use a clean native checkout at the same SHA. Install
`bubblewrap` and `socat` from the reviewed distro repositories first.

```bash
git clone https://github.com/sumoward/pi-legion-setup.git ~/pi-legion-fresh-check
cd ~/pi-legion-fresh-check
read -r -p 'Reviewed SHA: ' sha
git checkout --detach "$sha" || exit 1
set -o pipefail
python3 wsl/pi_local.py ollama --smoke 2>&1 | tee ~/pi-hardening-fresh-ollama.log || exit 1
PI_TMUX_SESSION=pi-fresh PI_LEAD_MODEL=ollama/qwen3.5:9b \
  PI_WORKER1_MODEL=ollama/qwen3.5:9b PI_WORKER2_MODEL=ollama/qwen3.5:9b \
  PI_BUDGET_CAP_USD=0 ~/pi-swarm.sh start "$PWD" fresh-check </dev/null | cat
tmux list-panes -t pi-fresh:wall -F '#{@pi_role} #{pane_current_command}' |
  tee ~/pi-hardening-fresh-panes.txt
```

Require successful setup, four stock pane roles, and the isolated smoke's
`PI_LOCAL_TOOL_OK`; a healthy port alone is not enough. The stock panes are
not isolated, so use no keys or prompts in them during the smoke.

## 3. Migrate one component, then re-benchmark

For each proposed version, retain the old binary/model artifacts and approved
hashes, record old/new SHAs and the config migration, and review release notes.
Run `npm ci` and `bun install --frozen-lockfile` (in `plugins/pi-swarm-voice`) and
the [repo checks](../README.md#run-the-ci-tests-locally) in the candidate
checkout. Change versions between jobs only. Follow the
[Prompt 8 benchmark procedure](BASALT-BENCHMARK-RUNBOOK.md) on Windows + WSL
before and after changing the release, using the same corpus, profiles,
thermals and settings. Avoid concurrent jobs and do not pull mutable tags
mid-test. In WSL set a distinct dir before Step 0 on each pass:

```bash
export RUN_DIR="$out/benchmark-before"  # change to benchmark-after for candidate
```

Collect the raw profiles, thermal CSVs, `report.md` and `verdict.json`.
Require the published Prompt 8 gate (including both Ollama baselines), the
Free Mode smoke and no regression against the previous run. If the candidate
fails or evidence is incomplete, do not adopt. Strata requires separate
[trial approval and removal procedure](STRATA-TRIAL-RUNBOOK.md); do not
activate it just to rehearse an ordinary upgrade.

## 4. Roll back and reboot

Stop candidate jobs/services using the backend runbook, then put the prior
reviewed binaries/models and checkout back before restoring configs. Keep a
new private snapshot if you need to preserve the failed candidate; do not
overwrite the baseline. Restore overlays captured files only: inspect newly
created files, packages, service registrations and tasks separately. It
does not copy credentials, models, binaries, history, monitor state or user
data. Reinstall version-controlled launchers from the prior checkout if
they changed. If the restore reports an error, inspect which files changed
before restarting any services.

```bash
# WSL, with win_home and out set as in `1:
python3 scripts/config_backup.py restore windows "$out/windows.json" --home "$win_home" || exit 1
python3 scripts/config_backup.py restore wsl "$out/wsl.json" || exit 1
```

In Windows PowerShell run the [Ollama rollback commands (Steps 1 and 3)](BACKEND-PROFILE-RUNBOOK.md#3-roll-back-and-verify)
using the actual watchdog/server paths, save the emitted `ollama.jsonl`,
`ollama-resident.json`, `whisper.json` and `gpu-after-rollback.csv` in
`%USERPROFILE%\pi-profile-evidence\<timestamp>`. Confirm Basalt stopped,
Ollama 9B resident and Whisper health and real hold-to-talk paste without
auto-send; repeat the [WSL Ollama smoke](BACKEND-PROFILE-RUNBOOK.md#2-exercise-the-active-profile-in-wsl).
After Brian approves a Windows reboot, run `Restart-Computer` once and
repeat listener, residency, hotkey, pane and Monitor checks after login.
Only restore Basalt/default afterward if requested and again collect health
and a WSL Basalt smoke. Use the [scheduler runbook](VRAM-SCHEDULER-RUNBOOK.md)
for live admission and dashboard evidence; mock contention is not a load test.

## 5. Capture and label the evidence

From WSL use `~/.local/bin/herdr` to attach the existing workspace and
`tmux attach -t pi` to check the fallback; detach without terminating either.
Open Pi Swarm Monitor and verify pane freshness and suspend status without
dispatching. With only a dummy task or benign text visible, run
`Start-Process SnippingTool.exe` in PowerShell; use **New**, select the
window region and save `herdr-panes.png`, `monitor.png` and
`whisper-paste.png` to `$out` from `1 (Windows).
No live screenshots are supplied in the repository. Redact usernames,
network addresses, paths, task text, tokens and third-party data before
sharing. Keep raw files, private snapshots and logs out of git; record
which steps passed, failed, or remain unverified, including whether the
docs matched Windows and WSL behavior.
