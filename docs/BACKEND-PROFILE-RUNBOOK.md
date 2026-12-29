# Prompt 9: Legion backend switch and Free Mode

**Live Legion verification pending.** Muse runs both halves on the Legion. [Brian's
later Basalt-default decision](BASALT-DEFAULT-2026-12-20.md) supersedes the
original Ollama-default wording. These are explicit profiles, not a
per-request fallback chain:

| Profile | Pi model | Readiness and residency | Whisper |
|---|---|---|---|
| `basalt` (default) | `basalt/qwen4` | `127.0.0.1:8080/health` with `loaded:true`; Ollama process and listener gone | GPU copy stopped. The CPU copy on `:8766` keeps running |
| `ollama` (rollback) | `ollama/qwen3.5:9b` | `127.0.0.1:11434/api/tags` lists local 9B; `/api/ps` shows 9B only, with VRAM allocated | Verify `127.0.0.1:8765/health` reports large-v3-turbo |
| `strata` (trial only) | `strata/qwen3.8-flash-next-iq3_xxs` | Still rejected by the ordinary switch; use the [pinned Prompt 10 trial](STRATA-TRIAL-RUNBOOK.md) for `127.0.0.1:8081/v1/models` and a single opted-in Pi pane | Off during trial; restored with Ollama on exit |

No model is downloaded. Ollama 27B is left installed but deliberately not
loaded by these profiles (it cannot share VRAM with Whisper). VRAM floors
are conservative pre-load checks; do not lower them to force a pass.

## 1. Switch on Windows (PowerShell)

**Not yet proven live since the December changes.** Before you try it:

- **Use an administrator PowerShell** if Basalt was started by the boot task, which is every
  normal start. Without it the switch refuses and changes nothing. Ollama and GPU Whisper will
  then also be running as administrator, so switch back from the same window.
- **Close programs that use the graphics card.** Basalt needs 10,500 MiB free to start. Recent
  starts had between 10,515 and 11,260.
- **Know what failure looks like.** If switching to Ollama fails after Basalt has stopped,
  Basalt is not restarted. Run the same command with `basalt` to bring it back. If switching to
  Basalt fails, Ollama is restored and the exit code is 2, most often because of graphics memory.

Before switching, verify the Windows and WSL checkouts are clean and on the
expected commit. In Herdr/tmux and Windows Pi, finish or stop active work,
close Pi sessions using the old backend, and ensure no supervisor, task or
Monitor operation can restart an engine during the switch. Do not change
Windows security settings. Move any inline secrets out of the allowlisted
config files before they are backed up. Check the paths and review the startup launcher;
the exact Whisper Python script paths are installation-specific. Use Python
3.10 or newer in both environments.

```powershell
Set-Location (Read-Host 'Path to Windows pi-legion-setup checkout')
git remote get-url origin
git rev-parse --short HEAD
git status --short
py -3 --version
$startup = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Startup\LegionWhisperService.cmd'
Get-Content -LiteralPath $startup
$watchdog = Read-Host 'Absolute watchdog .py path from the startup launcher'
$server = Read-Host 'Absolute server .py path from the watchdog'
Get-Item -LiteralPath $watchdog,$server | Select-Object FullName
$evidence = Join-Path $env:USERPROFILE ('pi-profile-evidence\' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
New-Item -ItemType Directory -Path $evidence -Force | Out-Null
nvidia-smi --query-gpu=memory.used,memory.total,temperature.gpu --format=csv |
  Tee-Object (Join-Path $evidence 'gpu-before.csv')
$common = @('--whisper-watchdog', $watchdog, '--whisper-server', $server)
py -3 .\scripts\backend_profile.py basalt @common --evidence (Join-Path $evidence 'basalt.jsonl')
$switchResult = $LASTEXITCODE
if ($switchResult -eq 0) {
  curl.exe --noproxy '*' -fsS http://127.0.0.1:8080/health -o (Join-Path $evidence 'basalt-health.json')
  nvidia-smi --query-gpu=memory.used,memory.total,temperature.gpu --format=csv |
    Tee-Object (Join-Path $evidence 'gpu-basalt.csv')
}
```

The process probe requires the named Whisper Python processes to have their
script paths visible as absolute command-line arguments and all three service
listeners to use literal IPv4 loopback. Unknown listeners, inaccessible process
details, failed readiness or insufficient VRAM are not a pass. Keep evidence
in the directory printed by `$evidence`; JSONL contains the process, admission
and result events, and `*.basalt.log` / `*.ollama.log` record spawned engines.
Exit **0** activates the requested profile (or logs `unchanged` when its
owned listeners, expected model residency and absence of conflicts are
verified). Add `--force` to restart and run the post-switch completion smoke
even when healthy. A switch snapshots the Windows configuration before any
engine mutation; backup failure stops the switch. Exit **2** with a final
`"active", "profile": "ollama"` event means Basalt failed and Ollama + Whisper
were restored; exit **1** means do not launch Pi until recovery is verified.

### Churn and startup acceptance for Muse (Windows + WSL)

Mock results are not live Legion evidence. In the maintenance window above,
record the checkout SHA and use the same PowerShell `$common` and `$evidence`:

```powershell
git rev-parse HEAD | Set-Content (Join-Path $evidence 'checkout.txt')
py -3 .\scripts\backend_profile.py basalt @common --evidence (Join-Path $evidence 'resident.jsonl')
py -3 .\scripts\backend_profile.py basalt @common --evidence (Join-Path $evidence 'resident.jsonl')
py -3 .\scripts\backend_profile.py basalt @common --force --evidence (Join-Path $evidence 'forced.jsonl')
.\scripts\legion-autostart.ps1 -BackendProfile basalt
Copy-Item .\logs\autostart-latest.log $evidence
Get-ChildItem .\logs\autostart-backend-*.jsonl | Sort-Object LastWriteTime -Descending |
  Select-Object -First 1 | Copy-Item -Destination $evidence
Get-NetTCPConnection -State Listen | Where-Object { $_.LocalPort -in 8080,11434,8765 } |
  Select-Object LocalAddress,LocalPort,OwningProcess | Export-Csv (Join-Path $evidence 'listeners.csv') -NoTypeInformation
```

