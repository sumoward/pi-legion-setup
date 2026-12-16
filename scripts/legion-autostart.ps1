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
  echo "TMUX_ACTION=ALREADY_RUNNING"
else
  ~/pi-swarm.sh start "$HOME/code" default >/dev/null
  echo "TMUX_ACTION=STARTED"
fi

tmux list-panes -t pi:wall -F "PANE=#{pane_index}:#{pane_title}:#{pane_current_command}" 2>/dev/null || true
echo "SSHD=$(service ssh status >/dev/null 2>&1 && echo RUNNING || echo STOPPED)"
echo "SUPERVISOR_TIMER=$(systemctl is-active pi-supervisor.timer 2>/dev/null || echo inactive)"
echo "GH_RUNNER=$(systemctl is-active actions.runner.sumoward-pi-legion-setup.legion-wsl.service 2>/dev/null || echo inactive)"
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
# 3. Tailscale Status Check (read-only)
# -------------------------------------------------------------------------
if (Get-Command tailscale -ErrorAction SilentlyContinue) {
    $tsIp = ((& tailscale ip -4 2>$null) | Select-Object -First 1)
    $tsStatus = (& tailscale status 2>&1) -join "`n"
    if ($LASTEXITCODE -eq 0 -and $tsIp) {
        $hasMuse = ($tsStatus -match "muse")
        Write-AutoLog "PASS" ("Tailscale connected (IP={0}, muse_visible={1})." -f $tsIp.Trim(), $hasMuse)
    } else {
        Write-AutoLog "WARN" "Tailscale installed but not connected/logged in."
    }
} else {
    Write-AutoLog "WARN" "Tailscale CLI not found on PATH."
}

Write-AutoLog "INFO" "=== Pi Legion Autostart Complete (ExitCode=$exitCode) ==="
[System.IO.File]::WriteAllText($LatestLog, ($runLines -join "`n") + "`n", $utf8NoBom)
exit $exitCode
