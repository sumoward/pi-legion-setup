#Requires -Version 5.1
<#
.SYNOPSIS
    Windows-to-WSL2 Pi Swarm Dispatcher for human users and Windows-side AI assistants.
.DESCRIPTION
    Lets any AI running on Windows (Pi, Antigravity, PyCharm AI, Muse, etc.) start,
    spawn, queue, inspect, send prompts to, and clean up WSL2 tmux Pi Swarm agents
    without PowerShell/bash quoting bugs.
.EXAMPLE
    .\scripts\swarm.ps1 status
    .\scripts\swarm.ps1 start
    .\scripts\swarm.ps1 spawn -Repo "~/repos/my-app" -TaskId "feat-auth" -Purpose "Add unit tests"
    .\scripts\swarm.ps1 spawn -Repo "~/repos/my-app" -TaskId "feat-auth" -Model "fallback/builder" -Purpose "Add auth tests" -Prompt "Add comprehensive unit tests for auth and run pytest."
    .\scripts\swarm.ps1 queue -Repo "~/repos/my-app" -TaskId "fix-bug" -Purpose "Fix null check"
    .\scripts\swarm.ps1 send -TaskId "feat-auth" -Prompt "Summarize what you changed and run tests."
    .\scripts\swarm.ps1 peek -TaskId "feat-auth"
    .\scripts\swarm.ps1 attach
#>
[CmdletBinding()]
param(
    [Parameter(Position = 0)]
    [ValidateSet("start", "status", "spawn", "queue", "send", "peek", "logs", "attach", "stop", "cleanup", "kill-all", "repos")]
    [string]$Action = "status",

    [string]$Repo = "",
    [string]$TaskId = "",
    [string]$Model = "fallback/builder",
    [string]$Purpose = "",
    [string]$Prompt = "",
    [int]$Lines = 60,
    [string]$Distro = ""
)

$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
. (Join-Path $ScriptDir "lib\Common.ps1")

if (-not $Distro) {
    $Distro = Get-WslUbuntuName
    if (-not $Distro) {
        throw "WSL Ubuntu distro not found. Run RUN-ALL.bat first."
    }
}

# Ensure User-scoped MOONSHOT_API_KEY and WSLENV propagate when invoked from older shells
$userKey = [Environment]::GetEnvironmentVariable("MOONSHOT_API_KEY", "User")
if ($userKey -and -not $env:MOONSHOT_API_KEY) {
    $env:MOONSHOT_API_KEY = $userKey
}
$wslEnv = [Environment]::GetEnvironmentVariable("WSLENV", "User")
if ($wslEnv -and ($env:WSLENV -notmatch "MOONSHOT_API_KEY")) {
    $env:WSLENV = if ($env:WSLENV) { "$($env:WSLENV):MOONSHOT_API_KEY" } else { "MOONSHOT_API_KEY" }
}

function ConvertTo-BashSingleQuoted([string]$Text) {
    return "'" + ($Text -replace "'", "'""'""'") + "'"
}

