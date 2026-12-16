#Requires -Version 5.1
<#
.SYNOPSIS
    Step 05: End-to-end verification checklist for Windows + WSL2 Pi Legion setup.
.DESCRIPTION
    Checks every "what good looks like" criterion and writes a paste-ready summary
    to output.txt (no secrets).
#>
[CmdletBinding()]
param(
    [switch]$NoOutputFile
)

$ErrorActionPreference = "Continue"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot  = Split-Path -Parent $ScriptDir
. (Join-Path $ScriptDir "lib\Common.ps1")

Refresh-SessionPath

$passCount = 0
$warnCount = 0
$failCount = 0
$summary = New-Object System.Collections.Generic.List[string]

function Record-Check {
    param(
        [string]$Name,
        [ValidateSet("PASS", "WARN", "FAIL", "SKIP")][string]$Status,
        [string]$Detail
    )
    Write-CheckResult -Name $Name -Status $Status -Detail $Detail
    $summary.Add(("[$Status] $Name : $Detail")) | Out-Null
    switch ($Status) {
        "PASS" { $script:passCount++ }
        "WARN" { $script:warnCount++ }
        "FAIL" { $script:failCount++ }
    }
}

Write-StepHeader "05-verify.ps1 — Pi Legion Verification Checklist"
$summary.Add("=== Pi Legion Verification (" + (Get-Date -Format "yyyy-MM-dd HH:mm:ss zzz") + ") ===") | Out-Null

# 1. Node & npm
if ((Get-Command node -ErrorAction SilentlyContinue) -and (Get-Command npm -ErrorAction SilentlyContinue)) {
    Record-Check -Name "Windows Node/npm" -Status "PASS" -Detail ("node " + (& node -v) + " / npm " + (& npm -v))
} else {
    Record-Check -Name "Windows Node/npm" -Status "FAIL" -Detail "node or npm missing from PATH"
}

# 2. Windows Pi & models
if (Get-Command pi -ErrorAction SilentlyContinue) {
    $piVer = (& pi --version 2>&1) -join ""
    $modelsOut = (& pi --list-models ollama 2>&1) -join " | "
    if ($modelsOut -match "qwen3\.5:9b") {
        Record-Check -Name "Windows Pi + Ollama models" -Status "PASS" -Detail "Pi $piVer; ollama models visible"
    } else {
        Record-Check -Name "Windows Pi + Ollama models" -Status "WARN" -Detail "Pi $piVer; qwen3.5:9b not listed ($modelsOut)"
    }
} else {
    Record-Check -Name "Windows Pi" -Status "FAIL" -Detail "pi not found on PATH"
}

# 3. Windows models.json, model-fallback.json & local extensions check
$winModels = Join-Path $env:USERPROFILE ".pi\agent\models.json"
if (Test-Path $winModels) {
    if (Test-FileHasBom -Path $winModels) {
        Record-Check -Name "Windows models.json BOM" -Status "FAIL" -Detail "UTF-8 BOM detected!"
    } else {
        Record-Check -Name "Windows models.json BOM" -Status "PASS" -Detail "Valid UTF-8 (no BOM)"
    }
} else {
    Record-Check -Name "Windows models.json" -Status "FAIL" -Detail "Missing $winModels"
}

$winFallback = Join-Path $env:USERPROFILE ".pi\agent\model-fallback.json"
if (Test-Path $winFallback) {
    if (Test-FileHasBom -Path $winFallback) {
        Record-Check -Name "Windows model-fallback.json" -Status "FAIL" -Detail "UTF-8 BOM detected!"
    } else {
        Record-Check -Name "Windows model-fallback.json" -Status "PASS" -Detail "Present (UTF-8 no BOM)"
    }
} else {
    Record-Check -Name "Windows model-fallback.json" -Status "WARN" -Detail "Missing $winFallback (run 03/04 to deploy)"
}

$winExtDir = Join-Path $env:USERPROFILE ".pi\agent\extensions"
$requiredExts = @("damage-control.ts", "free-mode.ts", "purpose-gate.ts", "tilldone.ts")
$missingWinExts = @($requiredExts | Where-Object { -not (Test-Path (Join-Path $winExtDir $_)) })
if ($missingWinExts.Count -eq 0) {
    Record-Check -Name "Windows safety extensions" -Status "PASS" -Detail ("All 4 present in {0}" -f $winExtDir)
} else {
    Record-Check -Name "Windows safety extensions" -Status "WARN" -Detail ("Missing: " + ($missingWinExts -join ", "))
}

