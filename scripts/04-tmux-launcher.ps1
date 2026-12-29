#Requires -Version 5.1
<#
.SYNOPSIS
    Step 04: Deploys WSL swarm scripts (~/pi-swarm.sh, ~/pi-worktree.sh, ~/pi-github-dispatch.sh,
    ~/pi-supervisor.sh), ~/.tmux.conf, model-fallback.json, damage-control-rules.yaml, local Pi
    safety extensions (*.ts), and systemd user timer/service units into WSL2 Ubuntu (and syncs
    Windows local Pi extensions).
.DESCRIPTION
    Reads version-controlled scripts & configs from this repo, strips CR/BOM to guarantee LF-only
    UTF-8, verifies bash scripts with `bash -n`, and optionally enables pi-supervisor.timer.
.PARAMETER EnableSupervisorTimer
    Enable and start `~/.config/systemd/user/pi-supervisor.timer` inside WSL2 Ubuntu.
#>
[CmdletBinding()]
param(
    [switch]$EnableSupervisorTimer
)

$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot  = Split-Path -Parent $ScriptDir
. (Join-Path $ScriptDir "lib\Common.ps1")

Write-StepHeader "04-tmux-launcher.ps1 — Deploy WSL Swarm, Extensions & Supervisor"

$distro = Get-WslUbuntuName
if (-not $distro -or -not (Test-WslUbuntuInitialized)) {
    Write-CheckResult -Name "WSL Ubuntu" -Status "WARN" -Detail "Ubuntu not installed/initialized yet. Run steps 02-03 first."
    exit 10
}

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

& wsl -d $distro -e bash -c 'test -x /usr/bin/bwrap && test -x /usr/bin/socat && command -v python3 >/dev/null'
if ($LASTEXITCODE -ne 0) {
    throw "Local isolation requires python3, bubblewrap and socat in WSL. Run scripts/03-wsl-pi-tmux-ssh.ps1 first."
}

$localFiles = @("wsl/pi_local.py", "wsl/pi_plan_gate.py", "wsl/pi_git_guard.py", "wsl/pi_handoff.py", "wsl/pi_build_gate.py", "wsl/pi_role_limits.mjs",
    "supervisor/pi_supervisor.py", "supervisor/herdr_runner.py", "supervisor/work_trail.py", "supervisor/job_git.py",
    "config/models.basalt.example.json")
foreach ($file in $localFiles) {
    $src = Convert-ToWslMountPath (Join-Path $RepoRoot $file)
    $directory = $file.Split('/')[0]
    $target = "~/.local/share/pi-swarm/$file"
    & wsl -d $distro -e bash -c "mkdir -p ~/.local/share/pi-swarm/$directory && install -m 0644 '$src' $target"
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to deploy $target"
    }
}

# 1. Deploy executable bash scripts (LF, no BOM, bash -n verified)
$filesToDeploy = @(
    @{ Src = (Join-Path $RepoRoot "wsl\pi-swarm.sh");             Dst = "~/pi-swarm.sh" },
    @{ Src = (Join-Path $RepoRoot "wsl\pi-worktree.sh");          Dst = "~/pi-worktree.sh" },
    @{ Src = (Join-Path $RepoRoot "wsl\pi-github-dispatch.sh");   Dst = "~/pi-github-dispatch.sh" },
    @{ Src = (Join-Path $RepoRoot "supervisor\pi-supervisor.sh"); Dst = "~/pi-supervisor.sh" }
)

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

# 2. Deploy ~/.tmux.conf (fixes extended-keys warning, sets history-limit 10000, pane role border)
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

# 3. Deploy model-fallback.json and damage-control-rules.yaml (WSL + Windows)
$fallbackSrc = Join-Path $RepoRoot "config\model-fallback.json"
if (Test-Path $fallbackSrc) {
    $fbContent = [System.IO.File]::ReadAllText($fallbackSrc)
    $null = $fbContent | ConvertFrom-Json
    Write-Utf8NoBom -Path (Join-Path $env:USERPROFILE ".pi\agent\model-fallback.json") -Content $fbContent -ForceLF
    $wslFbSrc = Convert-ToWslMountPath $fallbackSrc
    & wsl -d $distro -e bash -c "mkdir -p ~/.pi/agent && tr -d '\r' < '$wslFbSrc' | sed '1s/^\xef\xbb\xbf//' > ~/.pi/agent/model-fallback.json"
    if ($LASTEXITCODE -ne 0) { throw "Failed to deploy ~/.pi/agent/model-fallback.json" }
    Write-CheckResult -Name "model-fallback.json" -Status "PASS" -Detail "Synced to Windows + WSL ~/.pi/agent/"
}

