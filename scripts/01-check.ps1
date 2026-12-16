#Requires -Version 5.1
<#
.SYNOPSIS
    Step 01: Strictly READ-ONLY host check for Brian's Legion laptop.
.DESCRIPTION
    Verifies hardware specs, installed CLI tools, Ollama models & API,
    Windows Pi config (JSON + UTF-8 no BOM), WSL2 status, Tailscale, and VirtualBox VMs.
    Makes ZERO changes to the system.
.PARAMETER WriteOutputFile
    Optional switch to save a plain-text report to output.txt in the repo root.
#>
[CmdletBinding()]
param(
    [switch]$WriteOutputFile
)

$ErrorActionPreference = "Continue"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot  = Split-Path -Parent $ScriptDir
. (Join-Path $ScriptDir "lib\Common.ps1")

Refresh-SessionPath

$reportLines = New-Object System.Collections.Generic.List[string]
function Add-Line([string]$Text) {
    $reportLines.Add($Text) | Out-Null
}

Write-StepHeader "01-check.ps1 — Read-Only Host Diagnostics"
Add-Line ("Timestamp: " + (Get-Date -Format "yyyy-MM-dd HH:mm:ss zzz"))

# 1. Hardware Specs
try {
    $cs  = Get-CimInstance Win32_ComputerSystem
    $cpu = Get-CimInstance Win32_Processor | Select-Object -First 1
    $ramGb = [math]::Round($cs.TotalPhysicalMemory / 1GB, 1)
    $hwLine = "$($cs.Manufacturer) $($cs.Model) | $($cpu.Name.Trim()) | ${ramGb} GB RAM"
    Write-CheckResult -Name "Hardware" -Status "INFO" -Detail $hwLine
    Add-Line "Hardware: $hwLine"
} catch {
    Write-CheckResult -Name "Hardware" -Status "WARN" -Detail "Could not query CIM: $_"
}

if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) {
    $gpu = (& nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader 2>&1) -join "; "
    Write-CheckResult -Name "GPU (nvidia-smi)" -Status "PASS" -Detail $gpu
    Add-Line "GPU: $gpu"
} else {
    Write-CheckResult -Name "GPU (nvidia-smi)" -Status "WARN" -Detail "nvidia-smi not found on PATH"
}

# 2. Core Tools
$tools = @(
    @{ Name = "node";      Args = @("-v") },
    @{ Name = "npm";       Args = @("-v") },
    @{ Name = "pi";        Args = @("--version") },
    @{ Name = "ollama";    Args = @("--version") },
    @{ Name = "git";       Args = @("--version") },
    @{ Name = "gh";        Args = @("--version") },
    @{ Name = "bun";       Args = @("--version") },
    @{ Name = "tailscale"; Args = @("version") }
)

foreach ($t in $tools) {
    $cmd = Get-Command $t.Name -ErrorAction SilentlyContinue
    if ($cmd) {
        $ver = ((& $t.Name @($t.Args) 2>&1) | Select-Object -First 1)
        Write-CheckResult -Name $t.Name -Status "PASS" -Detail "$ver ($($cmd.Source))"
        Add-Line "$($t.Name): $ver"
    } else {
        Write-CheckResult -Name $t.Name -Status "WARN" -Detail "Not found on PATH"
        Add-Line "$($t.Name): NOT FOUND"
    }
}

# 3. Ollama API & Models
try {
    $tags = Invoke-RestMethod -Uri "http://localhost:11434/api/tags" -TimeoutSec 5
    $names = @($tags.models | ForEach-Object { $_.name })
    $joined = if ($names.Count -gt 0) { $names -join ", " } else { "(none)" }
    Write-CheckResult -Name "Ollama API (:11434)" -Status "PASS" -Detail "Models: $joined"
    Add-Line "Ollama API: OK ($joined)"
} catch {
    Write-CheckResult -Name "Ollama API (:11434)" -Status "WARN" -Detail "Not reachable on localhost:11434 (start Ollama app if needed)"
    Add-Line "Ollama API: NOT REACHABLE"
}

