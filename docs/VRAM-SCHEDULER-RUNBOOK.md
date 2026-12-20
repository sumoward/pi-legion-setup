# Prompt 11: Legion VRAM scheduling and observability

**Live Legion verification pending.** The Devin VM tested the scheduler and
dashboard against mocks only. Muse runs the Windows and WSL steps on the
Legion; simulated admissions, preemptions and metrics are not live evidence.

| Mode | Local residency on the 12 GiB VRAM / 64 GiB RAM Legion | Free VRAM / RAM before a full load (MiB) |
|---|---|---:|
| A · Everyday Swarm | Ollama `qwen3.5:9b` + Whisper `large-v3-turbo` | 8600 / 4096 |
| B · Basalt Default | Basalt `qwen4` only | 10500 / 4096 |
| C · Ollama Heavy | Ollama `qwen3.8:27b` only | 9000 / 12288 |
| D · Strata Trial | Strata `qwen3.8-flash-next-iq3_xxs` only; explicit opt-in | 9500 / 12288 |
| E · Dictation / Idle | Whisper `large-v3-turbo` only | 2000 / 2048 |

D also retains the stricter pinned launch checks (10 GiB VRAM, 42 GiB RAM,
20 GiB disk and no downloads at launch). A can retain a healthy Whisper or
9B model and checks the VRAM still needed for the missing model. Do not lower
floors to force admission. Only managed listeners on literal IPv4 loopback
are accepted. A refused switch exits nonzero and may leave conflicts
unloaded; there is no automatic cloud or backend fallback.

## 1. Windows PowerShell: preflight, mock contention, and live switches

Use Python 3.10+, a clean checkout of the reviewed commit, installed local
models, and the verified Whisper startup paths from the
[backend profile runbook](BACKEND-PROFILE-RUNBOOK.md). Finish or stop active
work, close old Pi sessions, and prevent supervisors or scheduled tasks from
restarting engines during the check. Keep the tmux fallback intact. The
scheduler queue is an in-process API: jobs yield at request boundaries,
where they can pause and resume; it does not interrupt unowned Pi panes.

```powershell
Set-Location (Read-Host 'Absolute path to the Windows pi-legion-setup checkout')
git rev-parse HEAD
git status --short
py -3 --version
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$evidence = Join-Path $env:USERPROFILE "pi-vram-evidence\$stamp"
New-Item -ItemType Directory -Path $evidence | Out-Null
$live = Join-Path $evidence 'live-events.jsonl'
$mock = Join-Path $evidence 'mock-events.jsonl'
py -3 .\scripts\vram_scheduler.py status --log $live
if ($LASTEXITCODE -ne 0) { throw 'Windows GPU/RAM preflight failed' }
py -3 .\scripts\vram_scheduler.py switch A --dry-run --log $mock
py -3 .\scripts\vram_scheduler.py simulate-contention --log $mock
if ($LASTEXITCODE -ne 0) { throw 'Mock contention simulation failed' }
py -3 .\scripts\vram_observability.py dashboard --log $mock --format markdown |
  Out-File -Encoding utf8 (Join-Path $evidence 'mock-dashboard.md')

$startup = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Startup\LegionWhisperService.cmd'
Get-Content -LiteralPath $startup
$watchdog = Read-Host 'Absolute watchdog .py path from the startup launcher'
$server = Read-Host 'Absolute server .py path from the watchdog'
Get-Item -LiteralPath $watchdog,$server -ErrorAction Stop
$common = @('--whisper-watchdog', $watchdog, '--whisper-server', $server, '--log', $live)
```

Run one mode at a time and collect the matching WSL health check below
before moving on. For A, B, C and E use:

```powershell
$mode = Read-Host 'Enter A, B, C or E'
if ($mode -notin @('A','B','C','E')) { throw 'Not an ordinary mode' }
py -3 .\scripts\vram_scheduler.py switch $mode @common
if ($LASTEXITCODE -ne 0) { throw 'Switch refused; inspect live-events.jsonl before recovery' }
py -3 .\scripts\vram_scheduler.py status --log $live
py -3 .\scripts\vram_observability.py dashboard --log $live --live --format markdown |
  Out-File -Encoding utf8 (Join-Path $evidence "live-$mode-dashboard.md")
$evidence
```

