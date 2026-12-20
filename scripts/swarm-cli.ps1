#Requires -Version 5.1
$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "lib\Common.ps1")

$distro = Get-WslUbuntuName
if (-not $distro) {
    throw "WSL Ubuntu distro not found. Run RUN-ALL.bat first."
}

# A single base64 argument preserves spaces, empty arguments and quotes in PowerShell 5.1.
$json = ConvertTo-Json -InputObject @($args) -Compress
$encoded = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($json))
& wsl.exe -d $distro --cd $PSScriptRoot -e python3 ./swarm_cli.py --windows-argv $encoded
exit $LASTEXITCODE