$rulesSrc = Join-Path $RepoRoot "config\damage-control-rules.yaml"
if (Test-Path $rulesSrc) {
    $rulesContent = [System.IO.File]::ReadAllText($rulesSrc)
    $winRulesDst = Join-Path $env:USERPROFILE ".pi\damage-control-rules.yaml"
    if (-not (Test-Path $winRulesDst)) {
        Write-Utf8NoBom -Path $winRulesDst -Content $rulesContent -ForceLF
    }
    $wslRulesSrc = Convert-ToWslMountPath $rulesSrc
    & wsl -d $distro -e bash -c "mkdir -p ~/.pi && tr -d '\r' < '$wslRulesSrc' | sed '1s/^\xef\xbb\xbf//' > ~/.pi/damage-control-rules.yaml"
    if ($LASTEXITCODE -ne 0) { throw "Failed to deploy ~/.pi/damage-control-rules.yaml" }
    Write-CheckResult -Name "damage-control-rules.yaml" -Status "PASS" -Detail "Synced to ~/.pi/"
}

# 4. Deploy self-authored local safety extensions (*.ts) to WSL + Windows ~/.pi/agent/extensions/
$extSrcDir = Join-Path $RepoRoot "extensions\local-templates"
$winExtDir = Join-Path $env:USERPROFILE ".pi\agent\extensions"
if (Test-Path $extSrcDir) {
    if (-not (Test-Path $winExtDir)) { New-Item -ItemType Directory -Path $winExtDir -Force | Out-Null }
    $tsFiles = @(Get-ChildItem -Path $extSrcDir -Filter "*.ts")
    foreach ($ts in $tsFiles) {
        $txt = [System.IO.File]::ReadAllText($ts.FullName)
        Write-Utf8NoBom -Path (Join-Path $winExtDir $ts.Name) -Content $txt -ForceLF
        $wslTsSrc = Convert-ToWslMountPath $ts.FullName
        & wsl -d $distro -e bash -c "mkdir -p ~/.pi/agent/extensions && tr -d '\r' < '$wslTsSrc' | sed '1s/^\xef\xbb\xbf//' > ~/.pi/agent/extensions/$($ts.Name)"
        if ($LASTEXITCODE -ne 0) { throw "Failed to deploy WSL extension $($ts.Name)" }
    }
    Write-CheckResult -Name "Local Pi extensions" -Status "PASS" -Detail ("Synced {0} .ts file(s) to Windows + WSL" -f $tsFiles.Count)
}

# 5. Deploy systemd user units (pi-supervisor.service & pi-supervisor.timer)
$sysdDir = Join-Path $RepoRoot "supervisor\systemd"
if (Test-Path $sysdDir) {
    foreach ($unit in @("pi-supervisor.service", "pi-supervisor.timer")) {
        $unitSrc = Join-Path $sysdDir $unit
        if (Test-Path $unitSrc) {
            $wslUnitSrc = Convert-ToWslMountPath $unitSrc
            & wsl -d $distro -e bash -c "mkdir -p ~/.config/systemd/user && tr -d '\r' < '$wslUnitSrc' | sed '1s/^\xef\xbb\xbf//' > ~/.config/systemd/user/$unit"
            if ($LASTEXITCODE -ne 0) { throw "Failed to deploy systemd unit $unit" }
        }
    }
    if ($EnableSupervisorTimer) {
        & wsl -d $distro -e bash -lc "mkdir -p ~/pi-logs && systemctl --user daemon-reload && systemctl --user enable --now pi-supervisor.timer"
        if ($LASTEXITCODE -eq 0) {
            Write-CheckResult -Name "systemd pi-supervisor.timer" -Status "PASS" -Detail "Deployed and enabled"
        } else {
            Write-CheckResult -Name "systemd pi-supervisor.timer" -Status "WARN" -Detail "Units deployed; timer setup returned $LASTEXITCODE"
        }
    } else {
        & wsl -d $distro -e bash -lc "systemctl --user daemon-reload 2>/dev/null || true"
        Write-CheckResult -Name "systemd user units" -Status "PASS" -Detail "Deployed to ~/.config/systemd/user/ (pass -EnableSupervisorTimer to enable)"
    }
}

Write-Host ""
Write-Host "Launch the swarm in Ubuntu with: ~/pi-swarm.sh start" -ForegroundColor Green
exit 0
