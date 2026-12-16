#Requires -Version 5.1
<#
.SYNOPSIS
    Step 04: Installs WSL tmux swarm launcher (~/pi-swarm.sh), worktree manager
    (~/pi-worktree.sh), and supervisor script (~/pi-supervisor.sh) into WSL2 Ubuntu.
.DESCRIPTION
    Reads version-controlled scripts from wsl/ and supervisor/, converts to LF-only
    UTF-8 (no BOM), writes them into WSL $HOME via base64, and marks them executable.
#>
[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot  = Split-Path -Parent $ScriptDir
. (Join-Path $ScriptDir "lib\Common.ps1")

Write-StepHeader "04-tmux-launcher.ps1 — Install WSL Swarm & Supervisor Scripts"

$distro = Get-WslUbuntuName
if (-not $distro -or -not (Test-WslUbuntuInitialized)) {
    Write-CheckResult -Name "WSL Ubuntu" -Status "WARN" -Detail "Ubuntu not installed/initialized yet. Run steps 02-03 first."
    exit 10
}

$filesToDeploy = @(
    @{ Src = (Join-Path $RepoRoot "wsl\pi-swarm.sh");           Dst = "~/pi-swarm.sh" },
    @{ Src = (Join-Path $RepoRoot "wsl\pi-worktree.sh");        Dst = "~/pi-worktree.sh" },
    @{ Src = (Join-Path $RepoRoot "wsl\pi-github-dispatch.sh"); Dst = "~/pi-github-dispatch.sh" },
    @{ Src = (Join-Path $RepoRoot "supervisor\pi-supervisor.sh"); Dst = "~/pi-supervisor.sh" }
)

function Convert-ToWslMountPath {
    param([string]$WinPath)
    $full = [System.IO.Path]::GetFullPath($WinPath)
    if ($full -match '^([A-Za-z]):\\(.*)$') {
        $drive = $Matches[1].ToLowerInvariant()
        $rest  = $Matches[2] -replace '\\', '/'
        return "/mnt/$drive/$rest"
    }
    throw "Cannot convert path to WSL mount path: $WinPath"
}

foreach ($item in $filesToDeploy) {
    if (-not (Test-Path $item.Src)) {
        throw "Source script not found: $($item.Src)"
    }
    $wslSrc = Convert-ToWslMountPath $item.Src
    $cmd = "tr -d '\r' < '$wslSrc' | sed '1s/^\xef\xbb\xbf//' > $($item.Dst) && chmod +x $($item.Dst) && bash -n $($item.Dst)"
    & wsl -d $distro -e bash -c $cmd
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to deploy or syntax-check $($item.Dst)"
    }
    Write-CheckResult -Name $item.Dst -Status "PASS" -Detail "Deployed (LF, no BOM, bash -n OK)"
}

# Deploy ~/.tmux.conf (fixes extended-keys warning, sets history-limit 10000, pane role border)
$tmuxConfSrc = Join-Path $RepoRoot "config\tmux.conf"
if (Test-Path $tmuxConfSrc) {
    $wslTmuxSrc = Convert-ToWslMountPath $tmuxConfSrc
    $tmuxCmd = "tr -d '\r' < '$wslTmuxSrc' | sed '1s/^\xef\xbb\xbf//' > ~/.tmux.conf && (tmux has-session -t pi 2>/dev/null && tmux source-file ~/.tmux.conf || true)"
    & wsl -d $distro -e bash -c $tmuxCmd
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to deploy ~/.tmux.conf"
    }
    Write-CheckResult -Name "~/.tmux.conf" -Status "PASS" -Detail "Deployed (extended-keys on, history-limit 10000)"
}

Write-Host ""
Write-Host "Launch the swarm in Ubuntu with: ~/pi-swarm.sh start" -ForegroundColor Green
exit 0
