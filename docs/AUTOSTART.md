# Pi Legion Logon Autostart

Automatically brings up Brian's entire Pi Legion bench when signing in to Windows — **idempotent, logged, and requiring NO Administrator privileges**.

## What Runs on Logon (`scripts/legion-autostart.ps1`)
1. **One Windows backend**: Basalt/qwen4 on `127.0.0.1:8080` by default; select Ollama/qwen3.5:9b on `127.0.0.1:11434` explicitly for rollback. Autostart never switches engines or stops competitors; it refuses a conflict. It preloads only the selected model if needed (Ollama keep-alive: 30m).
2. **WSL2 Ubuntu + mirrored loopback**: Boots WSL2 and probes the selected Windows backend. New wall panes select that same model.
3. **`tmux` Session `pi`**: If absent, starts the wall with a lead, three workers, and a plain shell, plus a separate `ops` window. A fresh start with `PI_WORKER_COUNT=2` uses the legacy four-pane wall. If already running, autostart reloads the tmux config and re-tags panes without respawning them.
4. **Tailscale Status Check**: Verifies Tailscale IPv4 and `muse` peer visibility (read-only).
5. **Logs**: Writes to `logs/autostart-YYYYMMDD.log` and `logs/autostart-latest.log`. `logs/autostart-backend-*.jsonl` contains UTC timestamps and elapsed milliseconds since backend warm-up began for `listener-up`, `model-ready` and the first successful completion probe of that run. `-SkipPreload` stops after listener-up; Basalt can still load on its own.

---

## Install (No Admin Needed)

Requires Windows Python 3.10+ (`py -3`) and an already-provisioned backend. Prefers a per-user Scheduled Task (`PiLegionAutostart`, `RunLevel=Limited`, 15-second logon delay, runs on battery too). Automatically falls back to the user Startup folder (`%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\PiLegionAutostart.lnk`) if Task Scheduler is restricted. Use `-BackendProfile ollama` instead for an Ollama installation.

If an existing WSL Pi configuration predates Basalt support, back it up and merge the `providers.basalt` entry from [the WSL model template](../config/models.wsl.json) into `~/.pi/agent/models.json` before starting new Basalt wall panes.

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

# 3. Verify the tmux wall and attach
powershell -NoProfile -ExecutionPolicy Bypass -File C:\Users\sumow\PycharmProjects\pi-legion-setup\scripts\swarm.ps1 status
wsl.exe -d Ubuntu -e bash -lc "~/pi-swarm.sh attach"
```

---

## Uninstall (No Admin Needed)

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File C:\Users\sumow\PycharmProjects\pi-legion-setup\scripts\uninstall-autostart.ps1
```

---

## Copy-Paste Prompt for Other AIs (Muse / Antigravity / PyCharm)

```text
Brian's Legion laptop uses non-admin logon autostart via `scripts/legion-autostart.ps1`. Check the selected backend (Basalt by default), `logs/autostart-latest.log` and the per-run `autostart-backend-*.jsonl` timings. Never kill an existing `pi` tmux session unless Brian asks.
```
