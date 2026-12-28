#Requires -Version 5.1
<#
.SYNOPSIS
    Windows-to-WSL2 Pi Swarm Dispatcher (v2) for human users and Windows-side AI assistants.
.DESCRIPTION
    Lets any AI or human on Windows (Antigravity, Windows Pi, PyCharm AI, Muse) orchestrate
    the WSL2 tmux Pi Swarm (4-pane wall: lead / worker1 / worker2 / shell + ops) with safe
    PowerShell -> bash quoting, WSLENV forwarding, Swarm Task Mode (job-init / delegate /
    job-done / approve-merge), and background supervisor queuing.
.EXAMPLE
    .\scripts\swarm.ps1 status
    .\scripts\swarm.ps1 start
    .\scripts\swarm.ps1 dispatch ~/code/my-app task-01 "Implement feature X" -Plan "~/code/plan-task-01.json"
    .\scripts\swarm.ps1 job-init -Repo "~/code/my-app" -TaskId "task-01" -Mode free -Budget 0 -Plan "~/code/plan-task-01.json" -Purpose "Build CLI and unit tests"
    .\scripts\swarm.ps1 delegate -Role worker1 -Prompt "Build CLI and tests in wt1" -TaskId "task-01"
    .\scripts\swarm.ps1 job-done -TaskId "task-01" -Purpose "All tests pass; ready for Brian to merge"
    .\scripts\swarm.ps1 approve-merge -TaskId "task-01" -Cleanup
    .\scripts\swarm.ps1 send lead "Review worker1 diff and summarize"
    .\scripts\swarm.ps1 peek worker1 -Lines 80
    .\scripts\swarm.ps1 queue -Repo "~/code/my-app" -TaskId "fix-bug" -Purpose "Fix null check" -Prompt "Add null check and run pytest"
    .\scripts\swarm.ps1 attach
#>
[CmdletBinding()]
param(
    [Parameter(Position = 0)]
    [ValidateSet(
        "start", "status", "dispatch", "job-init", "delegate", "job-freeze", "job-revise", "job-done",
        "state", "tag-panes", "approve-merge", "spawn", "queue", "send",
        "peek", "logs", "attach", "stop", "cleanup", "kill-all", "repos"
    )]
    [string]$Action = "status",

    [Parameter(Position = 1)]
    [string]$Arg1 = "",
    [Parameter(Position = 2)]
    [string]$Arg2 = "",
    [Parameter(Position = 3)]
    [string]$Arg3 = "",
    [Parameter(Position = 4)]
    [string]$Arg4 = "",
    [Parameter(Position = 5)]
    [string]$Arg5 = "",

    [string]$Repo = "",
    [string]$TaskId = "",
    [string]$Role = "",
    [ValidateSet("hybrid", "free")]
    [string]$Mode = "hybrid",
    [double]$Budget = 0.50,
    [string]$Model = "",
    [ValidateSet("basalt", "ollama")]
    [string]$LocalProfile = "basalt",
    [switch]$Idempotent,
    [string]$Purpose = "",
    [string]$Prompt = "",
    [string[]]$AcceptanceCriteria = @(),
    [string]$Status = "",
    [string]$Cost = "",
    [switch]$Fresh,
    [switch]$Cleanup,
    [int]$Lines = 60,
    [string]$Distro = "",
    # Plan JSON file for the plan gate. For dispatch/job-init the path must be
    # visible inside WSL (e.g. ~/code/plan.json); for queue it is read on Windows.
    [string]$Plan = ""
)

$ErrorActionPreference = "Stop"
$LocalProfile = $LocalProfile.ToLowerInvariant()
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
. (Join-Path $ScriptDir "lib\Common.ps1")

if (-not $Distro) {
    $Distro = Get-WslUbuntuName
    if (-not $Distro) {
        throw "WSL Ubuntu distro not found. Run RUN-ALL.bat first."
    }
}

