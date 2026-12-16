#Requires -Version 5.1
<#
.SYNOPSIS
    Cleanly removes Pi Legion logon autostart (Scheduled Task and/or Startup folder shortcut).
    Requires NO Administrator privileges.
#>
[CmdletBinding()]
param()

$ErrorActionPreference = "Continue"
$ScriptDir   = Split-Path -Parent $MyInvocation.MyCommand.Path
$TaskName    = "PiLegionAutostart"
$StartupDir  = [Environment]::GetFolderPath("Startup")
$ShortcutLnk = Join-Path $StartupDir "$TaskName.lnk"

. (Join-Path $ScriptDir "lib\Common.ps1")

Write-StepHeader "Uninstall Pi Legion Logon Autostart"

$removedAny = $false

$existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($existing) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-CheckResult -Name "Scheduled Task" -Status "PASS" -Detail "Removed '$TaskName'"
    $removedAny = $true
} else {
    Write-CheckResult -Name "Scheduled Task" -Status "INFO" -Detail "'$TaskName' not registered"
}

if (Test-Path $ShortcutLnk) {
    Remove-Item -Path $ShortcutLnk -Force
    Write-CheckResult -Name "Startup Shortcut" -Status "PASS" -Detail "Removed $ShortcutLnk"
    $removedAny = $true
} else {
    Write-CheckResult -Name "Startup Shortcut" -Status "INFO" -Detail "No shortcut at $ShortcutLnk"
}

if ($removedAny) {
    Write-Host ""
    Write-Host "Pi Legion logon autostart removed cleanly." -ForegroundColor Green
} else {
    Write-Host ""
    Write-Host "Nothing to remove — autostart was not installed." -ForegroundColor Yellow
}

exit 0
