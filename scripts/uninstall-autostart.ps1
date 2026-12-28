#Requires -Version 5.1
<#
.SYNOPSIS
    Cleanly removes Pi Legion autostart (Scheduled Task and/or Startup folder shortcut).
.PARAMETER DisableTailscaleUnattended
    Also disables Tailscale unattended mode ('tailscale set --unattended=false'). Requires admin.
#>
[CmdletBinding()]
param(
    [switch]$DisableTailscaleUnattended
)

$ErrorActionPreference = "Continue"
$ScriptDir   = Split-Path -Parent $MyInvocation.MyCommand.Path
$TaskName    = "PiLegionAutostart"
$StartupDir  = [Environment]::GetFolderPath("Startup")
$ShortcutLnk = Join-Path $StartupDir "$TaskName.lnk"

. (Join-Path $ScriptDir "lib\Common.ps1")

Write-StepHeader "Uninstall Pi Legion Autostart"

$removedAny = $false

$existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($existing) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-CheckResult -Name "Scheduled Task" -Status "PASS" -Detail "Removed '$TaskName'"
    $removedAny = $true
} else {
    Write-CheckResult -Name "Scheduled Task" -Status "INFO" -Detail "'$TaskName' not registered"
}

if (Get-ScheduledTask -TaskName "PiLegionWslKeepAlive" -ErrorAction SilentlyContinue) {
    Unregister-ScheduledTask -TaskName "PiLegionWslKeepAlive" -Confirm:$false
    Write-CheckResult -Name "WSL Keep-Alive" -Status "PASS" -Detail "Removed 'PiLegionWslKeepAlive'"
    $removedAny = $true
}

if (Test-Path $ShortcutLnk) {
    Remove-Item -Path $ShortcutLnk -Force
    Write-CheckResult -Name "Startup Shortcut" -Status "PASS" -Detail "Removed $ShortcutLnk"
    $removedAny = $true
} else {
    Write-CheckResult -Name "Startup Shortcut" -Status "INFO" -Detail "No shortcut at $ShortcutLnk"
}

if ($DisableTailscaleUnattended) {
    Refresh-SessionPath
    if (Get-Command tailscale -ErrorAction SilentlyContinue) {
        $tsOut = & tailscale set --unattended=false 2>&1
        if ($LASTEXITCODE -eq 0) {
            Write-CheckResult -Name "Tailscale Unattended" -Status "PASS" -Detail "Disabled Tailscale unattended mode"
            $removedAny = $true
        } else {
            Write-CheckResult -Name "Tailscale Unattended" -Status "WARN" -Detail ("Failed to disable unattended mode (run elevated?): " + ($tsOut -join " "))
        }
    } else {
        Write-CheckResult -Name "Tailscale Unattended" -Status "INFO" -Detail "tailscale.exe not found on PATH"
    }
}

if ($removedAny) {
    Write-Host ""
    Write-Host "Pi Legion autostart removed cleanly." -ForegroundColor Green
} else {
    Write-Host ""
    Write-Host "Nothing to remove — autostart was not installed." -ForegroundColor Yellow
}

exit 0
