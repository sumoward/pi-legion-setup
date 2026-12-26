#Requires -Version 5.1
<#
.SYNOPSIS
    Step 02: Idempotent WSL2 + Ubuntu installation (requires Administrator / UAC).
.DESCRIPTION
    Checks if Ubuntu is already installed in WSL2. If so, exits 0 without changes.
    If not installed and not elevated, exits 2 with clear instructions.
    If elevated, ensures WSL default version is 2 and installs Ubuntu.
    Returns exit code 10 when manual follow-up (reboot or first-launch user creation) is needed.
#>
[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
. (Join-Path $ScriptDir "lib\Common.ps1")

Refresh-SessionPath
Write-StepHeader "02-install-wsl-ubuntu.ps1 — WSL2 Ubuntu Setup"

if (Test-WslUbuntuInstalled) {
    $distro = Get-WslUbuntuName
    Write-CheckResult -Name "WSL Ubuntu" -Status "PASS" -Detail "Already installed ($distro). Skipping install."
    if (-not (Test-WslUbuntuInitialized)) {
        Write-CheckResult -Name "Ubuntu first-launch" -Status "WARN" -Detail "Open Ubuntu from Start Menu to create your Linux user/password."
        exit 10
    }
    exit 0
}

if (-not (Test-IsAdmin)) {
    Write-CheckResult -Name "Elevation" -Status "FAIL" -Detail "Administrator privileges required to install WSL2 Ubuntu."
    Write-Host "Run this script from an Administrator PowerShell, or double-click RUN-ALL.bat." -ForegroundColor Yellow
    exit 2
}

Write-Host "Setting WSL default version to 2..." -ForegroundColor Cyan
& wsl --set-default-version 2 2>&1 | Out-Host

Write-Host "Installing Ubuntu on WSL2 (this may download ~500MB)..." -ForegroundColor Cyan
$ErrorActionPreference = "Continue"
try {
    $installOutput = @(& wsl --install -d Ubuntu --no-launch 2>&1)
    $installCode = $LASTEXITCODE
} finally {
    $ErrorActionPreference = "Stop"
}
$installText = ($installOutput -join "`n") -replace "`0", ""
if ($installText) { Write-Host $installText }

if ($installCode -eq 0) {
    Write-CheckResult -Name "WSL Ubuntu Install" -Status "PASS" -Detail "Ubuntu package installed."
} elseif ($installCode -eq 3010 -or $installText -match '(?i)\b(?:reboot|restart)(?: is)? required\b|\buntil (?:the system|Windows) is (?:rebooted|restarted)\b') {
    Write-CheckResult -Name "wsl --install" -Status "WARN" -Detail "Exited with code $installCode. Restart Windows to continue."
} elseif ((Test-WslUbuntuInstalled) -and -not (Test-WslUbuntuInitialized)) {
    Write-CheckResult -Name "wsl --install" -Status "WARN" -Detail "Exited with code $installCode. Ubuntu is registered and awaiting first launch."
} else {
    Write-CheckResult -Name "wsl --install" -Status "FAIL" -Detail "Exited with code $installCode. Resolve the installation error above and retry."
    exit 1
}

Write-Host ""
Write-Host "MANUAL STEP REQUIRED:" -ForegroundColor Yellow
Write-Host "  1. Restart Windows if prompted."
Write-Host "  2. Launch 'Ubuntu' from the Start Menu and create your Linux username and password."
Write-Host "  3. Re-run RUN-ALL.bat to finish steps 03-05."
exit 10
