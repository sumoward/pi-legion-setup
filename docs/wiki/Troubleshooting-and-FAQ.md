# Troubleshooting & FAQ

Start with `~/pi-swarm.sh watch` in Ubuntu. It shows which part is down.

| What you see | What it means | What to do |
|---|---|---|
| `status` says Ollama is unreachable | Normal while Basalt runs | Nothing |
| Model is `not running` after a reboot | Often too little free graphics memory | Read `logs\autostart-latest.log`. Close games and browsers, then run `Start-ScheduledTask PiLegionAutostart` |
| Model has a long name, not `qwen4` | Basalt was started without its config | Update the Legion, then reboot |
| The wall only shows a shell | The agents quit when they started | Update the Legion, then reboot. Reasons are in `~/pi-logs/swarm-wall.log` |
| Jobs stay queued | Paused, the timer is off, or the model is down | `~/pi-supervisor.sh status` |
| `Access is denied` stopping Basalt | The boot task started it | Use an administrator PowerShell |
| `held` or `profile_unavailable` | The model was not ready | Nothing. The job waits and is tried again |

First identify the intended backend. Basalt's health endpoint is `127.0.0.1:8080/health`; when it serves alone, Ollama and Whisper can be intentionally unavailable. For scheduler status in WSL, add `/usr/lib/wsl/lib` to `PATH` if `nvidia-smi` is missing. See [[Legion Runbooks & Verification|Legion-Runbooks-and-Verification]] before switching profiles.

