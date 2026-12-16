#Requires -Version 5.1
<#
.SYNOPSIS
    Step 03: Idempotently configures Windows & WSL models.json (UTF-8 no BOM),
    installs tmux/git/curl/openssh/Node/Pi in WSL2 Ubuntu, configures Muse SSH pubkey,
    and verifies WSL -> Windows Ollama connectivity (ONE Ollama on Windows, no duplicate).
.PARAMETER WindowsOnly
    Only validate/write Windows Pi models.json and skip WSL steps.
.PARAMETER PiVersion
    Pinned @earendil-works/pi-coding-agent version to install in WSL (default: 1.10.0).
#>
[CmdletBinding()]
param(
    [switch]$WindowsOnly,
    [string]$PiVersion = "1.10.0"
)

$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot  = Split-Path -Parent $ScriptDir
. (Join-Path $ScriptDir "lib\Common.ps1")

Refresh-SessionPath
Write-StepHeader "03-wsl-pi-tmux-ssh.ps1 — Models, WSL Pi, tmux & SSH"

# -------------------------------------------------------------------------
# 1. Windows Pi models.json (UTF-8 NO BOM)
# -------------------------------------------------------------------------
$winTemplatePath = Join-Path $RepoRoot "config\models.windows.json"
if (-not (Test-Path $winTemplatePath)) {
    throw "Missing template: $winTemplatePath"
}
$winTemplateContent = [System.IO.File]::ReadAllText($winTemplatePath)
# Validate JSON before writing
$null = $winTemplateContent | ConvertFrom-Json

$winModelsPath = Join-Path $env:USERPROFILE ".pi\agent\models.json"
$backupStatus = Backup-FileIfDifferent -Path $winModelsPath -NewContent $winTemplateContent
if ($backupStatus -eq "UNCHANGED") {
    Write-CheckResult -Name "Windows models.json" -Status "PASS" -Detail "Already up to date (UTF-8 no BOM)"
} else {
    Write-Utf8NoBom -Path $winModelsPath -Content $winTemplateContent -ForceLF
    if ($backupStatus) {
        Write-CheckResult -Name "Windows models.json" -Status "PASS" -Detail "Updated (UTF-8 no BOM). Backup: $backupStatus"
    } else {
        Write-CheckResult -Name "Windows models.json" -Status "PASS" -Detail "Created at $winModelsPath (UTF-8 no BOM)"
    }
}

# Copy damage-control-rules.yaml to Windows ~/.pi if not present
$rulesSrc = Join-Path $RepoRoot "config\damage-control-rules.yaml"
$winRulesDst = Join-Path $env:USERPROFILE ".pi\damage-control-rules.yaml"
if ((Test-Path $rulesSrc) -and -not (Test-Path $winRulesDst)) {
    $rulesText = [System.IO.File]::ReadAllText($rulesSrc)
    Write-Utf8NoBom -Path $winRulesDst -Content $rulesText -ForceLF
    Write-CheckResult -Name "Windows safety rules" -Status "PASS" -Detail "Installed $winRulesDst"
} elseif (Test-Path $winRulesDst) {
    Write-CheckResult -Name "Windows safety rules" -Status "PASS" -Detail "Already present at $winRulesDst"
}

if ($WindowsOnly) {
    Write-Host "WindowsOnly flag set — skipping WSL setup." -ForegroundColor Cyan
    exit 0
}

# -------------------------------------------------------------------------
# 2. Verify WSL Ubuntu is installed and initialized
# -------------------------------------------------------------------------
$distro = Get-WslUbuntuName
if (-not $distro) {
    Write-CheckResult -Name "WSL Ubuntu" -Status "WARN" -Detail "Not installed. Run 02-install-wsl-ubuntu.ps1 first."
    exit 10
}
if (-not (Test-WslUbuntuInitialized)) {
    Write-CheckResult -Name "WSL Ubuntu user" -Status "WARN" -Detail "Launch Ubuntu once to create your Linux username/password first."
    exit 10
}
Write-CheckResult -Name "WSL Distro" -Status "PASS" -Detail $distro

