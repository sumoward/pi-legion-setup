# Pi Legion Logon Autostart

Automatically brings up Brian's entire Pi Legion bench when signing in to Windows — **idempotent, logged, and requiring NO Administrator privileges**.

## What Runs on Logon (`scripts/legion-autostart.ps1`)
1. **Windows Native Ollama (`:11434`)**: Checks `http://localhost:11434/api/tags`; starts native Windows Ollama if absent, then preloads **only** `qwen3.5:9b` with `keep_alive: "30m"` (keeping VRAM lean).
2. **WSL2 Ubuntu (`sumow`) + Mirrored Ollama Check**: Boots WSL2 cleanly (which also wakes systemd services `pi-supervisor.timer`, `sshd`, and the `legion-wsl` GitHub Actions runner) and verifies `http://localhost:11434` reachability from Linux.
3. **`tmux` Session `pi` (`lead` / `worker1` / `worker2` / `shell` + `ops`)**: Checks `tmux has-session -t pi`. If absent, runs `~/pi-swarm.sh start ~/code default`. If already running, leaves it untouched.
4. **Tailscale Status Check**: Verifies Tailscale IPv4 and `muse` peer visibility (read-only).
5. **Logs**: Writes to `logs/autostart-YYYYMMDD.log` and `logs/autostart-latest.log` (auto-prunes logs older than 14 days).

---

## Install (No Admin Needed)

Prefers a per-user Scheduled Task (`PiLegionAutostart`, `RunLevel=Limited`, 15-second logon delay, runs on battery too). Automatically falls back to the user Startup folder (`%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\PiLegionAutostart.lnk`) if Task Scheduler is restricted.

```powershell
# Install and run immediately to verify
powershell -NoProfile -ExecutionPolicy Bypass -File C:\Users\sumow\PycharmProjects\pi-legion-setup\scripts\install-autostart.ps1 -RunNow
```

To force the Startup folder shortcut instead of Task Scheduler:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File C:\Users\sumow\PycharmProjects\pi-legion-setup\scripts\install-autostart.ps1 -Method StartupFolder -RunNow
```

---

## Manual Test & Idempotency Check

```powershell
# Trigger the scheduled task on demand (or run legion-autostart.ps1 directly)
Start-ScheduledTask -TaskName "PiLegionAutostart"

# Or run synchronously and view output immediately
powershell -NoProfile -ExecutionPolicy Bypass -File C:\Users\sumow\PycharmProjects\pi-legion-setup\scripts\legion-autostart.ps1

# Read latest autostart log
Get-Content C:\Users\sumow\PycharmProjects\pi-legion-setup\logs\autostart-latest.log
```

---

## Verify After Reboot

After signing back in to Windows (wait ~20–30 seconds for the 15s logon delay + WSL boot):

```powershell
# 1. Check the latest autostart log
Get-Content C:\Users\sumow\PycharmProjects\pi-legion-setup\logs\autostart-latest.log

# 2. Check Scheduled Task last run result (0 = success)
Get-ScheduledTaskInfo -TaskName "PiLegionAutostart" | Select-Object LastRunTime, LastTaskResult

# 3. Verify live 4-pane tmux swarm and attach
powershell -NoProfile -ExecutionPolicy Bypass -File C:\Users\sumow\PycharmProjects\pi-legion-setup\scripts\swarm.ps1 status
wsl.exe -d Ubuntu -e bash -lc "~/pi-swarm.sh attach"
```

---

## Uninstall (No Admin Needed)

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File C:\Users\sumow\PycharmProjects\pi-legion-setup\scripts\uninstall-autostart.ps1
```

---

## Copy-Paste Prompt for Other AIs (Muse / Devin / Antigravity / PyCharm)

```text
Brian's Legion laptop has non-admin logon autostart installed via `C:\Users\sumow\PycharmProjects\pi-legion-setup\scripts\legion-autostart.ps1` (Scheduled Task `PiLegionAutostart` or Startup folder fallback). On logon it starts Windows native Ollama (:11434, 9B warm with 30m keep-alive), boots WSL2 Ubuntu (`sumow`), starts the 4-pane tmux session `pi` (`lead`/`worker1`/`worker2`/`shell` + `ops`) if absent, and checks Tailscale. Never kill an existing `pi` tmux session unless Brian asks; inspect `logs/autostart-latest.log` to verify boot health or run `scripts/legion-autostart.ps1` (idempotent) if Ollama or tmux is down.
```
