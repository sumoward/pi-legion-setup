#Requires -Version 5.1
<#
.SYNOPSIS
    Idempotent Windows logon autostart script for Brian's Pi Legion setup (NO admin required).
.DESCRIPTION
    1. Checks Windows native Ollama on http://localhost:11434; starts it if absent and preloads
       ONLY qwen3.5:9b with 30m keep-alive.
    2. Boots WSL2 Ubuntu (user sumow) and verifies mirrored WSL -> Windows Ollama reachability.
    3. Starts tmux session 'pi' (4-pane wall: lead / worker1 / worker2 / shell + ops) ONLY if absent.
    4. Checks Tailscale status and logs peer reachability.
    5. Writes timestamped logs to logs/autostart-YYYYMMDD.log (and logs/autostart-latest.log).
.PARAMETER SkipPreload
    Skip preloading qwen3.5:9b into Ollama VRAM.
#>
[CmdletBinding()]
param(
    [switch]$SkipPreload
)

$ErrorActionPreference = "Continue"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot  = Split-Path -Parent $ScriptDir
. (Join-Path $ScriptDir "lib\Common.ps1")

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

function Test-OllamaReady {
    try {
        $null = Invoke-RestMethod -Uri "http://localhost:11434/api/tags" -TimeoutSec 3
        return $true
    } catch {
        return $false
    }
}

$exitCode = 0
Write-AutoLog "INFO" "=== Pi Legion Autostart Begin (User=$env:USERNAME, Host=$env:COMPUTERNAME) ==="

# Prune autostart logs older than 14 days
try {
    Get-ChildItem -Path $LogDir -Filter "autostart-20*.log" -ErrorAction SilentlyContinue |
        Where-Object { $_.LastWriteTime -lt (Get-Date).AddDays(-14) } |
        Remove-Item -Force -ErrorAction SilentlyContinue
} catch {}

# -------------------------------------------------------------------------
# 1. Windows Native Ollama (:11434) + 9B-only preload (keep-alive 30m)
# -------------------------------------------------------------------------
if (Test-OllamaReady) {
    Write-AutoLog "PASS" "Ollama already reachable on http://localhost:11434."
} else {
    Write-AutoLog "INFO" "Ollama not responding on :11434; starting Windows native Ollama..."
    $ollamaApp = Join-Path $env:LOCALAPPDATA "Programs\Ollama\ollama app.exe"
    $ollamaExe = Join-Path $env:LOCALAPPDATA "Programs\Ollama\ollama.exe"
    if (Test-Path $ollamaApp) {
        Start-Process -FilePath $ollamaApp -WindowStyle Hidden
    } elseif (Test-Path $ollamaExe) {
        Start-Process -FilePath $ollamaExe -ArgumentList "serve" -WindowStyle Hidden
    } elseif (Get-Command ollama -ErrorAction SilentlyContinue) {
        Start-Process -FilePath (Get-Command ollama).Source -ArgumentList "serve" -WindowStyle Hidden
    } else {
        Write-AutoLog "FAIL" "Ollama executable not found."
        $exitCode = 1
    }

    $ready = $false
    for ($i = 0; $i -lt 15; $i++) {
        Start-Sleep -Seconds 2
        if (Test-OllamaReady) { $ready = $true; break }
    }
    if ($ready) {
        Write-AutoLog "PASS" "Ollama started and responding on http://localhost:11434."
    } else {
        Write-AutoLog "FAIL" "Ollama did not become ready on :11434 within 30s."
        $exitCode = 1
    }
}