# 4. Ollama service & models
try {
    $tags = Invoke-RestMethod -Uri "http://localhost:11434/api/tags" -TimeoutSec 5
    $names = @($tags.models | ForEach-Object { $_.name })
    $has9b  = $names -contains "qwen3.5:9b"
    $has27b = $names -contains "qwen3.8:27b"
    if ($has9b -and $has27b) {
        Record-Check -Name "Windows Ollama (:11434)" -Status "PASS" -Detail ("Both daily & heavy ready: " + ($names -join ", "))
    } elseif ($has9b) {
        Record-Check -Name "Windows Ollama (:11434)" -Status "WARN" -Detail ("Daily ready, heavy missing: " + ($names -join ", "))
    } else {
        Record-Check -Name "Windows Ollama (:11434)" -Status "WARN" -Detail ("API OK, models: " + ($names -join ", "))
    }
} catch {
    Record-Check -Name "Windows Ollama (:11434)" -Status "FAIL" -Detail "Cannot reach http://localhost:11434/api/tags"
}

# 5. Tailscale
if (Get-Command tailscale -ErrorAction SilentlyContinue) {
    $ts = (& tailscale status 2>&1) -join "`n"
    if ($LASTEXITCODE -eq 0 -and $ts -match "gaming" -and $ts -match "muse") {
        Record-Check -Name "Tailscale (gaming + muse)" -Status "PASS" -Detail "Both gaming and muse visible on tailnet"
    } elseif ($LASTEXITCODE -eq 0) {
        Record-Check -Name "Tailscale" -Status "WARN" -Detail "Connected, check peers"
    } else {
        Record-Check -Name "Tailscale" -Status "WARN" -Detail "Not connected"
    }
} else {
    Record-Check -Name "Tailscale" -Status "WARN" -Detail "Not installed"
}

