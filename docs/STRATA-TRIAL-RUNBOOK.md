# Prompt 10: one-pane pinned Strata trial (Muse, Legion only)

**Live status: unverified.** Run only in the authorized Legion trial window.
Check the Muse prompt queue and pause Swarm jobs, Pi panes and any scheduled
engine restarts. Use clean Windows and native WSL repo checkouts of the same
commit. Do not change the default provider or enable any cloud route.

## 1. Stage the pinned Windows artifacts

Use Windows PowerShell. The [pin](../config/strata-trial.json) uses the Windows
CUDA 13 assets and SHA-256 digests from the
[Strata v0.2.34 release](https://github.com/Niko1221/Strata/releases/expanded_assets/v0.2.34)
and the two ISTA-DASLab Flash-Next IQ3_XXS shards at the pinned
[model revision](https://huggingface.co/ISTA-DASLab/Qwen3.8-Flash-Next-GSQ-RCO-GGUF/tree/ed59f92082b1e93c0e96d60a8b11aab089b52f09/IQ3_XXS).
The shards alone need about 76 GB of disk; allow at least 100 GB free on the
trial SSD before staging. CUDA 13 needs NVIDIA driver 580 or newer. Downloads
are explicit, public and unauthenticated; no installers, updates, signups or
model pulls. Stop if there is insufficient space or either public source fails.

```powershell
Set-Location (Read-Host 'Absolute path to the Windows pi-legion-setup checkout')
git rev-parse HEAD
git status --short
nvidia-smi
$trial = Join-Path $env:USERPROFILE 'pi-strata-trial'
if (Test-Path -LiteralPath $trial) { throw 'Use a fresh trial directory; see cleanup below' }
$out = Join-Path $env:USERPROFILE ('pi-strata-evidence\' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
$startup = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Startup\LegionWhisperService.cmd'
Get-Content -LiteralPath $startup
$watchdog = Read-Host 'Absolute Whisper watchdog .py path from the launcher'
$server = Read-Host 'Absolute Whisper server .py path from the watchdog'
Get-Item -LiteralPath $watchdog,$server
$common = @('--whisper-watchdog', $watchdog, '--whisper-server', $server)
New-Item -ItemType Directory -Path $trial,$out | Out-Null
$pin = Get-Content .\config\strata-trial.json -Raw | ConvertFrom-Json
foreach ($asset in $pin.artifacts) {
  $dst = Join-Path $trial ('artifacts\' + $asset.file)
  New-Item -ItemType Directory -Force -Path (Split-Path $dst) | Out-Null
  curl.exe --fail --show-error --location --proto '=https' --proto-redir '=https' --output "$dst.part" $asset.url
  if ($LASTEXITCODE -ne 0) { throw "Download failed: $($asset.file)" }
  if ((Get-FileHash -LiteralPath "$dst.part" -Algorithm SHA256).Hash -ne $asset.sha256) {
    throw "Hash mismatch: $($asset.file)"
  }
  Move-Item -LiteralPath "$dst.part" -Destination $dst
}
Copy-Item .\config\strata-trial.json (Join-Path $out 'pin.json')
$out
```

## 2. Collect same-session comparisons, one engine at a time

Use the following PowerShell sequence, pausing after each profile is ready to
run its matching WSL command below. Keep the Basalt drafter-off command in the
foreground; use Ctrl+C to stop it before switching to Ollama. Do not use
a pull or substitute a different model. See the
[Prompt 8 benchmark](BASALT-BENCHMARK-RUNBOOK.md) and
[Prompt 9 switch](BACKEND-PROFILE-RUNBOOK.md) for more detail.

```powershell
# Basalt drafter-on:
py -3 .\scripts\backend_profile.py basalt @common --evidence (Join-Path $out 'basalt.jsonl')
if ($LASTEXITCODE -ne 0) { throw 'Basalt switch failed' }
# After its WSL run, switch to Basalt drafter-off:
$basalt = Join-Path $env:USERPROFILE 'basalt\bin\basalt.exe'
$baseModel = Join-Path $env:USERPROFILE 'basalt\models\Qwen4-35B-A3B-STQ-2.750bpw-12GB.basalt'
Get-Process basalt | Where-Object Path -EQ $basalt | Stop-Process
Push-Location (Join-Path $env:USERPROFILE 'basalt')
& $basalt serve $baseModel --host 127.0.0.1 --port 8080 --kv nvfp4 --max-context 131072 --spec 0 --ple-io direct
Pop-Location
# After its WSL run and Ctrl+C, switch to Ollama 9B:
py -3 .\scripts\backend_profile.py ollama @common --evidence (Join-Path $out 'ollama.jsonl')
if ($LASTEXITCODE -ne 0) { throw 'Ollama switch failed' }
# After its WSL run, unload 9B and stop Whisper watchdog, then server, before 27B:
$env:OLLAMA_HOST = '127.0.0.1:11434'
$ollama = Join-Path $env:LOCALAPPDATA 'Programs\Ollama\ollama.exe'
& $ollama stop qwen3.5:9b
if ($LASTEXITCODE -ne 0) { throw '9B did not unload' }
foreach ($script in @($watchdog, $server)) {
  Get-CimInstance Win32_Process | Where-Object {
    $_.Name -in 'python.exe','pythonw.exe' -and $_.CommandLine -and $_.CommandLine.Contains($script)
  } | ForEach-Object { Stop-Process -Id $_.ProcessId -ErrorAction Stop }
}
$resident = curl.exe --noproxy '*' -fsS http://127.0.0.1:11434/api/ps | ConvertFrom-Json
if ($LASTEXITCODE -ne 0 -or @($resident.models).Count -ne 0) { throw 'Expected no resident Ollama models' }
if (Get-NetTCPConnection -State Listen -LocalPort 8765 -ErrorAction SilentlyContinue) { throw 'Whisper still listening' }
$installed = curl.exe --noproxy '*' -fsS http://127.0.0.1:11434/api/tags | ConvertFrom-Json
if ($LASTEXITCODE -ne 0 -or $installed.models.name -notcontains 'qwen3.8:27b') { throw '27B must already be installed' }
# Run the Ollama 27B benchmark now; the Strata controller will stop Ollama after it.
```

```bash
# In WSL, in the same shell for all four baseline runs and the Strata run:
cd ~/code/pi-legion-setup
git rev-parse HEAD
git status --short
export RUN_DIR="$HOME/pi-strata-evidence/$(date -u +%Y%m%d-%H%M%S)"
mkdir -p "$RUN_DIR"
set -o pipefail
# Run each line ONLY when its matching Windows engine/config is active:
python3 -B -m benchmarks.basalt run --strata-trial --profile basalt-drafter-on  --out-dir "$RUN_DIR"
python3 -B -m benchmarks.basalt run --strata-trial --profile basalt-drafter-off --out-dir "$RUN_DIR"
python3 -B -m benchmarks.basalt run --strata-trial --profile ollama-9b        --out-dir "$RUN_DIR"
python3 -B -m benchmarks.basalt run --strata-trial --profile ollama-27b       --out-dir "$RUN_DIR"
```

## 3. Start the trial and exercise one pane

In the original PowerShell, return to the repo and run the following in the
foreground. It rechecks the hashes, installs the signed engine package into a
private trial directory, stops the other engines, checks free RAM/VRAM/disk
and requires a local launch plan with no downloads. It refuses wildcard or
unowned listeners and verifies the pinned model ID and chat smoke. Wait for
the `active` event. Windows evidence goes under `$out`: `switch.jsonl`
(pins, plans, processes, RAM/VRAM, disk and GPU temperature samples),
`switch.strata.log` and rollback logs. Watch resource samples and stop on
memory pressure, thermal throttling, an unsafe listener or an engine restart.

```powershell
py -3 .\scripts\strata_trial.py --trial-dir $trial @common --evidence (Join-Path $out 'switch.jsonl')
```

In the WSL checkout on the same Legion (mirrored localhost networking and
Prompt 9 Free Mode prerequisites), run the tool smoke and benchmark
**serially**. Start at most one interactive Strata pane, as either lead or
reviewer, after the benchmark exits. Close the pane before ending the trial.
Do not use native Pi, legacy `/free` or ordinary Swarm routing for Strata.

```bash
python3 -B wsl/pi_local.py strata --strata-trial-role reviewer --smoke 2>&1 | tee "$RUN_DIR/strata-pi.log"
# Only continue if the smoke reports external route denied and PI_LOCAL_TOOL_OK.
python3 -B -m benchmarks.basalt run --strata-trial --profile strata-iq3-xxs --out-dir "$RUN_DIR"
python3 -B wsl/pi_local.py strata --strata-trial-role reviewer
# After exiting the pane:
python3 -B -m benchmarks.basalt report --strata-trial --evidence-dir "$RUN_DIR"
```

WSL evidence: `$RUN_DIR/<profile>.json` for each profile,
`thermal-*.csv`, `strata-pi.log`, `verdict.json` and `report.md`. The
report applies Prompt 8's speed, tools, argument and patch gates plus a strict
hard-task gain over Basalt Qwen4 drafter-on. `ELIGIBLE` (exit 0) is **not**
adoption: record the hard-task gain, peak host RAM/VRAM, thermal behavior, disk
footprint and single-pane turnaround versus Basalt, plus Muse's recommendation.
`REJECT` (1), `INCOMPLETE` (2), missing smoke/measurements or a gain not worth
those costs mean do not adopt. Keep and redact the evidence; do not commit it.

## 4. Roll back and remove

Close the WSL pane and press **Ctrl+C once** in the Windows controller.
Confirm the final `active` Ollama event and actually transcribe a short
phrase with Whisper. If the controller was killed before cleanup, run its
recovery command first. Do not kill a PID that the trial does not own; if an
unknown listener remains or recovery fails, stop and investigate.

```powershell
# Only after an interrupted controller that did not restore Ollama:
py -3 .\scripts\strata_trial.py --recover --trial-dir $trial @common --evidence (Join-Path $out 'recovery.jsonl')
# In either case, verify rollback before deleting the trial directory:
if (Get-NetTCPConnection -State Listen -LocalPort 8081 -ErrorAction SilentlyContinue) { throw 'Strata listener remains' }
curl.exe --noproxy '*' -fsS http://127.0.0.1:11434/api/ps -o (Join-Path $out 'ollama-restored.json')
curl.exe --noproxy '*' -fsS http://127.0.0.1:8765/health -o (Join-Path $out 'whisper-restored.json')
# Inspect both files and the process evidence; delete only this dedicated trial directory:
Get-ChildItem -LiteralPath $trial -File -Recurse | Measure-Object -Property Length -Sum |
  Out-File (Join-Path $out 'disk-footprint.txt')
Remove-Item -LiteralPath $trial -Recurse
```

Restore the normal Basalt profile using Prompt 9 once rollback verification is
complete, if Basalt is wanted for the next work. No global Strata installation
or Pi provider configuration is changed by this trial.
