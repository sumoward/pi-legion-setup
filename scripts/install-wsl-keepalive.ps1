#Requires -Version 5.1
<#
.SYNOPSIS
    Keeps the WSL Ubuntu distro running after the last terminal closes.
.DESCRIPTION
    WSL stops an idle distro, and systemd services do not count as activity. This registers
    the scheduled task 'PiLegionWslKeepAlive', which holds one hidden 'sleep infinity' in the
    distro and restarts it if it ends. No admin is needed for the sign-in version.
    With -Unattended (Administrator) it also starts at boot, before sign-in.

    It replaces any earlier hand-made keep-alive: remove that one after this passes.
    Remove with scripts\uninstall-autostart.ps1.
.PARAMETER Unattended
    Also start at boot. Requires Administrator privileges.
.PARAMETER TargetUser
    Windows account that owns the distro (default: current domain\username).
#>
[CmdletBinding()]
param(
    [switch]$Unattended,
    [string]$TargetUser = "$env:USERDOMAIN\$env:USERNAME"
)

$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$TaskName = "PiLegionWslKeepAlive"
. (Join-Path $ScriptDir "lib\Common.ps1")

if ($Unattended -and -not (Test-IsAdmin)) {
    throw "-Unattended requires Administrator privileges. Re-run in an elevated PowerShell window."
}
$distro = Get-WslUbuntuName
if (-not $distro) { throw "WSL Ubuntu distro not found." }

Write-StepHeader "Install WSL keep-alive for '$distro'"

$action = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument "-NoProfile -WindowStyle Hidden -Command `"& wsl.exe -d '$distro' --exec sleep infinity; exit 1`""
$triggers = @(New-ScheduledTaskTrigger -AtLogOn -User $TargetUser)
$logonType = "Interactive"
if ($Unattended) {
    $triggers += New-ScheduledTaskTrigger -AtStartup
    $logonType = "S4U"
}
$principal = New-ScheduledTaskPrincipal -UserId $TargetUser -LogonType $logonType -RunLevel Limited
# Exit 1 above plus these settings bring it back after 'wsl --shutdown'. Zero means no time limit.
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -MultipleInstances IgnoreNew `
    -RestartCount 999 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit ([TimeSpan]::Zero)

$null = Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $triggers `
    -Principal $principal -Settings $settings -Description "Keeps WSL $distro running for Pi Swarm." -Force
Start-ScheduledTask -TaskName $TaskName
Start-Sleep -Seconds 3
$state = (Get-ScheduledTask -TaskName $TaskName).State
$status = if ($state -eq "Running") { "PASS" } else { "WARN" }
Write-CheckResult -Name "WSL Keep-Alive" -Status $status -Detail "'$TaskName' is $state (User=$TargetUser, AtStartup=$([bool]$Unattended))"
Write-Host "Proof: close every terminal for 10 minutes, then compare 'uptime -s' over SSH." -ForegroundColor Cyan
