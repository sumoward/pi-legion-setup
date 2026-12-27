#Requires -Version 5.1
<#
.SYNOPSIS
    Installs Pi Legion autostart (logon-only without admin, or unattended AtStartup with admin).
.DESCRIPTION
    Default (no admin): registers per-user Windows Scheduled Task 'PiLegionAutostart'
    (RunLevel Limited, 15s logon delay, battery-friendly, hidden window), falling back
    to a Startup folder shortcut if Task Scheduler denies access.

    With -Unattended (requires one UAC admin prompt): registers 'PiLegionAutostart'
    with BOTH AtStartup (boot-time, before sign-in) and AtLogOn triggers for the target
    user, and enables Tailscale unattended mode so the tailnet comes up before sign-in.
.PARAMETER Method
    Auto (default), TaskScheduler, or StartupFolder (ignored when -Unattended is set).
.PARAMETER DelaySeconds
    Logon delay in seconds for Task Scheduler (default: 15).
.PARAMETER StartupDelaySeconds
    Boot delay in seconds for the AtStartup trigger when -Unattended is set (default: 20).
.PARAMETER RunNow
    Immediately trigger the autostart script after installing to verify it works.
.PARAMETER BackendProfile
    Select the single local backend to warm (default: basalt; pass ollama on the Legion).
.PARAMETER Unattended
    Enable boot-time unattended start (AtStartup + AtLogOn) and Tailscale unattended mode.
    Requires Administrator privileges.
.PARAMETER AuthMode
    For -Unattended: S4U (default, no password required) or Password (prompts interactively
    on screen via Read-Host -AsSecureString; never logged).
.PARAMETER TargetUser
    Windows account for the scheduled task (default: current domain\username).
.PARAMETER SkipTailscaleUnattended
    When -Unattended is set, skip configuring Tailscale unattended mode.
#>
[CmdletBinding()]
param(
    [ValidateSet("Auto", "TaskScheduler", "StartupFolder")]
    [string]$Method = "Auto",
    [int]$DelaySeconds = 15,
    [int]$StartupDelaySeconds = 20,
    [switch]$RunNow,
    [ValidateSet("basalt", "ollama")]
    [string]$BackendProfile = "basalt",
    [switch]$Unattended,
    [ValidateSet("S4U", "Password")]
    [string]$AuthMode = "S4U",
    [string]$TargetUser = "$env:USERDOMAIN\$env:USERNAME",
    [switch]$SkipTailscaleUnattended
)

$ErrorActionPreference = "Stop"
$ScriptDir   = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot    = Split-Path -Parent $ScriptDir
$AutoScript  = Join-Path $ScriptDir "legion-autostart.ps1"
$AutoArgs    = "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$AutoScript`" -BackendProfile $BackendProfile"
$TaskName    = "PiLegionAutostart"
$StartupDir  = [Environment]::GetFolderPath("Startup")
$ShortcutLnk = Join-Path $StartupDir "$TaskName.lnk"

. (Join-Path $ScriptDir "lib\Common.ps1")

if (-not (Test-Path $AutoScript)) {
    throw "Missing autostart script: $AutoScript"
}

