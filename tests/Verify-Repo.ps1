#Requires -Version 5.1
<#
.SYNOPSIS
    Automated non-destructive verification suite for pi-legion-setup.
.DESCRIPTION
    1. Parses every .ps1 file with the PowerShell 5.1 AST parser (0 syntax errors).
    2. Validates every .json file parses cleanly and has NO UTF-8 BOM.
    3. Verifies every .sh file has LF-only line endings, NO UTF-8 BOM, and passes `bash -n` (when WSL Ubuntu is available).
    4. Verifies every .ts file has LF-only line endings and NO UTF-8 BOM.
    5. Validates YAML files (config/*.yaml, .github/workflows/*.yml) have NO UTF-8 BOM and no tab-indentation errors.
    6. Runs a secret + Tailscale CGNAT IP (100.64.0.0/10) scan across all tracked/candidate repo files.
    7. Runs Bun unit tests for extensions/local-templates/*.ts and plugins/pi-swarm-voice/src/swarm.test.ts.
    8. Optionally runs read-only host checks (01-check.ps1 + 05-verify.ps1 -NoOutputFile) when -IncludeHostChecks is passed.
.PARAMETER IncludeHostChecks
    Also run read-only 01-check.ps1 and 05-verify.ps1 -NoOutputFile against the live host.
#>
[CmdletBinding()]
param(
    [switch]$IncludeHostChecks
)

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

function Convert-ToWslMountPath([string]$WinPath) {
    $full = [System.IO.Path]::GetFullPath($WinPath)
    if ($full -match '^([A-Za-z]):\\(.*)$') {
        return "/mnt/" + $Matches[1].ToLowerInvariant() + "/" + ($Matches[2] -replace '\\', '/')
    }
    return $null
}

$excludedDirRegex = '\\\.git\\|\\\.idea\\|\\quarantine\\|\\node_modules\\|\\dist\\|\\data\\|\\backups\\|\\pi-legion-setup\\pi-legion-setup\\'

Write-StepHeader "Verify-Repo.ps1 — Automated Quality & Safety Suite"

# 1. PowerShell 5.1 AST Syntax Check
$psFiles = Get-ChildItem -Path $RepoRoot -Recurse -Filter "*.ps1" |
    Where-Object { $_.FullName -notmatch $excludedDirRegex }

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
    Where-Object { $_.FullName -notmatch $excludedDirRegex }
if ($PSVersionTable.PSEdition -eq 'Desktop') {
    $jsonParser = 'import json, pathlib, sys; json.loads(pathlib.Path(sys.argv[1]).read_bytes().decode(''utf-8''), parse_constant=int)'
    $jsonPython = Get-Command py.exe -ErrorAction SilentlyContinue
    $jsonPythonArgs = @()
    if ($jsonPython) {
        $jsonPythonArgs = @('-3')
    } else {
        $jsonPython = Get-Command python.exe -ErrorAction SilentlyContinue
    }
} else {
    $utf8 = New-Object System.Text.UTF8Encoding($false, $true)
}

foreach ($f in $jsonFiles) {
    $rel = $f.FullName.Substring($RepoRoot.Length).TrimStart('\')
    $hasBom = Test-FileHasBom -Path $f.FullName
    $validJson = $true
    $errMsg = ""
    try {
        if ($PSVersionTable.PSEdition -eq 'Desktop') {
            if (-not $jsonPython) { throw "Python 3 is required to verify JSON in Windows PowerShell 5.1." }
            & $jsonPython.Source @jsonPythonArgs -c $jsonParser $f.FullName 2>$null
            if ($LASTEXITCODE -ne 0) { throw "Invalid UTF-8 or JSON (Python exited with $LASTEXITCODE)." }
        } else {
            $bytes = [System.IO.File]::ReadAllBytes($f.FullName)
            $null = $utf8.GetCharCount($bytes)
            $stream = [System.IO.MemoryStream]::new($bytes)
            try {
                ([System.Text.Json.JsonDocument]::Parse($stream)).Dispose()
            } finally {
                $stream.Dispose()
            }
        }
    } catch {
        $validJson = $false
        $errMsg = $_.Exception.Message
    }
    Assert-Check -Name "JSON/NoBOM: $rel" `
        -Condition ($validJson -and -not $hasBom) `
        -PassDetail "Valid JSON, UTF-8 no BOM" `
        -FailDetail "valid=$validJson, hasBom=$hasBom $errMsg"
}

# 3. Bash Scripts LF-Only, No-BOM & bash -n Syntax Check
$shFiles = Get-ChildItem -Path $RepoRoot -Recurse -Filter "*.sh" |
    Where-Object { $_.FullName -notmatch $excludedDirRegex }

$wslDistro = $null
if (Get-Command wsl -ErrorAction SilentlyContinue) {
    $cand = Get-WslUbuntuName
    if ($cand -and (Test-WslUbuntuInitialized)) {
        $wslDistro = $cand
    }
}

foreach ($f in $shFiles) {
    $rel = $f.FullName.Substring($RepoRoot.Length).TrimStart('\')
    $hasBom = Test-FileHasBom -Path $f.FullName
    $rawBytes = [System.IO.File]::ReadAllBytes($f.FullName)
    $hasCR = $rawBytes -contains 0x0D
    Assert-Check -Name "Bash LF/NoBOM: $rel" `
        -Condition ((-not $hasBom) -and (-not $hasCR)) `
        -PassDetail "LF-only, UTF-8 no BOM" `
        -FailDetail "hasBom=$hasBom, hasCRLF=$hasCR"

    if ($wslDistro) {
        $wslPath = Convert-ToWslMountPath $f.FullName
        $bashOut = (& wsl -d $wslDistro -e bash -n $wslPath 2>&1) -join " "
        Assert-Check -Name "bash -n: $rel" `
            -Condition ($LASTEXITCODE -eq 0) `
            -PassDetail "bash -n OK" `
            -FailDetail "bash -n failed: $bashOut"
    }
}
if (-not $wslDistro -and $shFiles.Count -gt 0) {
    Write-CheckResult -Name "bash -n (WSL)" -Status "SKIP" -Detail "Initialized WSL Ubuntu distro not reachable in this shell"
}

# 4. TypeScript Files LF-Only & No-BOM Check
$tsFiles = Get-ChildItem -Path $RepoRoot -Recurse -Filter "*.ts" |
    Where-Object { $_.FullName -notmatch $excludedDirRegex }

foreach ($f in $tsFiles) {
    $rel = $f.FullName.Substring($RepoRoot.Length).TrimStart('\')
    $hasBom = Test-FileHasBom -Path $f.FullName
    $rawBytes = [System.IO.File]::ReadAllBytes($f.FullName)
    $hasCR = $rawBytes -contains 0x0D
    Assert-Check -Name "TS LF/NoBOM: $rel" `
        -Condition ((-not $hasBom) -and (-not $hasCR)) `
        -PassDetail "LF-only, UTF-8 no BOM" `
        -FailDetail "hasBom=$hasBom, hasCRLF=$hasCR"
}

# 5. YAML Hygiene Check (no BOM, no leading tabs)
$yamlFiles = Get-ChildItem -Path $RepoRoot -Recurse -File |
    Where-Object { ($_.Extension -in @(".yaml", ".yml")) -and ($_.FullName -notmatch $excludedDirRegex) }

foreach ($f in $yamlFiles) {
    $rel = $f.FullName.Substring($RepoRoot.Length).TrimStart('\')
    $hasBom = Test-FileHasBom -Path $f.FullName
    $lines = [System.IO.File]::ReadAllLines($f.FullName)
    $hasTabIndent = $false
    foreach ($ln in $lines) {
        if ($ln -match '^\t') { $hasTabIndent = $true; break }
    }
    Assert-Check -Name "YAML check: $rel" `
        -Condition ((-not $hasBom) -and (-not $hasTabIndent) -and ($lines.Count -gt 0)) `
        -PassDetail "UTF-8 no BOM, valid indentation" `
        -FailDetail "hasBom=$hasBom, hasTabIndent=$hasTabIndent, lines=$($lines.Count)"
}

# 6. Secret & Tailscale CGNAT IP Scan (100.64.0.0/10)
$secretPatterns = @(
    '-----BEGIN (RSA|OPENSSH|EC|DSA|PGP) PRIVATE KEY-----',
    'sk-[A-Za-z0-9]{20,}',
    'ghp_[A-Za-z0-9]{20,}',
    'AIza[0-9A-Za-z\-_]{35}',
    'AKIA[0-9A-Z]{16}',
    '\b100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}\b'
)
$allTextFiles = Get-ChildItem -Path $RepoRoot -Recurse -File |
    Where-Object {
        ($_.FullName -notmatch $excludedDirRegex) -and
        ($_.FullName -notmatch '\\logs\\') -and
        ($_.Name -ne 'output.txt') -and
        ($_.Name -notlike '*.mp4.b64')
    }

$selfPath = $MyInvocation.MyCommand.Path
$secretHits = @()
foreach ($pat in $secretPatterns) {
    $hits = @($allTextFiles | Select-String -Pattern $pat -ErrorAction SilentlyContinue |
        Where-Object {
            ($_.Path -ne $selfPath) -and
            ($_.Path -notmatch '\.github\\workflows\\ci\.yml$')
        })
    if ($hits.Count -gt 0) { $secretHits += $hits }
}
Assert-Check -Name "Secret & Tailscale IP scan" `
    -Condition ($secretHits.Count -eq 0) `
    -PassDetail ("0 secrets or Tailscale IPs found across {0} files" -f $allTextFiles.Count) `
    -FailDetail ("Found {0} potential leak(s): {1}" -f $secretHits.Count, (($secretHits | ForEach-Object { "$($_.Filename):$($_.LineNumber)" }) -join ", "))

# 7. Bun Unit Tests (Safety Extension Templates + Pi Swarm Voice Plugin)
$bunCmd = Get-Command bun -ErrorAction SilentlyContinue
$tsTestFile = Join-Path $RepoRoot "tests\safety-templates.test.ts"
if ($bunCmd -and (Test-Path $tsTestFile)) {
    & bun test $tsTestFile
    Assert-Check -Name "Safety TS unit tests" `
        -Condition ($LASTEXITCODE -eq 0) `
        -PassDetail "bun test passed" `
        -FailDetail "bun test failed with exit code $LASTEXITCODE"
} else {
    Write-CheckResult -Name "Safety TS unit tests" -Status "SKIP" -Detail "bun or test file not found"
}

$pluginDir = Join-Path $RepoRoot "plugins\pi-swarm-voice"
$pluginTest = Join-Path $pluginDir "src\swarm.test.ts"
if ($bunCmd -and (Test-Path $pluginTest)) {
    if (Test-Path (Join-Path $pluginDir "node_modules")) {
        Push-Location $pluginDir
        try {
            & bun test "src\swarm.test.ts"
            $pCode = $LASTEXITCODE
        } finally {
            Pop-Location
        }
        Assert-Check -Name "pi-swarm-voice unit tests" `
            -Condition ($pCode -eq 0) `
            -PassDetail "bun test plugins/pi-swarm-voice/src/swarm.test.ts passed" `
            -FailDetail "pi-swarm-voice tests failed with exit code $pCode"
    } else {
        Write-CheckResult -Name "pi-swarm-voice unit tests" -Status "SKIP" -Detail "Run 'bun install' in plugins/pi-swarm-voice (or scripts\06-install-voice-plugin.ps1)"
    }
}

# 8. Optional Live Host Read-Only Checks
if ($IncludeHostChecks) {
    & (Join-Path $RepoRoot "scripts\01-check.ps1")
    & (Join-Path $RepoRoot "scripts\05-verify.ps1") -NoOutputFile
    Assert-Check -Name "Live host checks (01 + 05)" `
        -Condition ($LASTEXITCODE -eq 0) `
        -PassDetail "Host diagnostics passed" `
        -FailDetail "05-verify.ps1 exited with $LASTEXITCODE"
}

Write-Host ""
if ($failures -eq 0) {
    Write-Host "ALL REPO VERIFICATION CHECKS PASSED (0 failures)." -ForegroundColor Green
    exit 0
} else {
    Write-Host ("REPO VERIFICATION FAILED ({0} failure(s))." -f $failures) -ForegroundColor Red
    exit 1
}
