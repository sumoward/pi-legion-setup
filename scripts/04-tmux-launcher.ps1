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

foreach ($item in $filesToDeploy) {
    if (-not (Test-Path $item.Src)) {
        throw "Source script not found: $($item.Src)"
    }
    $contentLF = ([System.IO.File]::ReadAllText($item.Src)) -replace "`r`n", "`n"
    $b64 = [Convert]::ToBase64String([System.Text.Encoding]::UTF8.GetBytes($contentLF))
    $cmd = "printf '%s' '$b64' | base64 -d > $($item.Dst) && chmod +x $($item.Dst) && bash -n $($item.Dst)"
    & wsl -d $distro -e bash -c $cmd
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to deploy or syntax-check $($item.Dst)"
    }
    Write-CheckResult -Name $item.Dst -Status "PASS" -Detail "Deployed (LF, no BOM, bash -n OK)"
}

Write-Host ""
Write-Host "Launch the swarm in Ubuntu with: ~/pi-swarm.sh start" -ForegroundColor Green
exit 0
