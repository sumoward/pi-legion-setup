#Requires -Version 5.1
<#
.SYNOPSIS
    Installs Pi Legion logon autostart WITHOUT Administrator privileges.
.DESCRIPTION
    Prefers a per-user Windows Scheduled Task ('PiLegionAutostart', RunLevel Limited,
    15s logon delay, battery-friendly, hidden window). Falls back automatically to a
    per-user Startup folder shortcut if Task Scheduler denies access.
.PARAMETER Method
    Auto (default), TaskScheduler, or StartupFolder.
.PARAMETER DelaySeconds
    Logon delay in seconds for Task Scheduler (default: 15).
.PARAMETER RunNow
    Immediately trigger the autostart script after installing to verify it works.
.PARAMETER BackendProfile
    Select the single local backend to warm at logon (default: basalt).
#>
[CmdletBinding()]
param(
    [ValidateSet("Auto", "TaskScheduler", "StartupFolder")]
    [string]$Method = "Auto",
    [int]$DelaySeconds = 15,
    [switch]$RunNow,
    [ValidateSet("basalt", "ollama")]
    [string]$BackendProfile = "basalt"
)

$ErrorActionPreference = "Stop"
$ScriptDir   = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot    = Split-Path -Parent $ScriptDir
$AutoScript  = Join-Path $ScriptDir "legion-autostart.ps1"
$AutoArgs = "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$AutoScript`" -BackendProfile $BackendProfile"
$TaskName    = "PiLegionAutostart"
$StartupDir  = [Environment]::GetFolderPath("Startup")
$ShortcutLnk = Join-Path $StartupDir "$TaskName.lnk"

. (Join-Path $ScriptDir "lib\Common.ps1")

if (-not (Test-Path $AutoScript)) {
    throw "Missing autostart script: $AutoScript"
}

Write-StepHeader "Install Pi Legion Logon Autostart (No Admin Required)"

$installedVia = $null

if ($Method -eq "Auto" -or $Method -eq "TaskScheduler") {
    try {
        $action = New-ScheduledTaskAction `
            -Execute "powershell.exe" `
            -Argument $AutoArgs `
            -WorkingDirectory $RepoRoot

        $trigger = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
        $trigger.Delay = "PT${DelaySeconds}S"

        $principal = New-ScheduledTaskPrincipal `
            -UserId "$env:USERDOMAIN\$env:USERNAME" `
            -LogonType Interactive `
            -RunLevel Limited

        $settings = New-ScheduledTaskSettingsSet `
            -AllowStartIfOnBatteries `
            -DontStopIfGoingOnBatteries `
            -StartWhenAvailable `
            -MultipleInstances IgnoreNew `
            -ExecutionTimeLimit (New-TimeSpan -Minutes 5)

        $null = Register-ScheduledTask `
            -TaskName $TaskName `
            -Action $action `
            -Trigger $trigger `
            -Principal $principal `
            -Settings $settings `
            -Description "Warms $BackendProfile, starts WSL2 Ubuntu and the tmux wall if absent, and checks Tailscale." `
            -Force

        # Clean up any fallback Startup shortcut to avoid double-running
        if (Test-Path $ShortcutLnk) { Remove-Item -Path $ShortcutLnk -Force }

        $installedVia = "TaskScheduler"
        Write-CheckResult -Name "Scheduled Task" -Status "PASS" -Detail "Registered '$TaskName' (User=$env:USERNAME, RunLevel=Limited, Delay=${DelaySeconds}s)"
    } catch {
        if ($Method -eq "TaskScheduler") {
            throw "Failed to register Scheduled Task '$TaskName': $_"
        }
        Write-CheckResult -Name "Scheduled Task" -Status "WARN" -Detail "Task Scheduler unavailable without admin ($($_.Exception.Message)); falling back to Startup folder."
    }
}

if (-not $installedVia) {
    $wsh = New-Object -ComObject WScript.Shell
    $sc = $wsh.CreateShortcut($ShortcutLnk)
    $sc.TargetPath = "powershell.exe"
    $sc.Arguments = $AutoArgs
    $sc.WorkingDirectory = $RepoRoot
    $sc.WindowStyle = 7  # Minimized/Hidden
    $sc.Description = "Pi Legion Logon Autostart"
    $sc.Save()
    $installedVia = "StartupFolder"
    Write-CheckResult -Name "Startup Shortcut" -Status "PASS" -Detail "Created $ShortcutLnk (no admin required)"
}

Write-Host ""
Write-Host "Autostart installed via: $installedVia" -ForegroundColor Green
Write-Host "Log file location      : $(Join-Path $RepoRoot 'logs\autostart-latest.log')" -ForegroundColor Cyan

if ($RunNow) {
    Write-StepHeader "Running Autostart Verification Now"
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $AutoScript -BackendProfile $BackendProfile
    if ($LASTEXITCODE -ne 0) {
        throw "Autostart verification exited with code $LASTEXITCODE."
    }
}

exit 0
