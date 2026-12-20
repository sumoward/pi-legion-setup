#Requires -Version 5.1
$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "lib\Common.ps1")

$distro = Get-WslUbuntuName
if (-not $distro) {
    throw "WSL Ubuntu distro not found. Run RUN-ALL.bat first."
}

$repoRoot = Split-Path -Parent $PSScriptRoot
$windowsBin = Join-Path $repoRoot "bin\swarm"
$swarmBin = & wsl.exe -d $distro -e wslpath -a $windowsBin
$rc = $LASTEXITCODE
if ($rc -ne 0) { exit $rc }
if (-not $swarmBin) { throw "Could not resolve the WSL path to bin/swarm." }

# A single base64 argument preserves spaces, empty arguments and quotes in PowerShell 5.1.
$json = ConvertTo-Json -InputObject @($args) -Compress
$encoded = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($json))
& wsl.exe -d $distro -e $swarmBin --windows-argv $encoded
exit $LASTEXITCODE
