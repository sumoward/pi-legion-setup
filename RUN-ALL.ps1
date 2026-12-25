#Requires -Version 5.1
<#
.SYNOPSIS
    Idempotent orchestrator for Pi Legion Setup (steps 01-05).
.DESCRIPTION
    Runs 01-check, 02-install-wsl-ubuntu (self-elevating ONLY if Ubuntu is missing),
    03-wsl-pi-tmux-ssh, 04-tmux-launcher, and 05-verify in order.
    Skips completed steps on re-run. Stops cleanly at UAC / restart / Ubuntu first-launch.
.PARAMETER NoElevate
    Do not trigger a UAC prompt; report what requires admin and exit cleanly with code 10.
.PARAMETER SkipVerify
    Skip running 05-verify.ps1 at the end.
#>
[CmdletBinding()]
param(
    [switch]$NoElevate,
    [switch]$SkipVerify
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
. (Join-Path $RepoRoot "scripts\lib\Common.ps1")

Refresh-SessionPath

$LogDir = Join-Path $RepoRoot "logs"
if (-not (Test-Path $LogDir)) { New-Item -ItemType Directory -Path $LogDir -Force | Out-Null }
$LogFile = Join-Path $LogDir ("run-all-" + (Get-Date -Format "yyyyMMdd-HHmmss") + ".log")

try {
    Start-Transcript -Path $LogFile -Force | Out-Null
} catch {
    Write-Warning "Could not start transcript: $_"
}

try {
    Write-StepHeader "Pi Legion Setup Orchestrator (RUN-ALL.ps1)"
    Write-Host "Repo: $RepoRoot"
    Write-Host "Log : $LogFile"

    # Step 01: Read-only check
    Write-StepHeader "Step 01 / 05: Read-Only Host Check"
    & (Join-Path $RepoRoot "scripts\01-check.ps1")

    $backupScript = Join-Path $RepoRoot "scripts\config_backup.py"
    & py.exe -3 $backupScript backup windows --auto
    if ($LASTEXITCODE -ne 0) { throw "Windows configuration backup failed (exit $LASTEXITCODE)." }

    # Step 02: WSL2 + Ubuntu install (idempotent; elevates only if missing)
    Write-StepHeader "Step 02 / 05: WSL2 Ubuntu Check & Install"
    if (Test-WslUbuntuInstalled) {
        Write-CheckResult -Name "WSL Ubuntu" -Status "PASS" -Detail ("Already installed: " + (Get-WslUbuntuName))
    } else {
        if ($NoElevate) {
            Write-CheckResult -Name "WSL Ubuntu" -Status "WARN" -Detail "Not installed. Re-run RUN-ALL.bat without -NoElevate to install (requires UAC)."
            Write-Host ""
            Write-Host "NEXT MANUAL STEP:" -ForegroundColor Yellow
            Write-Host "  1. Double-click RUN-ALL.bat (or run scripts\02-install-wsl-ubuntu.ps1 in Admin PowerShell)."
            Write-Host "  2. Approve UAC, restart if Windows asks, launch Ubuntu once to create your Linux user/password."
            Write-Host "  3. Double-click RUN-ALL.bat again to finish steps 03-05."
            exit 10
        }

        if (Test-IsAdmin) {
            & (Join-Path $RepoRoot "scripts\02-install-wsl-ubuntu.ps1")
            $step2Code = $LASTEXITCODE
        } else {
            Write-Host "WSL Ubuntu is not installed. Requesting UAC elevation ONLY for 02-install-wsl-ubuntu.ps1..." -ForegroundColor Yellow
            $step2Script = Join-Path $RepoRoot "scripts\02-install-wsl-ubuntu.ps1"
            $proc = Start-Process -FilePath "powershell.exe" `
                -ArgumentList "-NoProfile -ExecutionPolicy Bypass -File `"$step2Script`"" `
                -Verb RunAs -Wait -PassThru
            $step2Code = $proc.ExitCode
        }

        if ($step2Code -eq 10) {
            Write-Host ""
            Write-Host "PAUSED AFTER STEP 02 (Action required):" -ForegroundColor Yellow
            Write-Host "  1. Restart Windows if WSL installation requested a reboot."
            Write-Host "  2. Open 'Ubuntu' from the Start Menu once and create your Linux username/password."
            Write-Host "  3. Double-click RUN-ALL.bat again to continue with steps 03-05."
            exit 10
        } elseif ($step2Code -ne 0) {
            throw "Step 02 failed with exit code $step2Code."
        }
    }

    # Verify Ubuntu user has been initialized before running WSL commands
    if (-not (Test-WslUbuntuInitialized)) {
        Write-CheckResult -Name "WSL Ubuntu first-launch" -Status "WARN" -Detail "Ubuntu is installed but Linux user setup is not complete."
        Write-Host ""
        Write-Host "NEXT MANUAL STEP:" -ForegroundColor Yellow
        Write-Host "  1. Open 'Ubuntu' from the Start Menu and create your Linux username & password (never share it)."
        Write-Host "  2. Close or minimize Ubuntu, then double-click RUN-ALL.bat again."
        exit 10
    }

    $backupSource = [Convert]::ToBase64String([System.IO.File]::ReadAllBytes($backupScript))
    Invoke-WslBash -Distro (Get-WslUbuntuName) -Script "set -o pipefail; printf '%s' '$backupSource' | base64 -d | python3 - backup wsl --auto"
    if ($LASTEXITCODE -ne 0) { throw "WSL configuration backup failed (exit $LASTEXITCODE)." }

    # Step 03: Windows + WSL models.json, WSL Pi, tmux, SSH
    Write-StepHeader "Step 03 / 05: Windows + WSL models.json, Pi, tmux, SSH"
    & (Join-Path $RepoRoot "scripts\03-wsl-pi-tmux-ssh.ps1")
    if ($LASTEXITCODE -ne 0) {
        throw "Step 03 failed with exit code $LASTEXITCODE."
    }

    # Step 04: tmux swarm launcher
    Write-StepHeader "Step 04 / 05: Install WSL tmux Swarm Launcher"
    & (Join-Path $RepoRoot "scripts\04-tmux-launcher.ps1")
    if ($LASTEXITCODE -ne 0) {
        throw "Step 04 failed with exit code $LASTEXITCODE."
    }

    # Step 05: Verification checklist
    if (-not $SkipVerify) {
        Write-StepHeader "Step 05 / 05: Verification Checklist"
        & (Join-Path $RepoRoot "scripts\05-verify.ps1")
        if ($LASTEXITCODE -ne 0) {
            Write-Host "Step 05 failed with exit code $LASTEXITCODE." -ForegroundColor Red
            exit $LASTEXITCODE
        }
    }

    Write-Host ""
    Write-Host "All steps finished! Next: open Ubuntu and run ~/pi-swarm.sh" -ForegroundColor Green
    exit 0
}
finally {
    try { Stop-Transcript | Out-Null } catch {}
}
