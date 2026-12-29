# Rollback Guide

For an upgrade rollback, first use the [configuration restore and backend
recovery runbook](LEGION-HARDENING-RUNBOOK.md#4-roll-back-and-reboot).
The commands below are component **removal** instructions, not an upgrade
rollback. Do not kill the fallback tmux session on the Legion.

## 1. Roll back Windows Pi `models.json`
`03-wsl-pi-tmux-ssh.ps1` automatically creates a timestamped backup (`models.json.bak.YYYYMMDD-HHMMSS`) before modifying an existing file.
```powershell
# Inspect backups
Get-ChildItem "$env:USERPROFILE\.pi\agent\models.json*"

# Restore an explicitly chosen backup
$backup = Read-Host 'Absolute path to the models.json.bak file'
Copy-Item -LiteralPath $backup -Destination "$env:USERPROFILE\.pi\agent\models.json"
```

## 2. Roll back WSL2 Pi, tmux Swarm, and Supervisor Scripts
```powershell
wsl -d Ubuntu -- bash -lc "tmux kill-session -t pi 2>/dev/null || true; rm -f ~/pi-swarm.sh ~/pi-worktree.sh ~/pi-supervisor.sh ~/.pi/agent/models.json ~/.pi/damage-control-rules.yaml"
```
To also uninstall Pi inside WSL:
```powershell
wsl -d Ubuntu -- bash -lc 'export PATH="$HOME/.npm-global/bin:$PATH"; npm uninstall -g @earendil-works/pi-coding-agent'
```

## 3. Disable WSL2 Supervisor Timer / Cron
```powershell
wsl -d Ubuntu -- bash -lc "systemctl --user disable --now pi-supervisor.timer 2>/dev/null || true; rm -f ~/.config/systemd/user/pi-supervisor.*"
```

## 4. Remove Muse SSH Access from WSL2
Deletes only the `hatch` public key line from WSL `~/.ssh/authorized_keys`:
```powershell
wsl -d Ubuntu -- bash -lc "sed -i '/ hatch$/d' ~/.ssh/authorized_keys"
```

## 5. Remove Windows `.wslconfig` (if you created it)
```powershell
Remove-Item "$env:USERPROFILE\.wslconfig" -ErrorAction SilentlyContinue
wsl --shutdown
```

## 6. Remove Local Ollama Models (Optional)
```powershell
ollama rm qwen3.8:27b
# ollama rm qwen3.5:9b
```

## 7. Remove WSL Ubuntu Entirely (DESTRUCTIVE — Brian's explicit call only)
> **WARNING**: Permanently deletes everything inside the Ubuntu WSL filesystem (including `~/repos`). Push or back up any work first!
```powershell
wsl --unregister Ubuntu
```