if (-not $SkipPreload -and (Test-OllamaReady)) {
    try {
        $ps = Invoke-RestMethod -Uri "http://localhost:11434/api/ps" -TimeoutSec 5
        $loadedNames = @($ps.models | ForEach-Object { $_.name })
        if ($loadedNames -contains "qwen3.5:9b") {
            Write-AutoLog "PASS" "Ollama qwen3.5:9b already warm in VRAM."
        } else {
            Write-AutoLog "INFO" "Preloading Ollama qwen3.5:9b (keep_alive=30m)..."
            $null = Invoke-RestMethod -Method Post -Uri "http://localhost:11434/api/generate" `
                -ContentType "application/json" -Body '{"model":"qwen3.5:9b","keep_alive":"30m"}' -TimeoutSec 90
            Write-AutoLog "PASS" "Preloaded qwen3.5:9b (keep_alive=30m)."
        }
    } catch {
        Write-AutoLog "WARN" "Could not preload qwen3.5:9b: $_"
    }
}

# -------------------------------------------------------------------------
# 2. Boot WSL2 Ubuntu + verify mirrored Ollama + start tmux 'pi' if absent
# -------------------------------------------------------------------------
$distro = Get-WslUbuntuName
if (-not $distro) {
    Write-AutoLog "FAIL" "WSL Ubuntu distro not found."
    $exitCode = 1
} else {
    Write-AutoLog "INFO" "Booting WSL2 distro '$distro' and checking tmux session 'pi'..."
    $wslBootScript = @'
set -euo pipefail
export PATH="$HOME/.npm-global/bin:/usr/local/bin:/usr/bin:/bin:$PATH"

echo "WSL_USER=$(whoami)"
if curl -fsS --max-time 3 http://localhost:11434/api/tags >/dev/null 2>&1; then
  echo "WSL_OLLAMA=OK"
else
  echo "WSL_OLLAMA=UNREACHABLE"
fi

if tmux has-session -t pi 2>/dev/null; then
  [ -f "$HOME/.tmux.conf" ] && tmux source-file "$HOME/.tmux.conf" 2>/dev/null || true
  ~/pi-swarm.sh tag-panes >/dev/null 2>&1 || true
  echo "TMUX_ACTION=ALREADY_RUNNING (re-tagged @pi_role, sourced ~/.tmux.conf)"
else
  ~/pi-swarm.sh start "$HOME/code" default >/dev/null
  [ -f "$HOME/.tmux.conf" ] && tmux source-file "$HOME/.tmux.conf" 2>/dev/null || true
  echo "TMUX_ACTION=STARTED"
fi

echo "TMUX_EXTENDED_KEYS=$(tmux show-options -sv extended-keys 2>/dev/null || echo unset)"
echo "TMUX_WINDOWS=$(tmux list-windows -t pi -F '#{window_name}' 2>/dev/null | paste -sd, -)"
tmux list-panes -t pi:wall -F "PANE=#{pane_index}(#{pane_id}):@pi_role=#{@pi_role}:#{pane_current_command}" 2>/dev/null || true
echo "SSHD=$(service ssh status >/dev/null 2>&1 && echo RUNNING || echo STOPPED)"
KEY_COUNT=0
if [ -f "$HOME/.ssh/authorized_keys" ]; then
  KEY_COUNT=$(grep -cE '^(ssh-|ecdsa-|sk-)' "$HOME/.ssh/authorized_keys" 2>/dev/null || true)
  KEY_COUNT="${KEY_COUNT:-0}"
fi
echo "SSH_AUTH_KEYS=${KEY_COUNT} key(s) in ~/.ssh/authorized_keys"
TIMER_STATE="$(systemctl --user is-active pi-supervisor.timer 2>/dev/null)" || TIMER_STATE="inactive"
echo "SUPERVISOR_TIMER=$TIMER_STATE"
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
# 3. Tailscale Status Check: MagicDNS ('gaming') & peer reachability (no raw IPs logged)
# -------------------------------------------------------------------------
if (Get-Command tailscale -ErrorAction SilentlyContinue) {
    $tsIp = ((& tailscale ip -4 2>$null) | Select-Object -First 1)
    $tsStatus = (& tailscale status 2>&1) -join "`n"
    if ($LASTEXITCODE -eq 0 -and $tsIp) {
        $tsIpTrim = $tsIp.Trim()
        $hasMuse = ($tsStatus -match "\bmuse\b")
        $magicDnsOk = $false
        try {
            $resolved = [System.Net.Dns]::GetHostAddresses("gaming") | ForEach-Object { $_.IPAddressToString }
            if ($resolved -contains $tsIpTrim) { $magicDnsOk = $true }
        } catch {}
        Write-AutoLog "PASS" ("Tailscale connected (ipv4_present=True, magicdns_gaming_ok={0}, muse_visible={1})." -f $magicDnsOk, $hasMuse)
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
