# Pi Legion Logon Autostart

Automatically brings up Brian's entire Pi Legion bench when signing in to Windows — **idempotent, logged, and requiring NO Administrator privileges**.

## What Runs on Logon (`scripts/legion-autostart.ps1`)
1. **One Windows backend**: Basalt/qwen4 on `127.0.0.1:8080` by default; select Ollama/qwen3.5:9b on `127.0.0.1:11434` explicitly for rollback. Autostart never switches engines or stops competitors; it refuses a conflict. It preloads only the selected model if needed (Ollama keep-alive: 30m).
2. **WSL2 Ubuntu + mirrored loopback**: Boots WSL2 and probes the selected Windows backend. New wall panes select that same model.
3. **`tmux` Session `pi`**: If absent, starts the wall with a lead, three workers, and a plain shell, plus a separate `ops` window. A fresh start with `PI_WORKER_COUNT=2` uses the legacy four-pane wall. If already running, autostart reloads the tmux config and re-tags panes without respawning them.
4. **Pi Swarm Dashboard & Status API (`systemd --user`)**: Runs `wsl/install-systemd-autostart.sh` idempotently to install, enable, and start `pi-swarm-dashboard.service` (`127.0.0.1:8790` history + `/voice`) and `pi-status-api.service` (`127.0.0.1:8791` read-only status API), then probes both `/api/health` endpoints.
5. **Tailscale Status Check**: Verifies Tailscale IPv4 and `muse` peer visibility (read-only).
6. **Logs**: Writes to `logs/autostart-YYYYMMDD.log` and `logs/autostart-latest.log`. `logs/autostart-backend-*.jsonl` contains UTC timestamps and elapsed milliseconds since backend warm-up began for `listener-up`, `model-ready` and the first successful completion probe of that run. `-SkipPreload` stops after listener-up; Basalt can still load on its own.

---

## Install Unattended Boot (One UAC Admin Prompt)

To bring up the model (Basalt), WSL2, the self-healing `tmux` wall (`pi-swarm-wall.service`),
the automatic Dell peer link timer (`pi-peer-link.timer`), and Tailscale at
**power-on before anyone signs in**, run once in an elevated PowerShell window:

```powershell
# Default AuthMode=S4U (no Windows password required; one UAC prompt)
powershell -NoProfile -ExecutionPolicy Bypass -File C:\Users\sumow\PycharmProjects\pi-legion-setup\scripts\install-autostart.ps1 -Unattended -BackendProfile basalt -RunNow

# Optional fallback if S4U hits a Windows 11 WSL2 token restriction (prompts on screen; never logged):
powershell -NoProfile -ExecutionPolicy Bypass -File C:\Users\sumow\PycharmProjects\pi-legion-setup\scripts\install-autostart.ps1 -Unattended -AuthMode Password -BackendProfile basalt -RunNow
```

In WSL, enable `ssh.service` once if you want WSL SSH on port 22 after every WSL restart:

```bash
sudo systemctl enable --now ssh
```

This is how the Legion is set up. Windows hides what the boot task started from a normal
PowerShell, so stopping Basalt or switching to Ollama needs an administrator one.

## Install Logon-Only (No Admin Needed)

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

## Verify After Reboot — Lenovo Legion (`gaming-1`)

After signing back in to Windows, wait about a minute. On 29 December 2026 Basalt was ready
29 seconds after the task began and the task finished 4 seconds later:

```powershell
# 0. See everything at a glance (Ctrl+C to close)
wsl.exe -d Ubuntu -e bash -lc "~/pi-swarm.sh watch"

# 1. Check the latest autostart log
Get-Content C:\Users\sumow\PycharmProjects\pi-legion-setup\logs\autostart-latest.log

# 2. Check Scheduled Task last run result (0 = success)
Get-ScheduledTaskInfo -TaskName "PiLegionAutostart" | Select-Object LastRunTime, LastTaskResult

# 3. Verify WSL services (:8790 dashboard/voice, :8791 status API) and tmux wall
wsl.exe -d Ubuntu -e bash -lc "bash ~/code/pi-legion-setup/wsl/install-systemd-autostart.sh --check"
powershell -NoProfile -ExecutionPolicy Bypass -File C:\Users\sumow\PycharmProjects\pi-legion-setup\scripts\swarm.ps1 status
wsl.exe -d Ubuntu -e bash -lc "~/pi-swarm.sh attach"
```

---

## Boot Autostart — Omarchy Dell (`omarchy-dell`, Latitude 5310 `sumom`)

Run from the repo checkout on **Omarchy Dell** (no `sudo` invoked silently; if `tailscaled` is disabled, the script prints the exact `sudo systemctl enable --now tailscaled` command):

```bash
# 1. Enable user linger, enable any installed user units, and audit plugins/Hyprland autostart
bash scripts/dell-omarchy-autostart.sh --install

# 2. After rebooting the Dell, verify everything came up cleanly
bash scripts/dell-omarchy-autostart.sh --verify
cat ~/.local/state/omarchy-autostart/latest.log
```

---

## Uninstall / Rollback

```powershell
# 1. Remove Windows boot/logon task / Startup shortcut (add -DisableTailscaleUnattended as admin to undo Tailscale unattended mode)
powershell -NoProfile -ExecutionPolicy Bypass -File C:\Users\sumow\PycharmProjects\pi-legion-setup\scripts\uninstall-autostart.ps1 -DisableTailscaleUnattended

# 2. Stop & disable the WSL wall watchdog and peer link timer (never kills an existing tmux 'pi' session)
wsl.exe -d Ubuntu -e bash -lc "bash ~/code/pi-legion-setup/wsl/install-systemd-autostart.sh --uninstall --wall --peer-link"
```

> **Note:** Keep both the Windows checkout (`C:\Users\sumow\PycharmProjects\pi-legion-setup`) and WSL checkout (`~/code/pi-legion-setup`) pulled to the same revision before running `install-autostart.ps1 -RunNow`.

---

## Copy-Paste Prompt for Other AIs (Muse / Antigravity / PyCharm)

```text
Brian's Legion laptop uses non-admin logon autostart via `scripts/legion-autostart.ps1` (which also enables WSL systemd units `pi-swarm-dashboard.service` :8790 and `pi-status-api.service` :8791). Check the selected backend (Basalt by default), `logs/autostart-latest.log`, and `wsl/install-systemd-autostart.sh --check`. On Omarchy Dell, run `scripts/dell-omarchy-autostart.sh --verify`. Never kill an existing `pi` tmux session unless Brian asks.
```
