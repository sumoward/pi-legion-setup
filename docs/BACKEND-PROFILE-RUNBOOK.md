# Prompt 9: Legion backend switch and Free Mode

**Live Legion verification pending.** Muse runs both halves on the Legion. [Brian's
later Basalt-default decision](BASALT-DEFAULT-2026-12-20.md) supersedes the
original Ollama-default wording. These are explicit profiles, not a
per-request fallback chain:

| Profile | Pi model | Readiness and residency | Whisper |
|---|---|---|---|
| `basalt` (default) | `basalt/qwen4` | `127.0.0.1:8080/health` with `loaded:true`; Ollama process and listener gone | Watchdog and server stopped |
| `ollama` (rollback) | `ollama/qwen3.5:9b` | `127.0.0.1:11434/api/tags` lists local 9B; `/api/ps` shows 9B only, with VRAM allocated | Verify `127.0.0.1:8765/health` reports large-v3-turbo |
| `strata` (trial only) | `strata/qwen3.8-flash-next-iq3_xxs` | Still rejected by the ordinary switch; use the [pinned Prompt 10 trial](STRATA-TRIAL-RUNBOOK.md) for `127.0.0.1:8081/v1/models` and a single opted-in Pi pane | Off during trial; restored with Ollama on exit |

No model is downloaded. Ollama 27B is left installed but deliberately not
loaded by these profiles (it cannot share VRAM with Whisper). VRAM floors
are conservative pre-load checks; do not lower them to force a pass.

## 1. Switch on Windows (PowerShell)

Before switching, verify the Windows and WSL checkouts are clean and on the
expected commit. In Herdr/tmux and Windows Pi, finish or stop active work,
close Pi sessions using the old backend, and ensure no supervisor, task or
Monitor operation can restart an engine during the switch. Do not change
Windows security settings. Check the paths and review the startup launcher;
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
Exit **0** activates the requested profile; exit **2** with a final
`"active", "profile": "ollama"` event means Basalt failed and Ollama + Whisper
were restored; exit **1** means do not launch Pi until recovery is verified.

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
