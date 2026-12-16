#Requires -Version 5.1
<#
.SYNOPSIS
    Step 06: Syncs and builds plugins/pi-swarm-voice into the local Antigravity plugin
    directory (~/.gemini/config/plugins/pi-swarm-voice) while preserving data/state.json.
.DESCRIPTION
    Copies version-controlled source files from plugins/pi-swarm-voice/ into the target
    Antigravity plugin folder, resolves the local Bun executable path in mcp_config.json
    (UTF-8 no BOM, LF), runs `bun install` (if needed) + `bun run build`, and runs unit tests.
.PARAMETER TargetDir
    Destination plugin directory (default: %USERPROFILE%\.gemini\config\plugins\pi-swarm-voice).
.PARAMETER SkipBuild
    Copy files and update mcp_config.json without running bun install / build / test.
#>
[CmdletBinding()]
param(
    [string]$TargetDir = "",
    [switch]$SkipBuild
)

$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot  = Split-Path -Parent $ScriptDir
. (Join-Path $ScriptDir "lib\Common.ps1")

Refresh-SessionPath
Write-StepHeader "06-install-voice-plugin.ps1 — Sync & Build Pi Swarm Voice Plugin"

$SrcDir = Join-Path $RepoRoot "plugins\pi-swarm-voice"
if (-not (Test-Path $SrcDir)) {
    throw "Missing source plugin directory: $SrcDir"
}

if (-not $TargetDir) {
    $TargetDir = Join-Path $env:USERPROFILE ".gemini\config\plugins\pi-swarm-voice"
}
if (-not (Test-Path $TargetDir)) {
    New-Item -ItemType Directory -Path $TargetDir -Force | Out-Null
}

# Copy all version-controlled source files while preserving runtime data/state.json, node_modules/, backups/
$srcFiles = Get-ChildItem -Path $SrcDir -Recurse -File |
    Where-Object { $_.FullName -notmatch '\\(node_modules|data|backups|dist)\\' }

$copied = 0
foreach ($f in $srcFiles) {
    $rel = $f.FullName.Substring($SrcDir.Length).TrimStart('\')
    if ($rel -eq "mcp_config.json") { continue }
    $dstPath = Join-Path $TargetDir $rel
    $dstParent = Split-Path -Parent $dstPath
    if (-not (Test-Path $dstParent)) {
        New-Item -ItemType Directory -Path $dstParent -Force | Out-Null
    }
    $ext = $f.Extension.ToLowerInvariant()
    if ($ext -in @(".ts", ".json", ".md", ".svg", ".gitignore", ".lock")) {
        $text = [System.IO.File]::ReadAllText($f.FullName)
        Write-Utf8NoBom -Path $dstPath -Content $text -ForceLF
    } else {
        Copy-Item -Path $f.FullName -Destination $dstPath -Force
    }
    $copied++
}
Write-CheckResult -Name "Plugin files synced" -Status "PASS" -Detail ("Copied {0} file(s) to {1} (data/state.json preserved)" -f $copied, $TargetDir)

# Write installed mcp_config.json using resolved local Bun binary path (UTF-8 no BOM, LF)
$bunCmd = Get-Command bun -ErrorAction SilentlyContinue
$bunExec = if ($bunCmd) {
    $bunCmd.Source -replace '\\', '/'
} elseif (Test-Path (Join-Path $env:USERPROFILE ".bun\bin\bun.exe")) {
    (Join-Path $env:USERPROFILE ".bun\bin\bun.exe") -replace '\\', '/'
} else {
    "bun"
}

$mcpTemplate = [System.IO.File]::ReadAllText((Join-Path $SrcDir "mcp_config.json"))
$mcpObj = $mcpTemplate | ConvertFrom-Json
$mcpObj.mcpServers.'pi-swarm-voice'.command = $bunExec
$mcpOut = ($mcpObj | ConvertTo-Json -Depth 6) + "`n"
Write-Utf8NoBom -Path (Join-Path $TargetDir "mcp_config.json") -Content $mcpOut -ForceLF
Write-CheckResult -Name "Installed mcp_config.json" -Status "PASS" -Detail "command=$bunExec (UTF-8 no BOM)"

if ($SkipBuild) {
    Write-CheckResult -Name "Plugin build/test" -Status "SKIP" -Detail "-SkipBuild specified"
    exit 0
}

if (-not $bunCmd) {
    throw "Bun not found on PATH. Install Bun (https://bun.sh) and re-run 06-install-voice-plugin.ps1."
}

Push-Location $TargetDir
try {
    if (-not (Test-Path (Join-Path $TargetDir "node_modules"))) {
        Write-Host "Installing pi-swarm-voice dependencies via bun install..." -ForegroundColor Cyan
        & bun install --frozen-lockfile
        if ($LASTEXITCODE -ne 0) { throw "bun install failed with exit code $LASTEXITCODE" }
    }

    & bun run build
    if ($LASTEXITCODE -ne 0) { throw "bun run build failed with exit code $LASTEXITCODE" }
    Write-CheckResult -Name "Plugin bundle build" -Status "PASS" -Detail "dist/server.js & dist/app.html built"

    & bun test src/swarm.test.ts
    if ($LASTEXITCODE -ne 0) { throw "pi-swarm-voice tests failed with exit code $LASTEXITCODE" }
    Write-CheckResult -Name "Plugin unit tests" -Status "PASS" -Detail "bun test src/swarm.test.ts passed"
} finally {
    Pop-Location
}

exit 0