# -------------------------------------------------------------------------
# 3. Detect WSL -> Windows Ollama URL (mirrored localhost first, then NAT host IP)
# -------------------------------------------------------------------------
$ollamaUrl = "http://localhost:11434/v1"
$probeCmd = @'
if curl -fsS --max-time 3 http://localhost:11434/api/tags >/dev/null 2>&1; then
  echo "OK:http://localhost:11434/v1"
else
  HOST_IP=$(awk '/^nameserver/ {print $2; exit}' /etc/resolv.conf 2>/dev/null)
  if [ -n "$HOST_IP" ] && curl -fsS --max-time 3 "http://${HOST_IP}:11434/api/tags" >/dev/null 2>&1; then
    echo "OK:http://${HOST_IP}:11434/v1"
  else
    echo "FAIL:${HOST_IP:-unknown}"
  fi
fi
'@
$probeOut = ((Invoke-WslBash -Distro $distro -Script $probeCmd -LoginShell 2>&1) | Select-Object -Last 1).ToString().Trim()

if ($probeOut -like "OK:*") {
    $ollamaUrl = $probeOut.Substring(3)
    Write-CheckResult -Name "WSL -> Ollama" -Status "PASS" -Detail "Reachable at $ollamaUrl (single Windows Ollama)"
} else {
    Write-CheckResult -Name "WSL -> Ollama" -Status "WARN" -Detail "Not reachable yet ($probeOut). Defaulting models.json to $ollamaUrl."
    Write-Host "  TIP: Enable mirrored networking in %USERPROFILE%\.wslconfig (see config\wslconfig.example)," -ForegroundColor Yellow
    Write-Host "       OR set Windows user env OLLAMA_HOST=0.0.0.0:11434, restart Ollama, and allow Private firewall port 11434." -ForegroundColor Yellow
}

# -------------------------------------------------------------------------
# 4. Install WSL packages, Node.js (if missing), Pi (pinned), Muse SSH key
# -------------------------------------------------------------------------
# Muse SSH PUBLIC key only (no private keys or secrets)
$musePubKey = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIMbjenV34JLL46vgve3xIN2HZGLIKLyepFKhJjYDElUT hatch"

$wslSetupTemplate = @'
set -euo pipefail

echo "[WSL] Updating apt & installing core packages..."
sudo apt-get update -qq
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq \
  tmux git curl openssh-server jq ripgrep fd-find ca-certificates gnupg