# 4. Windows Pi models.json (UTF-8 no BOM + valid JSON)
$winModels = Join-Path $env:USERPROFILE ".pi\agent\models.json"
if (Test-Path $winModels) {
    $hasBom = Test-FileHasBom -Path $winModels
    try {
        $parsed = Get-Content -Path $winModels -Raw | ConvertFrom-Json
        if ($hasBom) {
            Write-CheckResult -Name "Windows models.json" -Status "FAIL" -Detail "Has UTF-8 BOM (will break strict parsers). Run 03-wsl-pi-tmux-ssh.ps1 to fix."
        } else {
            $provNames = @($parsed.providers.PSObject.Properties.Name) -join ", "
            Write-CheckResult -Name "Windows models.json" -Status "PASS" -Detail "Valid JSON, no BOM, providers: $provNames"
        }
    } catch {
        Write-CheckResult -Name "Windows models.json" -Status "FAIL" -Detail "Invalid JSON: $_"
    }
} else {
    Write-CheckResult -Name "Windows models.json" -Status "WARN" -Detail "Missing ($winModels)"
}

# 5. WSL2 Status
if (Get-Command wsl -ErrorAction SilentlyContinue) {
    $distros = @(Get-WslDistros)
    if ($distros.Count -gt 0) {
        $distroList = $distros -join ", "
        Write-CheckResult -Name "WSL Distributions" -Status "PASS" -Detail $distroList
        Add-Line "WSL Distros: $distroList"
    } else {
        Write-CheckResult -Name "WSL Distributions" -Status "WARN" -Detail "No distributions installed yet (run 02-install-wsl-ubuntu.ps1)"
        Add-Line "WSL Distros: NONE"
    }
} else {
    Write-CheckResult -Name "WSL" -Status "FAIL" -Detail "wsl.exe not found"
}

$wslConfig = Join-Path $env:USERPROFILE ".wslconfig"
if (Test-Path $wslConfig) {
    Write-CheckResult -Name ".wslconfig" -Status "PASS" -Detail "Present at $wslConfig"
} else {
    Write-CheckResult -Name ".wslconfig" -Status "INFO" -Detail "Not present (optional; see config\wslconfig.example for mirrored networking)"
}

# 6. Tailscale (log boolean reachability only — never write raw Tailscale IPs or emails to output.txt)
if (Get-Command tailscale -ErrorAction SilentlyContinue) {
    $tsLines = & tailscale status 2>&1
    if ($LASTEXITCODE -eq 0) {
        $tsText = $tsLines -join "`n"
        $hasGaming = ($tsText -match '\bgaming\b')
        $hasMuse   = ($tsText -match '\bmuse\b')
        Write-CheckResult -Name "Tailscale" -Status "PASS" -Detail ("Connected (gaming={0}, muse={1})" -f $hasGaming, $hasMuse)
        Add-Line ("Tailscale: Connected (gaming={0}, muse={1})" -f $hasGaming, $hasMuse)
    } else {
        Write-CheckResult -Name "Tailscale" -Status "WARN" -Detail "Installed but not connected/logged in"
        Add-Line "Tailscale: NOT CONNECTED"
    }
}

# 7. Omarchy / VirtualBox VM note
$vboxDir = Join-Path $env:USERPROFILE "VirtualBox VMs"
if (Test-Path $vboxDir) {
    $vms = @(Get-ChildItem -Path $vboxDir -Directory -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Name)
    $vmText = if ($vms.Count -gt 0) { $vms -join ", " } else { "(folder exists, no VMs listed)" }
    Write-CheckResult -Name "VirtualBox VMs" -Status "INFO" -Detail $vmText
    Add-Line "VirtualBox VMs: $vmText"
} else {
    Write-CheckResult -Name "VirtualBox VMs" -Status "INFO" -Detail "No VirtualBox VMs directory"
}

if ($WriteOutputFile) {
    $outPath = Join-Path $RepoRoot "output.txt"
    Write-Utf8NoBom -Path $outPath -Content ($reportLines -join "`r`n")
    Write-Host ""
    Write-Host "Saved report to: $outPath" -ForegroundColor Cyan
}

exit 0