For D only, use a fresh staged directory with the pinned artifacts from the
[Strata trial runbook](STRATA-TRIAL-RUNBOOK.md#1-stage-the-pinned-windows-artifacts),
without running its separate controller. Run one opted-in Free Mode pane at
most. Close the pane before restoring B; pass the same trial directory so
the scheduler can identify and stop the Strata processes.

```powershell
$trial = Join-Path $env:USERPROFILE 'pi-strata-trial'
py -3 .\scripts\vram_scheduler.py switch D --allow-strata --trial-dir $trial @common
if ($LASTEXITCODE -ne 0) { throw 'Strata switch failed; inspect the evidence before recovery' }
# After the WSL check and after closing the trial pane:
py -3 .\scripts\vram_scheduler.py switch B --trial-dir $trial @common
if ($LASTEXITCODE -ne 0) { throw 'Restoration failed; do not start Pi' }
```

For an ordinary failed switch, inspect `live-events.jsonl` and any engine
logs; use the known-good B command only after the blocking condition is
resolved. If an interrupted D cannot be cleanly identified or stopped,
follow the pinned trial recovery instructions, not an arbitrary PID kill.

## 2. WSL: capture health and render evidence

Use a matching native WSL checkout and mirrored localhost networking. Paste
the Windows `$evidence` path when prompted. Rerun this block after each
successful mode switch. The active endpoint(s) must answer; the inactive
engines must not be listening (expect curl exit code **7**, connection
refused, not an HTTP error). Check the saved JSON for the requested models
and `live-events.jsonl` for no conflicting engine in the final active event.

```bash
cd ~/code/pi-legion-setup
git rev-parse HEAD
git status --short
read -r -p 'Windows $evidence path: ' windows_path
source_dir=$(wslpath -u "$windows_path")
out="$HOME/pi-vram-evidence/$(basename "$source_dir")"
mkdir -p "$out"
cp "$source_dir/"{live-events,mock-events}.jsonl "$out/"
read -r -p 'Active mode (A-E): ' mode
for endpoint in basalt:8080/health ollama:11434/api/ps whisper:8765/health strata:8081/v1/models; do
  engine=${endpoint%%:*}
  curl --noproxy '*' --max-time 5 -fsS "http://127.0.0.1:${endpoint#*:}" \
    -o "$out/$mode-$engine-health.json"
  printf '%s %s curl_exit=%s\n' "$mode" "$engine" "$?"
done | tee "$out/$mode-health-status.txt"
python3 -B scripts/vram_observability.py dashboard --log "$out/live-events.jsonl" \
  --format markdown > "$out/$mode-dashboard.md"
python3 -B scripts/vram_observability.py alerts --log "$out/mock-events.jsonl" \
  --format json > "$out/mock-alerts.json"
```

In the mock file, look for B batch → A interactive → E dictation, then both
paused jobs resuming in reverse order, followed by a refused low-VRAM
request. No conflicting loads should overlap. For live acceptance, record
the A–E health, the Windows resource readings, and whether B was restored.
Use the [Free Mode smoke](BACKEND-PROFILE-RUNBOOK.md#2-exercise-the-active-profile-in-wsl)
on B/A (and the pinned trial's one-pane smoke on D). Transcribe a short
phrase on A or E. Unexpected throttling, failed health, or guard/cleanup
errors are not a pass; preserve the evidence.

To include actual throughput, tool success and estimated Kimi savings, add
`--records /path/to/local-profile.json` to the dashboard command for a
matching [Prompt 8 benchmark report](BASALT-BENCHMARK-RUNBOOK.md), or pass
local inference JSON/JSONL with `tok_per_sec`, `tool_success` (boolean),
`input_tokens` and `output_tokens`. Repeat `--records` for separate
inputs. Missing metrics are unavailable, not zero. The comparison uses
$2 per million input and $10 per million output tokens; no Kimi request
is made. Keep/redact evidence in
`$env:USERPROFILE\pi-vram-evidence\<timestamp>` and
`~/pi-vram-evidence/<timestamp>`; do not commit it.
