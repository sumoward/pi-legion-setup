#Requires -Version 5.1
<#
.SYNOPSIS
    Idempotent Windows boot/logon autostart script for Brian's Pi Legion setup.
.DESCRIPTION
    1. Starts or warms only the selected Windows loopback backend; never switches engines.
    2. Boots WSL2 Ubuntu and probes the selected backend over mirrored loopback.
    3. Ensures WSL systemd user units (including self-healing tmux wall + Dell peer link timer)
       and tmux session 'pi' are running without duplicating existing units or panes.
    4. Runs one quiet Dell peer link probe (no-op when omarchy-dell is off).
    5. Checks Tailscale status and logs peer reachability (no raw IPs logged).
    6. Writes timestamped logs to logs/autostart-YYYYMMDD.log (and logs/autostart-latest.log).
.PARAMETER SkipPreload
    Stop backend verification after listener-up (Basalt may load on its own).
.PARAMETER BackendProfile
    Basalt (default) or Ollama.
#>
[CmdletBinding()]
param(
    [switch]$SkipPreload,
    [ValidateSet("basalt", "ollama")]
    [string]$BackendProfile = "basalt"
)

$ErrorActionPreference = "Continue"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot  = Split-Path -Parent $ScriptDir
. (Join-Path $ScriptDir "lib\Common.ps1")

# Defensive Session 0 profile environment population for unattended AtStartup runs
if (-not $env:USERPROFILE) {
    $env:USERPROFILE = [Environment]::GetFolderPath("UserProfile")
}
if (-not $env:LOCALAPPDATA) {
    $localApp = [Environment]::GetFolderPath("LocalApplicationData")
    if (-not $localApp -and $env:USERPROFILE) { $localApp = Join-Path $env:USERPROFILE "AppData\Local" }
    if ($localApp) { $env:LOCALAPPDATA = $localApp }
}
if (-not $env:APPDATA) {
    $roamingApp = [Environment]::GetFolderPath("ApplicationData")
    if (-not $roamingApp -and $env:USERPROFILE) { $roamingApp = Join-Path $env:USERPROFILE "AppData\Roaming" }
    if ($roamingApp) { $env:APPDATA = $roamingApp }
}

Refresh-SessionPath

# Ensure User-scoped MOONSHOT_API_KEY, WSLENV, OLLAMA_KEEP_ALIVE, AGY_ACP_CLI are visible
foreach ($varName in @("MOONSHOT_API_KEY", "WSLENV", "OLLAMA_KEEP_ALIVE", "AGY_ACP_CLI")) {
    $val = [Environment]::GetEnvironmentVariable($varName, "User")
    if ($val) {
        [Environment]::SetEnvironmentVariable($varName, $val, "Process")
    }
}
if ($env:WSLENV -notmatch "MOONSHOT_API_KEY") {
    $env:WSLENV = if ($env:WSLENV) { "$($env:WSLENV):MOONSHOT_API_KEY" } else { "MOONSHOT_API_KEY" }
}

$LogDir = Join-Path $RepoRoot "logs"
if (-not (Test-Path $LogDir)) { New-Item -ItemType Directory -Path $LogDir -Force | Out-Null }
$LogFile   = Join-Path $LogDir ("autostart-" + (Get-Date -Format "yyyyMMdd") + ".log")
$LatestLog = Join-Path $LogDir "autostart-latest.log"
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
$runLines  = New-Object System.Collections.Generic.List[string]

function Write-AutoLog {
    param(
        [string]$Level = "INFO",
        [string]$Message
    )
    $ts = Get-Date -Format "yyyy-MM-dd HH:mm:ss zzz"
    $line = "[$ts] [$Level] $Message"
    $runLines.Add($line) | Out-Null
    [System.IO.File]::AppendAllText($LogFile, $line + "`n", $utf8NoBom)
    Write-Host $line
}