Stop on any unexpected exit. The second selection must end in `unchanged`
with the same PIDs and no backup/smoke; the forced selection must log a
`backup` before mutation and finish `active` with a new Basalt PID and a
successful smoke. Confirm all listeners are IPv4 loopback. Autostart evidence
must show ordered `listener-up`, `model-ready`, `first-completion` timing
events for Basalt only. After the explicit Ollama rollback below, repeat
with `ollama` and separate evidence filenames; check only the 9B is resident
and Whisper remains healthy. Only rehearse `RUN-ALL.ps1 -NoElevate` on an
approved test install: check the transcript reports successful Windows and
WSL backups before config writes. Keep archives in each user's
`.pi-legion-backups`; record counts and restore-test results in the evidence,
not the archive contents.

In two native WSL worktree panes, run the launcher below (set `repo` to the
WSL checkout). Send the same harmless prompt prefix plus distinct agent
markers, then a follow-up in each pane:

```bash
python3 "$repo/wsl/pi_local.py" basalt
```

From Windows, run this after each turn while Basalt remains the only backend:

```powershell
curl.exe --noproxy '*' -fsS http://127.0.0.1:8080/slots | Add-Content (Join-Path $evidence 'slots.jsonl')
```

Check the installed Basalt build honors the relay's affinity key: each pane
reuses its slot and cached prefix across turns, and the panes do not share a
session key. If the build does not expose slot/cache details, capture sanitized
server metrics/logs and mark that part unverified rather than inferring hits
from elapsed time. Verify the launcher still reports isolated loopback.
The [role example](../config/pi-roles.example.json) is not installed: in a
disposable Pi config, merge a role's `settings` into `settings.json` and
pass the reviewer's `args` to Pi. Verify Pi recognizes the compaction fields
and only exposes `read,grep,find,ls` for that reviewer. Record tool names
and compaction behavior in `$evidence`; do not copy prompts, config contents
or credentials into shareable evidence.

## 2. Exercise the active profile in WSL

Use a dedicated trusted WSL worktree (not a Windows drive); Pi can edit it.
For a linked Git worktree, run from its root and use standard absolute Git
metadata paths under your WSL home. The common `.git` directory is mounted
read-only: inspect with `git status` inside Free Mode and stage or commit outside it.
The script uses Linux Node and the Linux Pi installed under `~/.npm-global`,
and expects mirrored networking to reach the Windows localhost endpoints.
Install prerequisites once, before starting Free Mode:

```bash
sudo apt-get install bubblewrap socat
cd ~/code/pi-legion-setup
git remote get-url origin
git rev-parse --short HEAD
git status --short
~/.npm-global/bin/pi --version
mkdir -p ~/pi-profile-evidence
set -o pipefail
python3 wsl/pi_local.py basalt --smoke 2>&1 | tee ~/pi-profile-evidence/basalt-pi.log
python3 wsl/pi_local.py basalt
```

Use `ollama` in both Pi commands instead if rollback was activated. From
Windows PowerShell, the same isolation can be exercised via WSL (not native
Windows Pi):

```powershell
wsl.exe -d Ubuntu -- bash -lc 'cd ~/code/pi-legion-setup && python3 wsl/pi_local.py basalt --smoke'
```

The smoke must report **isolated loopback only; external route denied** and
include a successful bash tool event with `PI_LOCAL_TOOL_OK` in its result.
Pi starts with a fresh agent directory and no inherited credentials or
extension hooks. The kernel network namespace has no outside route; the only
bridge forwards the selected local model's chat endpoint and denies redirects,
other models and administration endpoints. No paid request is needed to test
the boundary. If the namespace, proxy or model fails, stop; there is no normal
Pi launch fallback. This is the Free Mode entry point; ordinary native Pi,
existing dispatchers, and the legacy `/free` hook are **not** a hard boundary.
Use trusted engine binaries and worktrees; do not expose host sockets or
credentials to the worktree.

## 3. Roll back and verify

Exit sandboxed Pi sessions first. In the same Windows PowerShell:

```powershell
py -3 .\scripts\backend_profile.py ollama @common --evidence (Join-Path $evidence 'ollama.jsonl')
if ($LASTEXITCODE -ne 0) { throw 'Rollback not verified; do not launch Pi' }
foreach ($probe in @(
  @('ollama-tags', 'http://127.0.0.1:11434/api/tags'),
  @('ollama-resident', 'http://127.0.0.1:11434/api/ps'),
  @('whisper', 'http://127.0.0.1:8765/health')
)) { curl.exe --noproxy '*' -fsS $probe[1] -o (Join-Path $evidence ($probe[0] + '.json')) }
nvidia-smi --query-gpu=memory.used,memory.total,temperature.gpu --format=csv |
  Tee-Object (Join-Path $evidence 'gpu-after-rollback.csv')
```

Check the final process/GPU record for Basalt absent and confirm a real
hold-to-talk transcription before calling Whisper restored. Run the WSL smoke
for Ollama and save it via `tee ~/pi-profile-evidence/ollama-pi.log`. First
check that the Basalt `/health` response and GPU reading were captured in
step 1 before switching away.

Keep evidence out of git and redact before sharing. Mock tests cover the
controller, routing and relay policy, not live models, Whisper, GPU telemetry,
Windows process control or WSL namespace compatibility.
