#Requires -Version 5.1
<#
.SYNOPSIS
    Publishes docs/wiki/*.md cleanly to the GitHub Wiki repository (sumoward/pi-legion-setup.wiki.git).
.DESCRIPTION
    Clones the GitHub Wiki repository into a temporary folder, syncs every Markdown file from
    docs/wiki/*.md (normalized to LF, UTF-8 without BOM), removes deleted wiki pages if -Prune
    is passed, shows git status/diff, and pushes to GitHub unless -DryRun is specified.
.PARAMETER WikiUrl
    Git URL of the GitHub Wiki repo (default: https://github.com/sumoward/pi-legion-setup.wiki.git).
.PARAMETER CommitMessage
    Commit message for the wiki update.
.PARAMETER DryRun
    Clone and stage changes into the temp folder and print git diff --stat without pushing.
.PARAMETER Prune
    Delete .md files in the Wiki repo that no longer exist in docs/wiki/.
#>
[CmdletBinding()]
param(
    [string]$WikiUrl = "https://github.com/sumoward/pi-legion-setup.wiki.git",
    [string]$CommitMessage = "docs(wiki): sync docs/wiki from main repo",
    [switch]$DryRun,
    [switch]$Prune
)

$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot  = Split-Path -Parent $ScriptDir
. (Join-Path $ScriptDir "lib\Common.ps1")

Write-StepHeader "sync-wiki.ps1 — Publish docs/wiki/*.md to GitHub Wiki"

$WikiSrcDir = Join-Path $RepoRoot "docs\wiki"
if (-not (Test-Path $WikiSrcDir)) {
    throw "Missing wiki source directory: $WikiSrcDir"
}

$srcPages = @(Get-ChildItem -Path $WikiSrcDir -Filter "*.md" -File)
if ($srcPages.Count -eq 0) {
    throw "No .md files found in $WikiSrcDir"
}

# Safety guard: refuse to sync if any Tailscale IP or secret matches docs/wiki/*.md
$leakPatterns = @(
    '-----BEGIN (RSA|OPENSSH|EC|DSA|PGP) PRIVATE KEY-----',
    'sk-[A-Za-z0-9]{20,}',
    'ghp_[A-Za-z0-9]{20,}',
    '\b100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}\b'
)
foreach ($pat in $leakPatterns) {
    $hits = @($srcPages | Select-String -Pattern $pat -ErrorAction SilentlyContinue)
    if ($hits.Count -gt 0) {
        throw ("Refusing wiki sync: potential secret or Tailscale IP found in {0}:{1}" -f $hits[0].Filename, $hits[0].LineNumber)
    }
}
Write-CheckResult -Name "Wiki leak scan" -Status "PASS" -Detail ("0 secrets/Tailscale IPs across {0} page(s)" -f $srcPages.Count)

$tempDir = Join-Path ([System.IO.Path]::GetTempPath()) ("pi-legion-wiki-" + [Guid]::NewGuid().ToString("N").Substring(0, 8))
try {
    Write-Host "Cloning $WikiUrl -> $tempDir ..." -ForegroundColor Cyan
    & git clone $WikiUrl $tempDir
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to clone $WikiUrl (verify git credentials and that Wiki is enabled on GitHub)."
    }

    $srcNames = @($srcPages | ForEach-Object { $_.Name })
    foreach ($p in $srcPages) {
        # Pictures live in docs/assets, outside the wiki, so point the wiki at the copies on main.
        $text = [System.IO.File]::ReadAllText($p.FullName).Replace('](../assets/', '](https://raw.githubusercontent.com/sumoward/pi-legion-setup/main/docs/assets/')
        Write-Utf8NoBom -Path (Join-Path $tempDir $p.Name) -Content $text -ForceLF
    }

    if ($Prune) {
        $existing = @(Get-ChildItem -Path $tempDir -Filter "*.md" -File)
        foreach ($e in $existing) {
            if ($srcNames -notcontains $e.Name) {
                Remove-Item -Path $e.FullName -Force
                Write-CheckResult -Name "Pruned wiki page" -Status "INFO" -Detail $e.Name
            }
        }
    }

    Push-Location $tempDir
    try {
        & git add -A
        $status = (& git status --porcelain)
        if (-not $status) {
            Write-CheckResult -Name "Wiki sync" -Status "PASS" -Detail "GitHub Wiki is already up to date (0 changes)."
            exit 0
        }

        Write-Host ""
        Write-Host "--- Pending Wiki Changes ---" -ForegroundColor Yellow
        & git status --short
        & git diff --cached --stat

        if ($DryRun) {
            Write-CheckResult -Name "Wiki sync (DryRun)" -Status "PASS" -Detail "Dry run complete; nothing pushed."
            exit 0
        }

        & git commit -m $CommitMessage
        if ($LASTEXITCODE -ne 0) { throw "git commit failed in wiki clone." }

        & git push origin HEAD
        if ($LASTEXITCODE -ne 0) { throw "git push failed for $WikiUrl." }

        Write-CheckResult -Name "Wiki sync" -Status "PASS" -Detail ("Published {0} page(s) to GitHub Wiki." -f $srcPages.Count)
    } finally {
        Pop-Location
    }
} finally {
    if (Test-Path $tempDir) {
        Remove-Item -Path $tempDir -Recurse -Force -ErrorAction SilentlyContinue
    }
}

exit 0