# Ensure native Linux Node.js >= 20 is installed inside WSL (avoid slow /mnt/c Windows node)
NODE_BIN="$(command -v node || true)"
if [ -z "$NODE_BIN" ] || [[ "$NODE_BIN" == /mnt/* ]] || [ "$(node -v | sed 's/^v//' | cut -d. -f1)" -lt 20 ]; then
  echo "[WSL] Installing Node.js 22 LTS..."
  curl -fsSL https://deb.nodesource.com/setup_22.x | sudo -E bash -
  sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq nodejs
fi

# Configure user-local npm global prefix so npm -g needs no sudo
mkdir -p "$HOME/.npm-global/bin"
export PATH="$HOME/.npm-global/bin:/usr/local/bin:/usr/bin:$PATH"
hash -r
npm config set prefix "$HOME/.npm-global"
if ! grep -q '\.npm-global/bin' "$HOME/.bashrc" 2>/dev/null; then
  echo 'export PATH="$HOME/.npm-global/bin:$PATH"' >> "$HOME/.bashrc"
fi

# Install pinned native WSL Pi coding agent if missing or version differs (ignore Windows /mnt/c pi)
CURRENT_PI=""
if [ -x "$HOME/.npm-global/bin/pi" ]; then
  CURRENT_PI="$("$HOME/.npm-global/bin/pi" --version 2>/dev/null || true)"
fi
if [ "$CURRENT_PI" != "__PI_VERSION__" ]; then
  echo "[WSL] Installing @earendil-works/pi-coding-agent@__PI_VERSION__..."
  npm install -g "@earendil-works/pi-coding-agent@__PI_VERSION__"
else
  echo "[WSL] Pi __PI_VERSION__ already installed."
fi

# Create ext4 workspace & queue directories (never use /mnt/c for agent repos)
mkdir -p "$HOME/.pi/agent" "$HOME/repos" \
         "$HOME/pi-queue/queued" "$HOME/pi-queue/claimed" \
         "$HOME/pi-queue/done" "$HOME/pi-queue/failed" \
         "$HOME/pi-reports" "$HOME/pi-logs"

# Configure Muse SSH public key idempotently
mkdir -p "$HOME/.ssh"
chmod 700 "$HOME/.ssh"
touch "$HOME/.ssh/authorized_keys"
chmod 600 "$HOME/.ssh/authorized_keys"
MUSE_KEY='__MUSE_PUB_KEY__'
if ! grep -qxF "$MUSE_KEY" "$HOME/.ssh/authorized_keys"; then
  echo "$MUSE_KEY" >> "$HOME/.ssh/authorized_keys"
  echo "[WSL] Added Muse SSH public key."
else
  echo "[WSL] Muse SSH public key already present."
fi

# Start SSH service (idempotent)
sudo service ssh start || true

echo "[WSL] Done: user=$(whoami) host=$(hostname) node=$(node -v) pi=$(pi --version) tmux=$(tmux -V)"
'@

$wslSetupScript = $wslSetupTemplate.Replace('__PI_VERSION__', $PiVersion).Replace('__MUSE_PUB_KEY__', $musePubKey)

Invoke-WslBash -Distro $distro -Script $wslSetupScript -LoginShell
if ($LASTEXITCODE -ne 0) {
    throw "WSL setup script exited with code $LASTEXITCODE."
}

# -------------------------------------------------------------------------
# 5. Write WSL ~/.pi/agent/models.json (UTF-8 NO BOM, LF, with detected URL)
# -------------------------------------------------------------------------
$wslTemplatePath = Join-Path $RepoRoot "config\models.wsl.json"
$wslModelsJson = ([System.IO.File]::ReadAllText($wslTemplatePath)) -replace "http://localhost:11434/v1", $ollamaUrl
$wslModelsJsonLF = $wslModelsJson -replace "`r`n", "`n"

# Validate JSON
$null = $wslModelsJsonLF | ConvertFrom-Json

# Pipe into WSL via base64 so no quoting/encoding/BOM corruption is possible
$b64 = [Convert]::ToBase64String([System.Text.Encoding]::UTF8.GetBytes($wslModelsJsonLF))
& wsl -d $distro -e bash -c "mkdir -p ~/.pi/agent && printf '%s' '$b64' | base64 -d > ~/.pi/agent/models.json"
if ($LASTEXITCODE -ne 0) {
    throw "Failed to write WSL ~/.pi/agent/models.json"
}
Write-CheckResult -Name "WSL models.json" -Status "PASS" -Detail "Written to ~/.pi/agent/models.json (baseUrl: $ollamaUrl, UTF-8 no BOM)"

# Copy damage-control-rules.yaml to WSL ~/.pi/damage-control-rules.yaml
if (Test-Path $rulesSrc) {
    $rulesLF = ([System.IO.File]::ReadAllText($rulesSrc)) -replace "`r`n", "`n"
    $rulesB64 = [Convert]::ToBase64String([System.Text.Encoding]::UTF8.GetBytes($rulesLF))
    & wsl -d $distro -e bash -c "mkdir -p ~/.pi && printf '%s' '$rulesB64' | base64 -d > ~/.pi/damage-control-rules.yaml"
    Write-CheckResult -Name "WSL safety rules" -Status "PASS" -Detail "Written to ~/.pi/damage-control-rules.yaml"
}

exit 0
