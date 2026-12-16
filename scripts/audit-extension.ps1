#Requires -Version 5.1
<#
.SYNOPSIS
    Safely clones a candidate Pi extension repo into quarantine/ and runs a static
    security scan WITHOUT installing or executing any code.
.EXAMPLE
    .\scripts\audit-extension.ps1 -RepoUrl "https://github.com/disler/pi-vs-claude-code"
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$RepoUrl,
    [string]$Ref = ""
)

$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot  = Split-Path -Parent $ScriptDir
. (Join-Path $ScriptDir "lib\Common.ps1")

Write-StepHeader "Extension Static Security Audit (Quarantine Only)"

$safeName = ($RepoUrl -replace '^https?://', '' -replace '[^a-zA-Z0-9._-]', '_').Trim('_')
$quarantineRoot = Join-Path $RepoRoot "quarantine"
$targetDir = Join-Path $quarantineRoot $safeName

if (-not (Test-Path $quarantineRoot)) {
    New-Item -ItemType Directory -Path $quarantineRoot -Force | Out-Null
}

if (Test-Path $targetDir) {
    Write-Host "Updating existing quarantine clone at $targetDir..." -ForegroundColor Cyan
    & git -C $targetDir fetch --depth 1 origin
} else {
    Write-Host "Cloning $RepoUrl into quarantine (no checkout hooks, depth 1)..." -ForegroundColor Cyan
    & git clone --depth 1 -c core.hooksPath=/dev/null $RepoUrl $targetDir
}

if ($Ref) {
    & git -C $targetDir checkout $Ref
}

$commitSha = (& git -C $targetDir rev-parse HEAD).Trim()
Write-CheckResult -Name "Pinned Commit SHA" -Status "INFO" -Detail $commitSha

$riskPatterns = @(
    @{ Label = "Dynamic eval/Function";  Regex = '\b(eval|new\s+Function)\s*\(' },
    @{ Label = "Shell execution";        Regex = '\b(child_process|execSync|spawnSync|Bun\.spawn)\b' },
    @{ Label = "Outbound network";       Regex = '\b(fetch|axios|http\.request|https\.request|WebSocket)\b' },
    @{ Label = "Secret/env access";      Regex = '(process\.env|auth\.json|\.ssh|id_ed25519|id_rsa|\.env)' },
    @{ Label = "Install lifecycle hook"; Regex = '"(preinstall|install|postinstall)"\s*:' },
    @{ Label = "Remote pipe-to-shell";   Regex = '(curl|wget)[^|\n]+\|\s*(ba)?sh' }
)

$files = Get-ChildItem -Path $targetDir -Recurse -File -Include *.ts,*.js,*.mjs,*.cjs,*.json,*.sh,*.ps1 |
    Where-Object { $_.FullName -notmatch '\\\.git\\|\\node_modules\\' }

Write-Host ""
Write-Host ("Scanning {0} source files (read-only)..." -f $files.Count) -ForegroundColor Cyan

$totalHits = 0
foreach ($rp in $riskPatterns) {
    $hits = @($files | Select-String -Pattern $rp.Regex -ErrorAction SilentlyContinue)
    if ($hits.Count -gt 0) {
        $totalHits += $hits.Count
        Write-CheckResult -Name $rp.Label -Status "WARN" -Detail ("{0} match(es) — inspect manually:" -f $hits.Count)
        foreach ($h in ($hits | Select-Object -First 8)) {
            $rel = $h.Path.Substring($targetDir.Length).TrimStart('\')
            Write-Host ("    {0}:{1}  {2}" -f $rel, $h.LineNumber, $h.Line.Trim()) -ForegroundColor DarkYellow
        }
        if ($hits.Count -gt 8) {
            Write-Host ("    ... and {0} more" -f ($hits.Count - 8)) -ForegroundColor DarkGray
        }
    } else {
        Write-CheckResult -Name $rp.Label -Status "PASS" -Detail "0 matches"
    }
}

Write-Host ""
Write-Host "Quarantine path: $targetDir" -ForegroundColor Cyan
Write-Host "NOTHING was installed or executed. Review every flagged line before copying to ~/.pi/agent/extensions/." -ForegroundColor Yellow
exit 0