# Ensure User-scoped MOONSHOT_API_KEY and WSLENV propagate even if WSLENV was previously unset
$userKey = [Environment]::GetEnvironmentVariable("MOONSHOT_API_KEY", "User")
if ($userKey -and -not $env:MOONSHOT_API_KEY) {
    $env:MOONSHOT_API_KEY = $userKey
}
$userWslEnv = [Environment]::GetEnvironmentVariable("WSLENV", "User")
if ($userWslEnv -and -not $env:WSLENV) {
    $env:WSLENV = $userWslEnv
}
if (-not $env:WSLENV -or ($env:WSLENV -notmatch "MOONSHOT_API_KEY")) {
    $env:WSLENV = if ($env:WSLENV) { "$($env:WSLENV):MOONSHOT_API_KEY" } else { "MOONSHOT_API_KEY" }
}

function ConvertTo-BashSingleQuoted([string]$Text) {
    return "'" + ($Text -replace "'", "'""'""'") + "'"
}

function ConvertTo-SafeTaskId([string]$Raw, [int]$MaxLen = 40) {
    $cleaned = ($Raw.ToLowerInvariant() -replace '[^a-z0-9._-]+', '-').Trim('-')
    if ($cleaned.Length -gt $MaxLen) {
        $cleaned = $cleaned.Substring(0, $MaxLen).TrimEnd('-')
    }
    return $cleaned
}

$wallRoles = @("lead", "worker1", "worker2", "shell", "ops")