$exitCode = 0
Write-AutoLog "INFO" "=== Pi Legion Autostart Begin (User=$env:USERNAME, Host=$env:COMPUTERNAME, Backend=$BackendProfile) ==="

# Prune autostart logs older than 14 days
try {
    Get-ChildItem -Path $LogDir -Filter "autostart-20*.log" -ErrorAction SilentlyContinue |
        Where-Object { $_.LastWriteTime -lt (Get-Date).AddDays(-14) } |
        Remove-Item -Force -ErrorAction SilentlyContinue
} catch {}

# -------------------------------------------------------------------------
# 1. Selected Windows backend
# -------------------------------------------------------------------------
$backendScript = Join-Path $ScriptDir "backend_profile.py"
$backendEvidence = Join-Path $LogDir ("autostart-backend-" + (Get-Date -Format "yyyyMMdd-HHmmss-fff") + ".jsonl")
$backendArgs = @($BackendProfile.ToLowerInvariant(), "--autostart", "--evidence", $backendEvidence)
if ($SkipPreload) { $backendArgs += "--skip-preload" }
if (-not (Get-Command py.exe -ErrorAction SilentlyContinue)) {
    Write-AutoLog "FAIL" "Windows Python launcher py.exe not found."
    $exitCode = 1
} else {
    $backendOut = @(& py.exe -3 $backendScript @backendArgs 2>&1)
    if ($LASTEXITCODE -ne 0) { $exitCode = 1 }
    $level = if ($exitCode -eq 0) { "PASS" } else { "FAIL" }
    foreach ($line in $backendOut) { Write-AutoLog $level "Backend: $line" }
}

