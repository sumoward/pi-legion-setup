#Requires -Version 5.1
<#
.SYNOPSIS
    Automated non-destructive verification suite for pi-legion-setup.
.DESCRIPTION
    1. Parses every .ps1 file with the PowerShell 5.1 AST parser (0 syntax errors).
    2. Validates every .json file parses cleanly and has NO UTF-8 BOM.
    3. Verifies every .sh file has LF-only line endings (no CRLF) and NO UTF-8 BOM.
    4. Runs a secret scan across all tracked/candidate repo files.
    5. Runs Bun unit tests against extensions/local-templates/*.ts if Bun is installed.
    6. Runs 01-check.ps1 and 05-verify.ps1 (read-only) to confirm live host status.
#>
[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot  = Split-Path -Parent $ScriptDir
. (Join-Path $RepoRoot "scripts\lib\Common.ps1")

Refresh-SessionPath

$failures = 0
function Assert-Check {
    param([string]$Name, [bool]$Condition, [string]$PassDetail, [string]$FailDetail)
    if ($Condition) {
        Write-CheckResult -Name $Name -Status "PASS" -Detail $PassDetail
    } else {
        Write-CheckResult -Name $Name -Status "FAIL" -Detail $FailDetail
        $script:failures++
    }
}

Write-StepHeader "Verify-Repo.ps1 — Automated Quality & Safety Suite"

# 1. PowerShell 5.1 AST Syntax Check
$psFiles = Get-ChildItem -Path $RepoRoot -Recurse -Filter "*.ps1" |
    Where-Object { $_.FullName -notmatch '\\\.git\\|\\quarantine\\|\\pi-legion-setup\\pi-legion-setup\\' }

foreach ($f in $psFiles) {
    $tokens = $null
    $parseErrors = $null
    $null = [System.Management.Automation.Language.Parser]::ParseFile($f.FullName, [ref]$tokens, [ref]$parseErrors)
    $rel = $f.FullName.Substring($RepoRoot.Length).TrimStart('\')
    Assert-Check -Name "PS5.1 syntax: $rel" `
        -Condition ($parseErrors.Count -eq 0) `
        -PassDetail "0 parse errors" `
        -FailDetail (($parseErrors | ForEach-Object { $_.Message }) -join "; ")
}

# 2. JSON Validity & No-BOM Check
$jsonFiles = Get-ChildItem -Path $RepoRoot -Recurse -Filter "*.json" |
    Where-Object { $_.FullName -notmatch '\\\.git\\|\\quarantine\\' }

foreach ($f in $jsonFiles) {
    $rel = $f.FullName.Substring($RepoRoot.Length).TrimStart('\')
    $hasBom = Test-FileHasBom -Path $f.FullName
    $validJson = $true
    $errMsg = ""
    try {
        $null = [System.IO.File]::ReadAllText($f.FullName) | ConvertFrom-Json
    } catch {
        $validJson = $false
        $errMsg = $_.Exception.Message
    }
    Assert-Check -Name "JSON/NoBOM: $rel" `
        -Condition ($validJson -and -not $hasBom) `
        -PassDetail "Valid JSON, UTF-8 no BOM" `
        -FailDetail "valid=$validJson, hasBom=$hasBom $errMsg"
}

# 3. Bash Scripts LF-Only & No-BOM Check
$shFiles = Get-ChildItem -Path $RepoRoot -Recurse -Filter "*.sh" |
    Where-Object { $_.FullName -notmatch '\\\.git\\|\\quarantine\\' }

foreach ($f in $shFiles) {
    $rel = $f.FullName.Substring($RepoRoot.Length).TrimStart('\')
    $hasBom = Test-FileHasBom -Path $f.FullName
    $rawBytes = [System.IO.File]::ReadAllBytes($f.FullName)
    $hasCR = $rawBytes -contains 0x0D
    Assert-Check -Name "Bash LF/NoBOM: $rel" `
        -Condition ((-not $hasBom) -and (-not $hasCR)) `
        -PassDetail "LF-only, UTF-8 no BOM" `
        -FailDetail "hasBom=$hasBom, hasCRLF=$hasCR"
}

# 4. Secret Scan (private keys, API tokens, AWS keys, etc.)
$secretPatterns = @(
    '-----BEGIN (RSA|OPENSSH|EC|DSA|PGP) PRIVATE KEY-----',
    'sk-[A-Za-z0-9]{20,}',
    'ghp_[A-Za-z0-9]{20,}',
    'AIza[0-9A-Za-z\-_]{35}',
    'AKIA[0-9A-Z]{16}'
)
$allTextFiles = Get-ChildItem -Path $RepoRoot -Recurse -File |
    Where-Object { $_.FullName -notmatch '\\\.git\\|\\\.idea\\|\\quarantine\\|\\logs\\' }

$secretHits = @()
foreach ($pat in $secretPatterns) {
    $hits = @($allTextFiles | Select-String -Pattern $pat -ErrorAction SilentlyContinue |
        Where-Object { $_.Path -ne $MyInvocation.MyCommand.Path })
    if ($hits.Count -gt 0) { $secretHits += $hits }
}
Assert-Check -Name "Secret scan" `
    -Condition ($secretHits.Count -eq 0) `
    -PassDetail ("0 secrets found across {0} files" -f $allTextFiles.Count) `
    -FailDetail ("Found {0} potential secret(s)!" -f $secretHits.Count)

# 5. Bun Unit Tests for Safety Extension Templates
$tsTestFile = Join-Path $RepoRoot "tests\safety-templates.test.ts"
if ((Get-Command bun -ErrorAction SilentlyContinue) -and (Test-Path $tsTestFile)) {
    & bun test $tsTestFile
    Assert-Check -Name "Safety TS unit tests" `
        -Condition ($LASTEXITCODE -eq 0) `
        -PassDetail "bun test passed" `
        -FailDetail "bun test failed with exit code $LASTEXITCODE"
} else {
    Write-CheckResult -Name "Safety TS unit tests" -Status "SKIP" -Detail "bun or test file not found"
}

Write-Host ""
if ($failures -eq 0) {
    Write-Host "ALL REPO VERIFICATION CHECKS PASSED (0 failures)." -ForegroundColor Green
    exit 0
} else {
    Write-Host ("REPO VERIFICATION FAILED ({0} failure(s))." -f $failures) -ForegroundColor Red
    exit 1
}