switch ($Action) {
    "status" {
        Invoke-WslBash -Distro $Distro -LoginShell -Script '~/pi-swarm.sh status'
    }

    "repos" {
        $script = @'
mkdir -p ~/code
echo "=== ~/code (canonical WSL ext4 workspace) ==="
ls -la ~/code
if [ -d ~/repos ]; then
  echo ""
  echo "=== ~/repos (legacy WSL ext4 workspace) ==="
  ls -la ~/repos
fi
'@
        Invoke-WslBash -Distro $Distro -LoginShell -Script $script
    }

    "start" {
        $effRepo = if ($Repo) { $Repo } elseif ($Arg1) { $Arg1 } else { "~/code" }
        $effTask = if ($TaskId) { $TaskId } elseif ($Arg2) { $Arg2 } else { "default" }
        $qRepo = ConvertTo-BashSingleQuoted $effRepo
        $qTask = ConvertTo-BashSingleQuoted $effTask
        $script = @"
set -euo pipefail
REPO=$qRepo
REPO="`${REPO/#\~/\$HOME}"
PI_LOCAL_PROFILE=$LocalProfile ~/pi-swarm.sh start "`$REPO" $qTask && ~/pi-swarm.sh status
"@
        Invoke-WslBash -Distro $Distro -LoginShell -Script $script
    }

    "tag-panes" {
        Invoke-WslBash -Distro $Distro -LoginShell -Script '~/pi-swarm.sh tag-panes'
    }

    "attach" {
        & wsl -d $Distro -e bash -lc '~/pi-swarm.sh attach || ~/pi-swarm.sh start'
    }

    "dispatch" {
        $effRepo    = if ($Repo) { $Repo } else { $Arg1 }
        $effTask    = if ($TaskId) { $TaskId } else { $Arg2 }
        $effPurpose = if ($Purpose) { $Purpose } elseif ($Prompt) { $Prompt } elseif ($Arg3) { $Arg3 } else { "Swarm task $effTask" }
        if (-not $effRepo -or -not $effTask) {
            throw "dispatch requires -Repo (e.g. ~/code/my-app) and -TaskId."
        }
        if (-not $Plan) {
            throw "dispatch requires -Plan <plan-json> (WSL-visible path) stating why, how, successCriteria, nonGoals, inputs, stopConditions and assumptions."
        }
        $qRepo    = ConvertTo-BashSingleQuoted $effRepo
        $qTask    = ConvertTo-BashSingleQuoted $effTask
        $qPurpose = ConvertTo-BashSingleQuoted $effPurpose
        $qPlan    = ConvertTo-BashSingleQuoted $Plan
        $script = @"
set -euo pipefail
REPO=$qRepo
REPO="`${REPO/#\~/\$HOME}"
PI_LOCAL_PROFILE=$LocalProfile ~/pi-swarm.sh dispatch --plan $qPlan "`$REPO" $qTask $qPurpose
"@
        Invoke-WslBash -Distro $Distro -LoginShell -Script $script
    }

    "job-init" {
        $effRepo    = if ($Repo) { $Repo } else { $Arg1 }
        $effTask    = if ($TaskId) { $TaskId } else { $Arg2 }
        $effMode    = if ($PSBoundParameters.ContainsKey("Mode")) { $Mode } elseif ($Arg3 -in @("free", "hybrid")) { $Arg3 } else { "free" }
        $effBudget  = if ($effMode -eq "free") { "0" } elseif ($PSBoundParameters.ContainsKey("Budget")) { [string]$Budget } elseif ($Arg4 -match '^\d+(\.\d+)?$') { $Arg4 } else { [string]$Budget }
        $effPurpose = if ($Purpose) { $Purpose } elseif ($Prompt) { $Prompt } elseif ($Arg5) { $Arg5 } else { "Swarm task $effTask" }
        if (-not $effRepo -or -not $effTask) {
            throw "job-init requires -Repo (e.g. ~/code/my-app) and -TaskId."
        }
        if (-not $Plan) {
            throw "job-init requires -Plan <plan-json> (WSL-visible path) stating why, how, successCriteria, nonGoals, inputs, stopConditions and assumptions."
        }
        $qRepo    = ConvertTo-BashSingleQuoted $effRepo
        $qTask    = ConvertTo-BashSingleQuoted $effTask
        $qMode    = ConvertTo-BashSingleQuoted $effMode
        $qBudget  = ConvertTo-BashSingleQuoted $effBudget
        $qPurpose = ConvertTo-BashSingleQuoted $effPurpose
        $qPlan    = ConvertTo-BashSingleQuoted $Plan
        $freshArg = if ($Fresh) { "--fresh " } else { "" }
        $script = @"
set -euo pipefail
REPO=$qRepo
REPO="`${REPO/#\~/\$HOME}"
PI_LOCAL_PROFILE=$LocalProfile ~/pi-swarm.sh job-init ${freshArg}--plan $qPlan "`$REPO" $qTask $qMode $qBudget $qPurpose
"@
        Invoke-WslBash -Distro $Distro -LoginShell -Script $script
    }

    "delegate" {
        $effRole = if ($Role) { $Role } else { $Arg1 }
        $effMsg  = if ($Prompt) { $Prompt } elseif ($Purpose) { $Purpose } else { $Arg2 }
        $effTask = if ($TaskId) { $TaskId } else { $Arg3 }
        if (-not $effRole -or -not $effMsg) {
            throw "delegate requires -Role (lead|worker1|worker2|shell) and -Prompt (JSON argv for shell)."
        }
        $qRole = ConvertTo-BashSingleQuoted $effRole
        $qMsg  = ConvertTo-BashSingleQuoted $effMsg
        if ($effTask) {
            $qTask = ConvertTo-BashSingleQuoted $effTask
            Invoke-WslBash -Distro $Distro -LoginShell -Script "~/pi-swarm.sh delegate $qRole $qMsg $qTask"
        } else {
            Invoke-WslBash -Distro $Distro -LoginShell -Script "~/pi-swarm.sh delegate $qRole $qMsg"
        }
    }

    { $_ -in "job-freeze", "job-revise" } {
        $effTask = if ($TaskId) { $TaskId } else { $Arg1 }
        $qTask = ConvertTo-BashSingleQuoted $effTask
        Invoke-WslBash -Distro $Distro -LoginShell -Script "~/pi-swarm.sh $Action $qTask"
    }

    "job-done" {
        $effTask = if ($TaskId) { $TaskId } else { $Arg1 }
        $effRec  = if ($Purpose) { $Purpose } elseif ($Prompt) { $Prompt } elseif ($Arg2) { $Arg2 } else { "Ready for Brian to review and approve merge." }
        $qRec = ConvertTo-BashSingleQuoted $effRec
        if ($effTask) {
            $qTask = ConvertTo-BashSingleQuoted $effTask
            Invoke-WslBash -Distro $Distro -LoginShell -Script "~/pi-swarm.sh job-done $qTask $qRec"
        } else {
            Invoke-WslBash -Distro $Distro -LoginShell -Script "~/pi-swarm.sh job-done '' $qRec"
        }
    }

    "approve-merge" {
        $effTask = if ($TaskId) { $TaskId } else { $Arg1 }
        $cleanupArg = if ($Cleanup) { " --cleanup" } else { "" }
        $cmdLine = if ($effTask) {
            $qTask = ConvertTo-BashSingleQuoted $effTask
            "~/pi-swarm.sh approve-merge $qTask$cleanupArg"
        } else {
            "~/pi-swarm.sh approve-merge$cleanupArg"
        }
        # Interactive TTY attachment is mandatory for human [y/N] merge confirmation
        & wsl -d $Distro -e bash -lc $cmdLine
    }

    "state" {
        $effTask   = if ($TaskId) { $TaskId } else { $Arg1 }
        $effStatus = if ($Status) { $Status } else { $Arg2 }
        $effCost   = if ($Cost) { $Cost } else { $Arg3 }
        $parts = @("~/pi-swarm.sh state")
        if ($effTask)   { $parts += (ConvertTo-BashSingleQuoted $effTask) }
        if ($effStatus) { $parts += (ConvertTo-BashSingleQuoted $effStatus) }
        if ($effCost)   { $parts += (ConvertTo-BashSingleQuoted $effCost) }
        Invoke-WslBash -Distro $Distro -LoginShell -Script ($parts -join " ")
    }

    "spawn" {
        $effRepo    = if ($Repo) { $Repo } else { $Arg1 }
        $effTask    = if ($TaskId) { $TaskId } else { $Arg2 }
        $effModel   = if ($PSBoundParameters.ContainsKey("Model")) { $Model } elseif ($Arg3) { $Arg3 } else { $Model }
        $effPurpose = if ($Purpose) { $Purpose } elseif ($Arg4) { $Arg4 } else { "Task $effTask" }
        if (-not $effRepo -or -not $effTask) {
            throw "spawn requires -Repo (WSL ext4 path like ~/code/my-app) and -TaskId."
        }
        $qRepo    = ConvertTo-BashSingleQuoted $effRepo
        $qTask    = ConvertTo-BashSingleQuoted $effTask
        $qModel   = ConvertTo-BashSingleQuoted $effModel
        $qPurpose = ConvertTo-BashSingleQuoted $effPurpose

        $script = @"
set -euo pipefail
REPO=$qRepo
REPO="`${REPO/#\~/\$HOME}"
PI_LOCAL_PROFILE=$LocalProfile ~/pi-swarm.sh spawn "`$REPO" $qTask $qModel $qPurpose
"@
        if ($Prompt) {
            $winSlug = ConvertTo-SafeTaskId -Raw $effTask -MaxLen 20
            $qPrompt = ConvertTo-BashSingleQuoted $Prompt
            $script += @"

WIN_NAME="agent-$winSlug"
sleep 2
tmux send-keys -t "pi:`$WIN_NAME" -l $qPrompt
tmux send-keys -t "pi:`$WIN_NAME" Enter
echo "[OK] Sent initial prompt to tmux window pi:`$WIN_NAME"
"@
        }
        Invoke-WslBash -Distro $Distro -LoginShell -Script $script
    }

    "send" {
        $effTarget = if ($Role) { $Role } elseif ($TaskId) { $TaskId } else { $Arg1 }
        $effPrompt = if ($Prompt) { $Prompt } else { $Arg2 }
        if (-not $effTarget -or -not $effPrompt) {
            throw "send requires -Role/-TaskId (lead|worker1|worker2|shell|ops or agent task ID) and -Prompt."
        }
        $normTarget = $effTarget.ToLowerInvariant()
        if ($normTarget -eq "main") { $normTarget = "lead" }
        $qPrompt = ConvertTo-BashSingleQuoted $effPrompt

        if ($wallRoles -contains $normTarget) {
            $qRole = ConvertTo-BashSingleQuoted $normTarget
            Invoke-WslBash -Distro $Distro -LoginShell -Script "~/pi-swarm.sh send $qRole $qPrompt"
        } else {
            $winSlug = ConvertTo-SafeTaskId -Raw $effTarget -MaxLen 20
            $script = @"
set -euo pipefail
WIN_NAME="agent-$winSlug"
tmux send-keys -t "pi:`$WIN_NAME" -l $qPrompt
tmux send-keys -t "pi:`$WIN_NAME" Enter
echo "[OK] Sent prompt to pi:`$WIN_NAME"
"@
            Invoke-WslBash -Distro $Distro -LoginShell -Script $script
        }
    }

    "peek" {
        $effTarget = if ($Role) { $Role } elseif ($TaskId) { $TaskId } else { $Arg1 }
        $effLines  = if ($PSBoundParameters.ContainsKey("Lines")) { $Lines } elseif ($Arg2 -match '^\d+$') { [int]$Arg2 } else { $Lines }
        if (-not $effTarget) {
            throw "peek requires -Role/-TaskId (lead|worker1|worker2|shell|ops or agent task ID)."
        }
        $normTarget = $effTarget.ToLowerInvariant()
        if ($normTarget -eq "main") { $normTarget = "lead" }

        if ($wallRoles -contains $normTarget) {
            $qRole = ConvertTo-BashSingleQuoted $normTarget
            Invoke-WslBash -Distro $Distro -LoginShell -Script "~/pi-swarm.sh peek $qRole $effLines"
        } else {
            $winSlug = ConvertTo-SafeTaskId -Raw $effTarget -MaxLen 20
            Invoke-WslBash -Distro $Distro -LoginShell -Script "tmux capture-pane -t 'pi:agent-$winSlug' -p -S -$effLines"
        }
    }

    "queue" {
        $effRepo = if ($Repo) { $Repo } else { $Arg1 }
        $effTask = if ($TaskId) { $TaskId } else { $Arg2 }
        if (-not $effRepo -or -not $effTask) {
            throw "queue requires -Repo (WSL ext4 path like ~/code/my-app) and -TaskId."
        }
        $effPurpose = if ($Purpose) { $Purpose } else { "Queued task $effTask" }
        $effPrompt  = if ($Prompt) { $Prompt } else { $effPurpose }
        if ($Model) {
            throw "queue requires -LocalProfile basalt or ollama, not -Model."
        }
        if (-not $Plan) {
            throw "queue requires -Plan <plan-json> (Windows path) stating why, how, successCriteria, nonGoals, inputs, stopConditions and assumptions."
        }
        $planObj = Get-Content -LiteralPath $Plan -Raw -Encoding UTF8 | ConvertFrom-Json
        $payloadObj = [ordered]@{
            id                 = $effTask
            repo               = $effRepo
            localProfile       = $LocalProfile
            idempotent         = [bool]$Idempotent
            title              = $effPurpose
            purpose            = $effPurpose
            prompt             = $effPrompt
            budgetCapUsd       = 0.0
            acceptanceCriteria = @($AcceptanceCriteria)
            createdAt          = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")
        }
        $payloadObj.plan = $planObj
        $payload = $payloadObj | ConvertTo-Json -Depth 5
        $b64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes(($payload -replace "`r`n", "`n") + "`n"))
        $script = @"
set -euo pipefail
printf '%s' '$b64' | base64 -d | ~/pi-supervisor.sh submit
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
        $effTask = if ($TaskId) { $TaskId } else { $Arg1 }
        if (-not $effTask) { throw "stop requires -TaskId." }
        $qTask = ConvertTo-BashSingleQuoted $effTask
        Invoke-WslBash -Distro $Distro -LoginShell -Script "~/pi-swarm.sh stop $qTask"
    }

    "cleanup" {
        $effRepo = if ($Repo) { $Repo } else { $Arg1 }
        $effTask = if ($TaskId) { $TaskId } else { $Arg2 }
        if (-not $effRepo -or -not $effTask) { throw "cleanup requires -Repo and -TaskId." }
        $qRepo = ConvertTo-BashSingleQuoted $effRepo
        $qTask = ConvertTo-BashSingleQuoted $effTask
        Invoke-WslBash -Distro $Distro -LoginShell -Script "REPO=$qRepo; REPO=`"`${REPO/#\~/\$HOME}`"; ~/pi-swarm.sh cleanup `"`$REPO`" $qTask"
    }

    "kill-all" {
        Invoke-WslBash -Distro $Distro -LoginShell -Script '~/pi-swarm.sh kill-all'
    }
}
$rc = $LASTEXITCODE
exit $rc
