# Prompt 13: Mistral API tier rollout (Muse and Brian)

**Repo acceptance uses a loopback mock only.** Nothing here is evidence of a
live Legion run, configured Mistral account, working key, or approved spend.
Keep Mistral opt-in; this procedure does not change the default provider.

## Preconditions (Brian and Muse)

1. Muse completes or confirms the [formal Basalt benchmark](BASALT-BENCHMARK-RUNBOOK.md)
   and [fail-closed local-only verification](BACKEND-PROFILE-RUNBOOK.md) on the
   Lenovo Legion, not the Dell. If either gate is unverified, do not start paid eval.
2. Brian creates the Mistral account himself, checks the exact pinned model IDs,
   reasoning/usage compatibility, input/output/cache prices, licence, retention and
   training opt-out policy, and verifies an active provider-side hard spending limit
   in the [Mistral console](https://console.mistral.ai/). If any check fails or terms
   differ from the pinned settings, stop; do not substitute floating model IDs.
3. Brian approves a bounded one-off comparison budget, job/daily caps, and the
   intended baseline for each candidate independently. Verify the existing
   Moonshot limit too if running Kimi. Use only the checked-in synthetic Pi Eval
   corpus. Do not send private, family, or health material. Save a **redacted**
   spend-limit confirmation (no key, account identifiers, or machine addresses).
   Never enable shell tracing or capture the key setup in a transcript.

## 1. Back up before changing either Pi profile

In Windows PowerShell (adjust the distro only if `wsl.exe -l -q` names it differently):

```powershell
wsl.exe -l -q
$Distro = 'Ubuntu'
$env:PI_WINDOWS_PROFILE = $env:USERPROFILE
$env:PI_MISTRAL_RUN = Get-Date -Format 'yyyyMMdd-HHmmss'
$OriginalWslEnv = $env:WSLENV
$ProfileWslEnv = (($OriginalWslEnv -split ':') + @('PI_WINDOWS_PROFILE/p', 'PI_MISTRAL_RUN') | Where-Object { $_ }) -join ':'
$env:WSLENV = $ProfileWslEnv
wsl.exe -d $Distro
```

In WSL, use the approved checkout/SHA. First inspect the allowlisted files in
`scripts/config_backup.py` for inline secrets. If a secret is stored inline, stop
and migrate it out before backup. Backups are private and **not encrypted**.

```bash
cd ~/code/pi-legion-setup
git rev-parse HEAD
test -z "$(git status --porcelain)" || exit 1
win_home=${PI_WINDOWS_PROFILE:?}
umask 077
out="$HOME/pi-mistral-evidence/${PI_MISTRAL_RUN:?}"
install -d -m 700 "$out" "$out/backup"
python3 scripts/config_backup.py backup windows "$out/backup/windows.json" --home "$win_home" || exit 1
python3 scripts/config_backup.py backup wsl "$out/backup/wsl.json" || exit 1
for script in pi-swarm.sh pi-github-dispatch.sh; do
  if test -f "$HOME/$script"; then cp -p "$HOME/$script" "$out/backup/$script" || exit 1; fi
done
git rev-parse HEAD > "$out/source-sha.txt"
python3 wsl/pi_local.py basalt --smoke > "$out/free-mode-smoke.log" 2>&1 || exit 1
exit
```

## 2. Run the four-way Pi Eval explicitly

Only after the above gates, Brian sets `MISTRAL_API_KEY` in Windows **User**
environment variables using Windows' *Edit environment variables for your
account* dialog (or his vault and the same in-memory process environment).
Never put it in a command line, file, chat, backup, or WSL startup script.
In the **same PowerShell window as Step 1**, forward keys only into the eval
shell. Do not print the environment.

```powershell
$env:MISTRAL_API_KEY = [Environment]::GetEnvironmentVariable('MISTRAL_API_KEY', 'User')
$env:MOONSHOT_API_KEY = [Environment]::GetEnvironmentVariable('MOONSHOT_API_KEY', 'User')
$env:WSLENV = "$ProfileWslEnv`:MISTRAL_API_KEY/u:MOONSHOT_API_KEY/u"
try {
  if (-not $env:MISTRAL_API_KEY -or -not $env:MOONSHOT_API_KEY) { throw 'Both approved eval keys must be available.' }
  wsl.exe -d $Distro
} finally {
  Remove-Item Env:MISTRAL_API_KEY,Env:MOONSHOT_API_KEY -ErrorAction SilentlyContinue
  $env:WSLENV = $OriginalWslEnv
}
```

In that WSL shell:

```bash
cd ~/code/pi-legion-setup
umask 077
out="$HOME/pi-mistral-evidence/${PI_MISTRAL_RUN:?}"
test "$(git rev-parse HEAD)" = "$(cat "$out/source-sha.txt")" || exit 1
read -r -p 'Brian-approved USD cap per eval job (blank uses 0.50): ' PI_BUDGET_CAP_USD
read -r -p 'Brian-approved USD cap per UTC day (blank uses 1.00): ' PI_DAILY_BUDGET_CAP_USD
export PI_BUDGET_CAP_USD PI_DAILY_BUDGET_CAP_USD
(
  export PI_FREE_MODE=1
  unset MISTRAL_API_KEY MOONSHOT_API_KEY
  python3 -m scripts.mistral_tier eval --task-id "eval-$PI_MISTRAL_RUN-tier0" --evidence "$out"
) || exit 1
for candidate in tier1 tier2 tier3; do
  python3 -m scripts.mistral_tier eval --live --tier "$candidate" --max-tier "$candidate" \
    --task-id "eval-$PI_MISTRAL_RUN-$candidate" --evidence "$out" || exit 1
done
read -r -p 'Brian-approved comparison tier for Nano: ' nano_baseline
read -r -p 'Brian-approved comparison tier for Flash: ' flash_baseline
python3 -m scripts.mistral_tier report --evidence "$out" \
  --nano-replaces "$nano_baseline" --flash-replaces "$flash_baseline" > "$out/comparison.md"
python3 scripts/vram_observability.py dashboard --records "$out/tier0.jsonl" \
  --records "$out/tier1.jsonl" --records "$out/tier2.jsonl" --records "$out/tier3.jsonl" \
  --format markdown > "$out/cost-dashboard.md"
unset MISTRAL_API_KEY MOONSHOT_API_KEY
exit
```

Tier 0 above is local Ollama Qwen 3.5 9B. The harness reuses the checked-in
Basalt task corpus and tool/patch evaluators. It stops rather than substituting a
local result into a paid comparison. The paid eval conservatively checks the
model's full input context plus the requested output limit against the remaining
caps before every call, and stops if usable billing data is missing. Kimi may
need a separately approved job limit higher than the default. Do not raise caps
to make a failed run pass. If interrupted during a paid request, reconcile the
local ledger against provider usage before reattempting. Do not run live eval
concurrently with paid Pi panes.

Evidence on the Legion: `~/pi-mistral-evidence/<run>/` contains the source SHA,
private backup, Free Mode smoke log, redacted console confirmation (save as
`console-spend-limit.txt`), per-tier JSON summaries and trial JSONL, escalation
JSONL, comparison table, and cost dashboard. The standard ledgers are
`~/pi-logs/cost-ledger.jsonl` and `~/pi-logs/daily-spend-YYYY-MM-DD.jsonl` (UTC).
Review the comparison and record a separate adopt/reject decision for Nano and
Flash. Missing evidence or a failed gate is not a pass; even a passing gate
does not change defaults or authorize adoption.

## 3. Enable a Pi opt-in only after Brian approves adoption

From Windows PowerShell, open a WSL shell with the same run ID:

```powershell
$env:WSLENV = $ProfileWslEnv
try { wsl.exe -d $Distro } finally { $env:WSLENV = $OriginalWslEnv }
```

In that shell, merge only the new
provider entry into the existing Windows and WSL Pi configs (keeps the current
local backend, Kimi and Pi settings). Verify that no config contains an inline
key. Install the updated guard templates to both profiles, and the two WSL
launchers. These instructions assume the standard Pi agent paths recorded by
the backup.

```bash
cd ~/code/pi-legion-setup
umask 077
win_home=${PI_WINDOWS_PROFILE:?}
python3 - "$win_home" <<'PY' || exit 1
import json
from pathlib import Path
import sys

for home, platform in ((Path(sys.argv[1]), "windows"), (Path.home(), "wsl")):
    target = home / ".pi/agent/models.json"
    current = json.loads(target.read_text(encoding="utf-8"))
    template = json.loads(Path(f"config/models.{platform}.json").read_text(encoding="utf-8"))
    current["providers"]["mistral"] = template["providers"]["mistral"]
    temp = target.with_suffix(".mistral-tmp")
    with temp.open("x", encoding="utf-8") as out:
        json.dump(current, out, indent=2)
        out.write("\n")
    temp.replace(target)
PY
for home in "$win_home" "$HOME"; do
  install -d "$home/.pi/agent/extensions" || exit 1
  for template in damage-control free-mode; do
    install -m 600 "extensions/local-templates/$template.ts" "$home/.pi/agent/extensions/$template.ts" || exit 1
  done
done
install -m 755 wsl/pi-swarm.sh wsl/pi-github-dispatch.sh "$HOME/" || exit 1
```

Restart only the relevant Pi session. Use the exact approved model explicitly;
never add it to `fallback/builder`, `fallback/free`, or local profiles. Example,
**only** for an authorized Nano job, from a dedicated WSL task workspace in an
approved paid shell:

```bash
PI_TASK_ID='approved-nano-job' PI_ROLE='worker1' pi --model mistral/mistral-5-nano-2612 --no-session
```

Verify `cachedTokensIn`, per-pane tokens, and paid cost in the configured ledgers,
`~/code/.swarm/<task-id>.json` for a tracked job, and Pi Swarm Monitor. A standalone
Pi command does not create a swarm state file. The two Pi hooks are secondary
controls: Pi 1.10.0 can catch request-hook errors, and already in-flight turns
can incur spend. Use provider-side limits, stop or explicitly re-run with
`python3 wsl/pi_local.py basalt` from a dedicated worktree when capped, and keep
the bubblewrap launcher as the fail-closed Free Mode boundary.

## 4. Roll back

Stop the opted-in Pi panes and eval shells. Remove `MISTRAL_API_KEY` from the
Windows User environment and current PowerShell process, and restore the prior
`WSLENV`:

```powershell
[Environment]::SetEnvironmentVariable('MISTRAL_API_KEY', $null, 'User')
Remove-Item Env:MISTRAL_API_KEY -ErrorAction SilentlyContinue
$env:WSLENV = $ProfileWslEnv
try { wsl.exe -d $Distro } finally { $env:WSLENV = $OriginalWslEnv }
```

In WSL (select the Step 1 run ID if using a new terminal):

```bash
cd ~/code/pi-legion-setup
unset MISTRAL_API_KEY MOONSHOT_API_KEY
win_home=${PI_WINDOWS_PROFILE:?}
out="$HOME/pi-mistral-evidence/${PI_MISTRAL_RUN:?}"
python3 scripts/config_backup.py restore windows "$out/backup/windows.json" --home "$win_home" || exit 1
python3 scripts/config_backup.py restore wsl "$out/backup/wsl.json" || exit 1
for script in pi-swarm.sh pi-github-dispatch.sh; do
  if test -f "$out/backup/$script"; then
    cp -p "$out/backup/$script" "$HOME/$script" || exit 1
  else
    rm -f "$HOME/$script" || exit 1
  fi
done
python3 wsl/pi_local.py basalt --smoke > "$out/rollback-free-mode-smoke.log" 2>&1 || exit 1
```

If a guard template was newly installed (not present in its backup manifest),
remove only that new template from its profile; restore does not delete files.
Keep the private rollback and spend evidence off Git.