# -------------------------------------------------------------------------
# 2. Boot WSL2 Ubuntu + verify selected backend + ensure tmux 'pi' & units
# -------------------------------------------------------------------------
$distro = Get-WslUbuntuName
if (-not $distro) {
    Write-AutoLog "FAIL" "WSL Ubuntu distro not found."
    $exitCode = 1
} else {
    # A model that fails to start must not also cost SSH, the dashboards and the queue.
    Write-AutoLog "INFO" "Booting WSL2 distro '$distro' and checking tmux session 'pi'..."
    $backendProfileLower = $BackendProfile.ToLowerInvariant()
    $backendUrl = if ($backendProfileLower -eq "basalt") { "http://127.0.0.1:8080/health" } else { "http://127.0.0.1:11434/api/tags" }
    $backendModel = if ($backendProfileLower -eq "basalt") { "basalt/qwen4" } else { "ollama/qwen3.5:9b" }
    $curlFlags = if ($SkipPreload) { "-sS" } else { "-fsS" }
    $wslBootScript = @'
set -euo pipefail
export PATH="$HOME/.npm-global/bin:/usr/local/bin:/usr/bin:/bin:$PATH"

echo "WSL_USER=$(whoami)"
BACKEND_OK=0
if curl --noproxy '*' @CURL_FLAGS@ --max-time 3 '@BACKEND_URL@' >/dev/null; then
  BACKEND_OK=1
  echo "WSL_BACKEND=OK"
else
  echo "WSL_BACKEND=DOWN (starting everything except the wall; its watchdog waits for the backend)"
fi

if [ "$BACKEND_OK" != 1 ]; then
  echo "TMUX_ACTION=SKIPPED"
elif [ -f "$HOME/code/pi-legion-setup/wsl/ensure-swarm-wall.sh" ]; then
  bash "$HOME/code/pi-legion-setup/wsl/ensure-swarm-wall.sh" --once --backend '@BACKEND_PROFILE@' --wait-seconds 30
elif tmux has-session -t pi 2>/dev/null; then
  [ -f "$HOME/.tmux.conf" ] && tmux source-file "$HOME/.tmux.conf" 2>/dev/null || true
  bash ~/pi-swarm.sh tag-panes >/dev/null 2>&1 || true
  echo "TMUX_ACTION=ALREADY_RUNNING (re-tagged @pi_role, sourced ~/.tmux.conf)"
else
  PI_LOCAL_PROFILE='@BACKEND_PROFILE@' PI_LEAD_MODEL='@BACKEND_MODEL@' PI_WORKER1_MODEL='@BACKEND_MODEL@' PI_WORKER2_MODEL='@BACKEND_MODEL@' PI_WORKER3_MODEL='@BACKEND_MODEL@' \
    bash ~/pi-swarm.sh start "$HOME/code" default >/dev/null
  [ -f "$HOME/.tmux.conf" ] && tmux source-file "$HOME/.tmux.conf" 2>/dev/null || true
  echo "TMUX_ACTION=STARTED"
fi

echo "TMUX_EXTENDED_KEYS=$(tmux show-options -sv extended-keys 2>/dev/null || echo unset)"
echo "TMUX_WINDOWS=$(tmux list-windows -t pi -F '#{window_name}' 2>/dev/null | paste -sd, -)"
tmux list-panes -t pi:wall -F "PANE=#{pane_index}(#{pane_id}):@pi_role=#{@pi_role}:#{pane_current_command}" 2>/dev/null || true
SSHD_EN="$(systemctl is-enabled ssh 2>/dev/null || systemctl is-enabled sshd 2>/dev/null || echo unknown)"
echo "SSHD=$(service ssh status >/dev/null 2>&1 && echo RUNNING || echo STOPPED) ENABLED=${SSHD_EN}"
KEY_COUNT=0
if [ -f "$HOME/.ssh/authorized_keys" ]; then
  KEY_COUNT=$(grep -cE '^(ssh-|ecdsa-|sk-)' "$HOME/.ssh/authorized_keys" 2>/dev/null || true)
  KEY_COUNT="${KEY_COUNT:-0}"
fi
echo "SSH_AUTH_KEYS=${KEY_COUNT} key(s) in ~/.ssh/authorized_keys"
if [ -f "$HOME/code/pi-legion-setup/wsl/install-systemd-autostart.sh" ]; then
  bash "$HOME/code/pi-legion-setup/wsl/install-systemd-autostart.sh" --wall --peer-link --with-supervisor --backend '@BACKEND_PROFILE@' || echo "SYSTEMD_AUTOSTART=WARN"
else
  for u in pi-swarm-dashboard.service pi-status-api.service; do
    if systemctl --user list-unit-files "$u" 2>/dev/null | grep -q "$u"; then
      systemctl --user start "$u" 2>/dev/null || true
      echo "UNIT=${u} active=$(systemctl --user is-active "$u" 2>/dev/null || echo inactive)"
    else
      echo "UNIT=${u} MISSING (pull ~/code/pi-legion-setup in WSL and run wsl/install-systemd-autostart.sh)"
    fi
  done
fi
TIMER_STATE="$(systemctl --user is-active pi-supervisor.timer 2>/dev/null)" || TIMER_STATE="inactive"
echo "SUPERVISOR_TIMER=$TIMER_STATE"
if [ -f "$HOME/code/pi-legion-setup/swarm-history/peer_link.py" ]; then
  python3 "$HOME/code/pi-legion-setup/swarm-history/peer_link.py" probe --quiet || true
  echo "PEER_LINK=PROBED"
fi
echo "GH_RUNNER=$(systemctl is-active actions.runner.sumoward-pi-legion-setup.legion-wsl.service 2>/dev/null || echo inactive)"

# Warn on any stale running/planning .swarm jobs (>60m without update)
if [ -d "$HOME/code/.swarm" ]; then
  NOW_S=$(date +%s)
  for f in "$HOME/code/.swarm"/*.json; do
    [ -s "$f" ] || continue
    ST=$(jq -r '.status // "unknown"' "$f" 2>/dev/null || echo unknown)
    if [ "$ST" = "running" ] || [ "$ST" = "planning" ] || [ "$ST" = "delegated" ]; then
      MT=$(stat -c %Y "$f" 2>/dev/null || echo "$NOW_S")
      AGE_M=$(( (NOW_S - MT) / 60 ))
      if [ "$AGE_M" -ge 60 ]; then
        echo "STALE_SWARM_JOB=$(basename "$f") status=$ST age=${AGE_M}m"
      fi
    fi
  done
fi
'@
    $wslBootScript = $wslBootScript.Replace("@BACKEND_URL@", $backendUrl).Replace("@BACKEND_MODEL@", $backendModel).Replace("@BACKEND_PROFILE@", $backendProfileLower).Replace("@CURL_FLAGS@", $curlFlags)
    $wslOut = @(Invoke-WslBash -Distro $distro -Script $wslBootScript -LoginShell 2>&1)
    if ($LASTEXITCODE -ne 0) {
        Write-AutoLog "FAIL" ("WSL bootstrap failed (exit {0}): {1}" -f $LASTEXITCODE, ($wslOut -join " | "))
        $exitCode = 1
    } else {
        foreach ($line in $wslOut) {
            $txt = $line.ToString().Trim()
            if ($txt) { Write-AutoLog "PASS" "WSL: $txt" }
        }
    }
}

# -------------------------------------------------------------------------
# 3. Tailscale Status Check: MagicDNS (this machine) & peer reachability (no raw IPs logged)
# -------------------------------------------------------------------------
if (Get-Command tailscale -ErrorAction SilentlyContinue) {
    $tsIp = ((& tailscale ip -4 2>$null) | Select-Object -First 1)
    $tsStatus = (& tailscale status 2>&1) -join "`n"
    if ($LASTEXITCODE -eq 0 -and $tsIp) {
        $tsIpTrim = $tsIp.Trim()
        $hasMuse = ($tsStatus -match "\bmuse\b")
        $hasDell = ($tsStatus -match "\bomarchy-dell\b")
        $magicDnsOk = $false
        try {
            $selfName = ((& tailscale status --json 2>$null) -join "`n" | ConvertFrom-Json).Self.DNSName.TrimEnd(".")
            $resolved = [System.Net.Dns]::GetHostAddresses($selfName) | ForEach-Object { $_.IPAddressToString }
            if ($resolved -contains $tsIpTrim) { $magicDnsOk = $true }
        } catch {}
        Write-AutoLog "PASS" ("Tailscale connected (ipv4_present=True, magicdns_self_ok={0}, muse_visible={1}, dell_visible={2})." -f $magicDnsOk, $hasMuse, $hasDell)
    } else {
        Write-AutoLog "WARN" "Tailscale installed but not connected/logged in."
    }
} else {
    # Fallback: check Tailscale inside WSL2 Ubuntu if not on Windows PATH (never log raw IPs)
    if ($distro) {
        $wslTs = @(Invoke-WslBash -Distro $distro -Script 'if command -v tailscale >/dev/null 2>&1; then ip=$(tailscale ip -4 2>/dev/null | head -n1); dns=$(getent hosts gaming 2>/dev/null | awk "{print \$1}" | head -n1); echo "WSL_TS_IPV4=$([ -n "$ip" ] && echo present || echo none) MAGICDNS_GAMING=$([ -n "$dns" ] && echo resolved || echo unresolved)"; else echo "WSL_TS=NOT_FOUND"; fi' -LoginShell 2>&1)
        Write-AutoLog "INFO" ("Tailscale (WSL check): " + ($wslTs -join " | "))
    } else {
        Write-AutoLog "WARN" "Tailscale CLI not found on Windows PATH."
    }
}

Write-AutoLog "INFO" "=== Pi Legion Autostart Complete (ExitCode=$exitCode) ==="
[System.IO.File]::WriteAllText($LatestLog, ($runLines -join "`n") + "`n", $utf8NoBom)
exit $exitCode