if ($Unattended) {
    if (-not (Test-IsAdmin)) {
        throw "Unattended boot setup requires Administrator privileges. Re-run in an elevated PowerShell window (one UAC prompt)."
    }

    Write-StepHeader "Install Pi Legion Unattended Boot Autostart (Admin)"

    $action = New-ScheduledTaskAction `
        -Execute "powershell.exe" `
        -Argument $AutoArgs `
        -WorkingDirectory $RepoRoot

    $startupTrigger = New-ScheduledTaskTrigger -AtStartup
    $startupTrigger.Delay = "PT${StartupDelaySeconds}S"

    $logonTrigger = New-ScheduledTaskTrigger -AtLogOn -User $TargetUser
    $logonTrigger.Delay = "PT${DelaySeconds}S"

    $settings = New-ScheduledTaskSettingsSet `
        -AllowStartIfOnBatteries `
        -DontStopIfGoingOnBatteries `
        -StartWhenAvailable `
        -MultipleInstances IgnoreNew `
        -ExecutionTimeLimit (New-TimeSpan -Minutes 10)

    $desc = "Unattended boot + logon autostart: warms $BackendProfile, starts WSL2 Ubuntu, self-healing tmux wall, peer link, and Tailscale."

    if ($AuthMode -eq "Password") {
        $secPwd = Read-Host -Prompt "Enter Windows password for $TargetUser (used only to register Scheduled Task; never logged)" -AsSecureString
        $bstr = [System.Runtime.InteropServices.Marshal]::SecureStringToBSTR($secPwd)
        try {
            $plainPwd = [System.Runtime.InteropServices.Marshal]::PtrToStringAuto($bstr)
            $null = Register-ScheduledTask `
                -TaskName $TaskName `
                -Action $action `
                -Trigger @($startupTrigger, $logonTrigger) `
                -User $TargetUser `
                -Password $plainPwd `
                -RunLevel Limited `
                -Settings $settings `
                -Description $desc `
                -Force
        } finally {
            if ($bstr -ne [IntPtr]::Zero) {
                [System.Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
            }
            $plainPwd = $null
        }
        Write-CheckResult -Name "Scheduled Task" -Status "PASS" -Detail "Registered '$TaskName' (User=$TargetUser, AuthMode=Password, Triggers=AtStartup(${StartupDelaySeconds}s)+AtLogOn(${DelaySeconds}s))"
    } else {
        $principal = New-ScheduledTaskPrincipal `
            -UserId $TargetUser `
            -LogonType S4U `
            -RunLevel Limited

        $null = Register-ScheduledTask `
            -TaskName $TaskName `
            -Action $action `
            -Trigger @($startupTrigger, $logonTrigger) `
            -Principal $principal `
            -Settings $settings `
            -Description $desc `
            -Force
        Write-CheckResult -Name "Scheduled Task" -Status "PASS" -Detail "Registered '$TaskName' (User=$TargetUser, AuthMode=S4U, Triggers=AtStartup(${StartupDelaySeconds}s)+AtLogOn(${DelaySeconds}s))"
    }

    # Clean up any fallback Startup shortcut to avoid double-running
    if (Test-Path $ShortcutLnk) { Remove-Item -Path $ShortcutLnk -Force }

    if (-not $SkipTailscaleUnattended) {
        $tsSvc = Get-Service -Name "Tailscale" -ErrorAction SilentlyContinue
        if ($tsSvc) {
            try {
                if ($tsSvc.StartType -ne "Automatic") {
                    Set-Service -Name "Tailscale" -StartupType Automatic
                }
                if ($tsSvc.Status -ne "Running") {
                    Start-Service -Name "Tailscale"
                }
                Write-CheckResult -Name "Tailscale Service" -Status "PASS" -Detail "Service 'Tailscale' set to Automatic and Running"
            } catch {
                Write-CheckResult -Name "Tailscale Service" -Status "WARN" -Detail "Could not configure Tailscale service: $($_.Exception.Message)"
            }
        } else {
            Write-CheckResult -Name "Tailscale Service" -Status "INFO" -Detail "Windows service 'Tailscale' not found"
        }

        Refresh-SessionPath
        if (Get-Command tailscale -ErrorAction SilentlyContinue) {
            $tsOut = & tailscale set --unattended 2>&1
            if ($LASTEXITCODE -eq 0) {
                Write-CheckResult -Name "Tailscale Unattended" -Status "PASS" -Detail "Enabled 'tailscale set --unattended'"
            } else {
                Write-CheckResult -Name "Tailscale Unattended" -Status "WARN" -Detail ("tailscale set --unattended failed: " + ($tsOut -join " "))
            }
        } else {
            Write-CheckResult -Name "Tailscale Unattended" -Status "WARN" -Detail "tailscale.exe not found on PATH"
        }
    }

    Write-Host ""
    Write-Host "Unattended autostart installed via: TaskScheduler ($AuthMode)" -ForegroundColor Green
    Write-Host "Log file location                 : $(Join-Path $RepoRoot 'logs\autostart-latest.log')" -ForegroundColor Cyan

    if ($RunNow) {
        Write-StepHeader "Running Autostart Verification Now"
        & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $AutoScript -BackendProfile $BackendProfile
        if ($LASTEXITCODE -ne 0) {
            throw "Autostart verification exited with code $LASTEXITCODE."
        }
    }
    exit 0
}

Write-StepHeader "Install Pi Legion Logon Autostart (No Admin Required)"

$installedVia = $null

if ($Method -eq "Auto" -or $Method -eq "TaskScheduler") {
    try {
        $action = New-ScheduledTaskAction `
            -Execute "powershell.exe" `
            -Argument $AutoArgs `
            -WorkingDirectory $RepoRoot

        $trigger = New-ScheduledTaskTrigger -AtLogOn -User $TargetUser
        $trigger.Delay = "PT${DelaySeconds}S"

        $principal = New-ScheduledTaskPrincipal `
            -UserId $TargetUser `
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
        Write-CheckResult -Name "Scheduled Task" -Status "PASS" -Detail "Registered '$TaskName' (User=$TargetUser, RunLevel=Limited, Delay=${DelaySeconds}s)"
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