# 6. WSL2 Ubuntu + WSL Pi + tmux + Ollama connectivity
$distro = Get-WslUbuntuName
if (-not $distro) {
    Record-Check -Name "WSL2 Ubuntu" -Status "WARN" -Detail "Not installed yet (requires UAC/admin: run RUN-ALL.bat)"
    Record-Check -Name "WSL tmux / Pi / Ollama" -Status "SKIP" -Detail "Waiting for WSL Ubuntu install"
} elseif (-not (Test-WslUbuntuInitialized)) {
    Record-Check -Name "WSL2 Ubuntu" -Status "WARN" -Detail "Installed ($distro) but first-launch user setup pending"
    Record-Check -Name "WSL tmux / Pi / Ollama" -Status "SKIP" -Detail "Waiting for Ubuntu user creation"
} else {
    Record-Check -Name "WSL2 Ubuntu" -Status "PASS" -Detail "Installed & initialized ($distro)"

    $wslCheck = @'
export PATH="$HOME/.npm-global/bin:$PATH"
echo "TMUX=$(tmux -V 2>/dev/null || echo MISSING)"
PI_BIN="$(command -v pi 2>/dev/null || true)"
if [ -x "$HOME/.npm-global/bin/pi" ]; then
  echo "PI=$("$HOME/.npm-global/bin/pi" --version 2>/dev/null || echo MISSING)"
elif [ -n "$PI_BIN" ] && [[ "$PI_BIN" != /mnt/* ]]; then
  echo "PI=$(pi --version 2>/dev/null || echo MISSING)"
else
  echo "PI=MISSING"
fi
echo "SWARM=$([ -x "$HOME/pi-swarm.sh" ] && echo OK || echo MISSING)"
echo "MODELS=$([ -f "$HOME/.pi/agent/models.json" ] && echo OK || echo MISSING)"
echo "FALLBACK=$([ -f "$HOME/.pi/agent/model-fallback.json" ] && echo OK || echo MISSING)"
echo "RULES=$([ -f "$HOME/.pi/damage-control-rules.yaml" ] && echo OK || echo MISSING)"
echo "CODEDIR=$([ -d "$HOME/code" ] && echo OK || echo MISSING)"
EXT_MISSING=""
for ext in damage-control.ts free-mode.ts purpose-gate.ts tilldone.ts; do
  [ -f "$HOME/.pi/agent/extensions/$ext" ] || EXT_MISSING="${EXT_MISSING}${ext},"
done
echo "EXTENSIONS=$([ -z "$EXT_MISSING" ] && echo OK || echo "MISSING:${EXT_MISSING%,}")"
echo "SSH=$(service ssh status >/dev/null 2>&1 && echo RUNNING || echo STOPPED)"
if curl -fsS --max-time 3 http://localhost:11434/api/tags >/dev/null 2>&1; then
  echo "OLLAMA=OK(localhost)"
else
  HOST_IP=$(awk '/^nameserver/ {print $2; exit}' /etc/resolv.conf 2>/dev/null)
  if [ -n "$HOST_IP" ] && curl -fsS --max-time 3 "http://${HOST_IP}:11434/api/tags" >/dev/null 2>&1; then
    echo "OLLAMA=OK($HOST_IP)"
  else
    echo "OLLAMA=UNREACHABLE"
  fi
fi
'@
    $lines = Invoke-WslBash -Distro $distro -Script $wslCheck -LoginShell 2>&1
    $kv = @{}
    foreach ($l in $lines) {
        if ($l -match '^([A-Z]+)=(.*)$') { $kv[$matches[1]] = $matches[2].Trim() }
    }

    Record-Check -Name "WSL tmux" -Status ($(if ($kv["TMUX"] -and $kv["TMUX"] -ne "MISSING") { "PASS" } else { "FAIL" })) -Detail ($kv["TMUX"])
    Record-Check -Name "WSL Pi" -Status ($(if ($kv["PI"] -and $kv["PI"] -ne "MISSING") { "PASS" } else { "FAIL" })) -Detail ($kv["PI"])
    Record-Check -Name "WSL -> Windows Ollama" -Status ($(if ($kv["OLLAMA"] -like "OK*") { "PASS" } else { "WARN" })) -Detail ($kv["OLLAMA"])
    Record-Check -Name "WSL ~/pi-swarm.sh" -Status ($(if ($kv["SWARM"] -eq "OK") { "PASS" } else { "FAIL" })) -Detail ($kv["SWARM"])
    Record-Check -Name "WSL models.json" -Status ($(if ($kv["MODELS"] -eq "OK") { "PASS" } else { "FAIL" })) -Detail ($kv["MODELS"])
    Record-Check -Name "WSL model-fallback.json" -Status ($(if ($kv["FALLBACK"] -eq "OK") { "PASS" } else { "WARN" })) -Detail ($kv["FALLBACK"])
    Record-Check -Name "WSL safety rules" -Status ($(if ($kv["RULES"] -eq "OK") { "PASS" } else { "WARN" })) -Detail ($kv["RULES"])
    Record-Check -Name "WSL safety extensions" -Status ($(if ($kv["EXTENSIONS"] -eq "OK") { "PASS" } else { "WARN" })) -Detail ($kv["EXTENSIONS"])
    Record-Check -Name "WSL ~/code workspace" -Status ($(if ($kv["CODEDIR"] -eq "OK") { "PASS" } else { "WARN" })) -Detail ($kv["CODEDIR"])
    Record-Check -Name "WSL sshd" -Status ($(if ($kv["SSH"] -eq "RUNNING") { "PASS" } else { "WARN" })) -Detail ($kv["SSH"])
}

Write-Host ""
Write-Host ("Summary: {0} PASS, {1} WARN, {2} FAIL" -f $passCount, $warnCount, $failCount) -ForegroundColor Cyan
$summary.Add(("Summary: {0} PASS, {1} WARN, {2} FAIL" -f $passCount, $warnCount, $failCount)) | Out-Null

if (-not $NoOutputFile) {
    $outPath = Join-Path $RepoRoot "output.txt"
    Write-Utf8NoBom -Path $outPath -Content ($summary -join "`r`n")
    Write-Host "Saved verification output to: $outPath (safe to paste to Muse — no secrets)" -ForegroundColor Cyan
}

if ($failCount -gt 0) { exit 1 } else { exit 0 }
