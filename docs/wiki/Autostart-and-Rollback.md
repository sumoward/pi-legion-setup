# Autostart & Rollback

## 1. Non-Admin Windows Logon Autostart

Automatically brings up the entire Pi Legion stack on Windows sign-in — idempotent, logged, and requiring **no Administrator privileges**.

### What `scripts/legion-autostart.ps1` Does
1. **Windows Native Ollama (`:11434`)**: Starts Ollama if absent and preloads only `qwen3.5:9b` (`keep_alive: "30m"`).
2. **WSL2 Ubuntu (`sumow`)**: Boots WSL2 cleanly (waking systemd `pi-supervisor.timer`, `sshd`, and `legion-wsl` runner) and verifies mirrored `http://localhost:11434` connectivity.
3. **4-Pane `tmux` Swarm (`pi`)**: Starts `~/pi-swarm.sh start ~/code default` only if session `pi` is not already running.
4. **Tailscale Check**: Verifies Tailscale IPv4 and `muse` peer visibility (read-only).
5. **Logging**: Writes `logs/autostart-YYYYMMDD.log` and `logs/autostart-latest.log` (auto-prunes logs older than 14 days).

### Install / Test / Uninstall
```powershell
# Install per-user Scheduled Task (falls back to Startup folder if restricted) and run now
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\install-autostart.ps1 -RunNow

# Inspect latest autostart log after reboot
Get-Content .\logs\autostart-latest.log

# Uninstall cleanly
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\uninstall-autostart.ps1
```

---

## 2. Clean Rollback

### Revert Windows Pi Configs & Extensions
```powershell
Copy-Item C:\Users\sumow\.pi\agent\settings.json.bak.<timestamp> C:\Users\sumow\.pi\agent\settings.json -Force
Copy-Item C:\Users\sumow\.pi\agent\models.json.bak.<timestamp> C:\Users\sumow\.pi\agent\models.json -Force

# Optional: remove npm extensions
pi remove npm:@gotgenes/pi-permission-system
pi remove npm:pi-advisor-flow
pi remove npm:@erikenz/pi-model-fallback
```

### Revert WSL2 Swarm & Worktrees
```bash
# Revert a repo to its pre-dispatch checkpoint tag
git -C ~/code/<repo> reset --hard checkpoint/<task-id>-<timestamp>

# Stop tmux swarm & remove clean worktrees
~/pi-swarm.sh kill-all
~/pi-swarm.sh cleanup ~/code/<repo> <task-id>
```

For full component-by-component rollback instructions, see [docs/ROLLBACK.md](https://github.com/sumoward/pi-legion-setup/blob/main/docs/ROLLBACK.md).