For a read-only diagnostic, run `swarm doctor run --json` in WSL or `scripts/swarm-cli.ps1 doctor run --json` from Windows PowerShell. It writes a redacted `logs/swarm-doctor-*.log` and checks listeners, the WSL user timer, GPU visibility and WSL memory/swap. A nonzero exit can mean a failed or unverified probe; listener discovery does not prove model residency. The doctor is mock-tested only; see the [operator runbook](https://github.com/sumoward/pi-legion-setup/blob/main/docs/OPERATOR-TOOLING-RUNBOOK.md).

## 1. WSL2 Cannot Reach Windows Ollama (`http://localhost:11434` Unreachable)

**Symptoms**: `~/pi-swarm.sh status` reports `Ollama : UNREACHABLE`, or `05-verify.ps1` warns on `WSL -> Windows Ollama`.

**Fixes**:
1. Confirm Windows Ollama is running (`Invoke-RestMethod http://localhost:11434/api/tags` in PowerShell). Never install a second Ollama inside WSL2.
2. Verify `%USERPROFILE%\.wslconfig` enables mirrored networking (see `config/wslconfig.example`):
   ```ini
   [wsl2]
   networkingMode=mirrored
   ```
   After editing `.wslconfig`, run `wsl --shutdown` in PowerShell and reopen Ubuntu.
3. If mirrored loopback is unavailable, stop and fix WSL networking before dispatch. Do not bind the model server to a network interface or open a firewall port.

---

## 2. `MOONSHOT_API_KEY` Missing Over Tailscale SSH or `systemd`

**Cause**: When entering WSL2 via `sshd` (Tailscale SSH from Muse) or a `systemd` timer (`pi-supervisor.service`), WSL does not automatically populate `WSL_INTEROP`, causing `/mnt/c/.../powershell.exe` lookups to fail silently.

**Fix**:
- `wsl/pi-swarm.sh`, `wsl/pi-github-dispatch.sh`, and `supervisor/pi-supervisor.sh` now include `ensure_wsl_interop()`, which automatically discovers live `/run/WSL/*_interop` sockets before querying Windows User env.
- Ensure `04-tmux-launcher.ps1` has been re-run so the updated scripts are deployed to `~/`.
- Verify in Windows PowerShell that `MOONSHOT_API_KEY` exists in User env (never print its value):
  ```powershell
  [bool][Environment]::GetEnvironmentVariable("MOONSHOT_API_KEY", "User")
  ```

---

## 3. Kimi `429` / `UND_ERR_BODY_TIMEOUT` / Stuck Cooldown

**Symptoms**: Hybrid mode (`fallback/builder`) falls back to local Qwen and stays on local Qwen for 30 minutes (`cooldownMs: 1800000`).

**Fix**:
- Inspect cooldown state inside Pi: `/fallback`
- Reset cooldowns immediately once Moonshot recovers: `/fallback reset`
- To stay 100% local and skip cloud timeouts entirely: toggle `/free` (or run `job-init ... free 0`).

---

## 4. 12 GB VRAM Swap Thrashing (`qwen3.8:27b` + `qwen3.5:9b`)

**Symptoms**: Token generation drops to a crawl when `worker1` (`9b`, ~6.1 GB) and `worker2` (`27b`, ~17 GB) run simultaneously on a 12 GB RTX 5070 Ti.

**Fix**:
- Structured `job-init` checks the resident local profile (Basalt by default or Ollama explicitly) and does not start or switch engines or respawn the wall.
- Check active VRAM state anytime with `~/pi-swarm.sh check-vram ollama/qwen3.8:27b` or `curl -s http://localhost:11434/api/ps | jq`.
- Queue `qwen3.8:27b` only when `9b` panes are idle (or pass `--force-27b` / `PI_FORCE_27B=1` if you intentionally accept swap latency).

---

## 5. Interactive Pane Reset Refuses With Exit Code `3` (Uncommitted Changes)

**Symptoms**: `[ERROR] Refusing to reset pane %2: uncommitted changes in /home/... Commit or stash first.`

**Why**: The interactive pane reset protects uncommitted edits. Structured jobs do not reset panes.

**Fix**:
1. Inspect the worktree: `git -C <dir> status -sb`
2. Either commit to the worker branch (`git -C <dir> add -A && git -C <dir> commit -m "wip: save work"`) or stash (`git -C <dir> stash`).
3. Retry the interactive operation.

---

## 6. Re-Running a Task ID / Stale Worktree Branch Warning

**Symptoms**: `[WARN] Reusing existing worktree ... (branch 'pi/<id>' is N commit(s) behind 'main'; pass --fresh to reset if clean).`

**Fix**:
- If the previous task was already merged and you want a clean branch from current `main`: pass `--fresh` (`~/pi-swarm.sh job-init --fresh ...` or `~/pi-worktree.sh create --fresh ...`).
- `--fresh` refuses (`exit 2`) if there are uncommitted changes or unmerged commits ahead of `main`, so unmerged work can never be lost.
- For a stopped structured job, inspect its handoff and logs before running `~/pi-swarm.sh job-revise <task-id>`. Initialization refuses an existing task ID.

---

## 7. `lead` Says `write`/`edit` Tool Is Unavailable or Blocked

**Why**: The structured lead plans in a read-only workspace. Worker1 is the only candidate writer; worker2 reviews independently.

**Fix**: After planning completes, the operator runs `~/pi-swarm.sh delegate worker1 "<task>" <task-id>`.

---

## 8. `approve-merge` Refuses

- Check that `job-done` requested approval and that both passing receipts match the frozen SHA and current revision. If the candidate or base drifted, inspect the evidence and start a new revision.
- The operator runs `~/pi-swarm.sh approve-merge <task-id>` from a human terminal, not inside a Pi agent pane or a non-interactive script.

---

## 9. `CAPTURE STALE` or `LEAD SOLO` Banners in Pi Swarm Voice

- **Red `CAPTURE STALE`**: Snapshot age exceeded `max(120s, 2 × refresh)` or WSL/SSH connection dropped. Click **Refresh Wall** (or check `wsl -d Ubuntu -e bash -lc '~/pi-swarm.sh status'`).
- **Amber `LEAD SOLO — NOT SPREAD`**: `lead` is active/high-context while `worker1` and `worker2` are idle at `0.0%`. Switch to **Swarm Task Mode** or tell `lead` to run `~/pi-swarm.sh delegate worker1 "..."`.

## 10. Muse Cannot Record or GPU Whisper Is Unavailable

Use the [standalone voice page](https://github.com/sumoward/pi-legion-setup/blob/main/docs/VOICE-PAGE.md) outside the Muse frame, or use `Win+H` in the focused text box. While Basalt holds the GPU, the standalone page can use local CPU Whisper on port `8766`.