switch ($Action) {
    "status" {
        Invoke-WslBash -Distro $Distro -LoginShell -Script '~/pi-swarm.sh status'
    }

    "repos" {
        Invoke-WslBash -Distro $Distro -LoginShell -Script 'mkdir -p ~/repos && ls -la ~/repos'
    }

    "start" {
        Invoke-WslBash -Distro $Distro -LoginShell -Script '~/pi-swarm.sh start && ~/pi-swarm.sh status'
    }

    "attach" {
        & wsl -d $Distro -e bash -lc '~/pi-swarm.sh start'
    }

    "spawn" {
        if (-not $Repo -or -not $TaskId) {
            throw "spawn requires -Repo (WSL ext4 path like ~/repos/my-app) and -TaskId."
        }
        $effPurpose = if ($Purpose) { $Purpose } else { "Task $TaskId" }
        $qRepo = ConvertTo-BashSingleQuoted $Repo
        $qTask = ConvertTo-BashSingleQuoted $TaskId
        $qModel = ConvertTo-BashSingleQuoted $Model
        $qPurpose = ConvertTo-BashSingleQuoted $effPurpose

        $script = @"
set -euo pipefail
REPO=$qRepo
REPO="`${REPO/#\~/\$HOME}"
~/pi-swarm.sh spawn "`$REPO" $qTask $qModel $qPurpose
"@
        if ($Prompt) {
            $qPrompt = ConvertTo-BashSingleQuoted $Prompt
            $script += @"

WIN_NAME="agent-`$(echo $qTask | tr '[:upper:]' '[:lower:]' | sed -E 's/[^a-z0-9_-]+/-/g' | cut -c1-20)"
sleep 2
tmux send-keys -t "pi:`$WIN_NAME" -l $qPrompt
tmux send-keys -t "pi:`$WIN_NAME" Enter
echo "[OK] Sent initial prompt to tmux window pi:`$WIN_NAME"
"@
        }
        Invoke-WslBash -Distro $Distro -LoginShell -Script $script
    }

    "send" {
        if (-not $TaskId -or -not $Prompt) {
            throw "send requires -TaskId (or 'main') and -Prompt."
        }
        $qTask = ConvertTo-BashSingleQuoted $TaskId
        $qPrompt = ConvertTo-BashSingleQuoted $Prompt
        $script = @"
set -euo pipefail
TARGET=$qTask
if [ "`$TARGET" = "main" ] || [ "`$TARGET" = "ops" ]; then
  WIN_NAME="`$TARGET"
else
  WIN_NAME="agent-`$(echo "`$TARGET" | tr '[:upper:]' '[:lower:]' | sed -E 's/[^a-z0-9_-]+/-/g' | cut -c1-20)"
fi
tmux send-keys -t "pi:`$WIN_NAME" -l $qPrompt
tmux send-keys -t "pi:`$WIN_NAME" Enter
echo "[OK] Sent prompt to pi:`$WIN_NAME"
"@
        Invoke-WslBash -Distro $Distro -LoginShell -Script $script
    }

    "peek" {
        if (-not $TaskId) {
            throw "peek requires -TaskId (or 'main' / 'ops')."
        }
        $qTask = ConvertTo-BashSingleQuoted $TaskId
        $script = @"
set -euo pipefail
TARGET=$qTask
if [ "`$TARGET" = "main" ] || [ "`$TARGET" = "ops" ]; then
  WIN_NAME="`$TARGET"
else
  WIN_NAME="agent-`$(echo "`$TARGET" | tr '[:upper:]' '[:lower:]' | sed -E 's/[^a-z0-9_-]+/-/g' | cut -c1-20)"
fi
tmux capture-pane -t "pi:`$WIN_NAME" -p -S -$Lines
"@
        Invoke-WslBash -Distro $Distro -LoginShell -Script $script
    }

    "queue" {
        if (-not $Repo -or -not $TaskId) {
            throw "queue requires -Repo (WSL ext4 path like ~/repos/my-app) and -TaskId."
        }
        $effPurpose = if ($Purpose) { $Purpose } else { "Queued task $TaskId" }
        $payload = @{
            id      = $TaskId
            repo    = $Repo
            model   = $Model
            title   = $effPurpose
            purpose = $effPurpose
        } | ConvertTo-Json -Depth 5
        $b64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes(($payload -replace "`r`n", "`n") + "`n"))
        $safeId = ($TaskId.ToLower() -replace '[^a-z0-9._-]+', '-')
        $script = @"
set -euo pipefail
mkdir -p ~/pi-queue/queued
printf '%s' '$b64' | base64 -d > ~/pi-queue/queued/$safeId.json
echo "[OK] Queued ~/pi-queue/queued/$safeId.json"
~/pi-supervisor.sh once
"@
        Invoke-WslBash -Distro $Distro -LoginShell -Script $script
    }

    "logs" {
        $script = @"
ls -lt ~/pi-logs 2>/dev/null | head -n 15
echo "--- Latest supervisor log ---"
tail -n $Lines ~/pi-logs/supervisor.log 2>/dev/null || echo "(no supervisor log yet)"
"@
        Invoke-WslBash -Distro $Distro -LoginShell -Script $script
    }

    "stop" {
        if (-not $TaskId) { throw "stop requires -TaskId." }
        $qTask = ConvertTo-BashSingleQuoted $TaskId
        Invoke-WslBash -Distro $Distro -LoginShell -Script "~/pi-swarm.sh stop $qTask"
    }

    "cleanup" {
        if (-not $Repo -or -not $TaskId) { throw "cleanup requires -Repo and -TaskId." }
        $qRepo = ConvertTo-BashSingleQuoted $Repo
        $qTask = ConvertTo-BashSingleQuoted $TaskId
        Invoke-WslBash -Distro $Distro -LoginShell -Script "REPO=$qRepo; REPO=`"`${REPO/#\~/\$HOME}`"; ~/pi-swarm.sh cleanup `"`$REPO`" $qTask"
    }

    "kill-all" {
        Invoke-WslBash -Distro $Distro -LoginShell -Script '~/pi-swarm.sh kill-all'
    }
}
