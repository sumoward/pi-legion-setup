#Requires -Version 5.1
<#
.SYNOPSIS
    Shared helper functions for pi-legion-setup scripts (Windows PowerShell 5.1 compatible).
.DESCRIPTION
    Provides UTF-8 (no BOM) file writing, LF-safe bash script writing, PATH refresh,
    admin detection, and WSL Ubuntu state checks.
#>

Set-StrictMode -Version Latest

function Write-StepHeader {
    param([Parameter(Mandatory = $true)][string]$Title)
    Write-Host ""
    Write-Host ("=" * 70) -ForegroundColor Cyan
    Write-Host "  $Title" -ForegroundColor Cyan
    Write-Host ("=" * 70) -ForegroundColor Cyan
}

function Write-CheckResult {
    param(
        [Parameter(Mandatory = $true)][string]$Name,
        [Parameter(Mandatory = $true)][ValidateSet("PASS", "WARN", "FAIL", "INFO", "SKIP")][string]$Status,
        [string]$Detail = ""
    )
    $color = switch ($Status) {
        "PASS" { "Green" }
        "WARN" { "Yellow" }
        "FAIL" { "Red" }
        "SKIP" { "DarkGray" }
        default { "White" }
    }
    $pad = $Name.PadRight(32)
    Write-Host ("[{0}] {1} {2}" -f $Status.PadRight(4), $pad, $Detail) -ForegroundColor $color
}

function Refresh-SessionPath {
    <#
    .SYNOPSIS
        Rebuilds $env:Path from Machine + User registry entries so newly installed
        tools (Node, npm, Pi, Ollama, Tailscale, gh) are visible in the current shell.
    #>
    $machinePath = [Environment]::GetEnvironmentVariable("Path", "Machine")
    $userPath    = [Environment]::GetEnvironmentVariable("Path", "User")
    $parts = @()
    if ($machinePath) { $parts += ($machinePath -split ';') }
    if ($userPath)    { $parts += ($userPath -split ';') }

    # Ensure common user tool locations are included if they exist
    $extraCandidates = @(
        "$env:APPDATA\npm",
        "$env:LOCALAPPDATA\Programs\Ollama",
        "$env:ProgramFiles\nodejs",
        "$env:ProgramFiles\Tailscale",
        "$env:ProgramFiles\GitHub CLI",
        "$env:USERPROFILE\.bun\bin"
    )
    foreach ($dir in $extraCandidates) {
        if ((Test-Path $dir) -and ($parts -notcontains $dir)) {
            $parts += $dir
        }
    }

    $seen = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)
    $clean = @()
    foreach ($p in $parts) {
        $trimmed = $p.Trim()
        if ($trimmed -and $seen.Add($trimmed)) {
            $clean += $trimmed
        }
    }
    $env:Path = ($clean -join ';')
}

function Test-IsAdmin {
    $identity  = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Write-Utf8NoBom {
    <#
    .SYNOPSIS
        Writes a file in UTF-8 WITHOUT a Byte Order Mark (BOM).
        PowerShell 5.1 Set-Content -Encoding utf8 writes a BOM which breaks JSON/bash parsers.
    #>
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$Content,
        [switch]$ForceLF
    )
    $parent = Split-Path -Parent $Path
    if ($parent -and -not (Test-Path $parent)) {
        New-Item -ItemType Directory -Path $parent -Force | Out-Null
    }
    $text = $Content
    if ($ForceLF) {
        $text = $text -replace "`r`n", "`n"
    }
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($Path, $text, $utf8NoBom)
}

function Test-FileHasBom {
    param([Parameter(Mandatory = $true)][string]$Path)
    if (-not (Test-Path $Path)) { return $false }
    $bytes = [System.IO.File]::ReadAllBytes($Path)
    if ($bytes.Length -lt 3) { return $false }
    return ($bytes[0] -eq 0xEF -and $bytes[1] -eq 0xBB -and $bytes[2] -eq 0xBF)
}

function Get-WslDistros {
    <#
    .SYNOPSIS
        Returns an array of installed WSL distro names (strips UTF-16 null bytes from wsl.exe output).
    #>
    if (-not (Get-Command wsl -ErrorAction SilentlyContinue)) {
        return @()
    }
    $raw = & wsl --list --quiet 2>$null
    if ($LASTEXITCODE -ne 0 -or -not $raw) {
        return @()
    }
    $names = @()
    foreach ($line in $raw) {
        $clean = ($line -replace "`0", "").Trim()
        if ($clean) { $names += $clean }
    }
    return $names
}

function Test-WslUbuntuInstalled {
    $distros = @(Get-WslDistros)
    foreach ($d in $distros) {
        if ($d -match '^Ubuntu') { return $true }
    }
    return $false
}

function Get-WslUbuntuName {
    $distros = @(Get-WslDistros)
    foreach ($d in $distros) {
        if ($d -eq 'Ubuntu') { return 'Ubuntu' }
    }
    foreach ($d in $distros) {
        if ($d -match '^Ubuntu') { return $d }
    }
    return $null
}

function Test-WslUbuntuInitialized {
    <#
    .SYNOPSIS
        Returns $true only if Ubuntu is installed AND has completed first-launch Linux user setup.
    #>
    $distro = Get-WslUbuntuName
    if (-not $distro) { return $false }
    $user = & wsl -d $distro -- whoami 2>$null
    if ($LASTEXITCODE -ne 0 -or -not $user) { return $false }
    $clean = (($user | Select-Object -First 1) -replace "`0", "").Trim()
    # Uninitialized Ubuntu fails or defaults to 'root' prior to user creation; require a non-root user
    return ($clean.Length -gt 0 -and $clean -ne "root")
}

function Invoke-WslBash {
    <#
    .SYNOPSIS
        Executes a multi-line bash script inside a WSL distro via base64 + temp file,
        avoiding Windows PowerShell 5.1 double-quote mangling and keeping stdin intact.
    #>
    param(
        [Parameter(Mandatory = $true)][string]$Distro,
        [Parameter(Mandatory = $true)][string]$Script,
        [switch]$LoginShell
    )
    $lf = $Script -replace "`r`n", "`n"
    $b64 = [Convert]::ToBase64String([System.Text.Encoding]::UTF8.GetBytes($lf))
    $bashCmd = if ($LoginShell) { 'bash -l' } else { 'bash' }
    $runner = "tmp=`$(mktemp) && trap 'rm -f `$tmp' EXIT && printf '%s' '$b64' | base64 -d > `$tmp && $bashCmd `$tmp"
    & wsl -d $Distro -e bash -c $runner
    $rc = $LASTEXITCODE
    $global:LASTEXITCODE = $rc
}

function Backup-FileIfDifferent {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$NewContent
    )
    if (-not (Test-Path $Path)) { return $null }
    $existing = [System.IO.File]::ReadAllText($Path)
    if ($existing -eq $NewContent -and -not (Test-FileHasBom -Path $Path)) {
        return "UNCHANGED"
    }
    $stamp = Get-Date -Format "yyyyMMdd-HHmmss"
    $backupPath = "$Path.bak.$stamp"
    Copy-Item -Path $Path -Destination $backupPath -Force
    return $backupPath
}
