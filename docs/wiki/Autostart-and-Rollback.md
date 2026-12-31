# Autostart & Rollback

This is the repository's Windows logon path for the tmux wall, not a Herdr launcher. A real reboot passed on 29 December 2026; see [[Legion Runbooks & Verification|Legion-Runbooks-and-Verification]]. Switching between Basalt and Ollama has not been proven live.

## 1. Windows Autostart

The Legion itself uses the boot version, installed once with `-Unattended -BackendProfile basalt` from an administrator PowerShell. It starts before sign-in. Stopping Basalt or switching engines then also needs an administrator PowerShell. The rest of this section describes the version that needs no administrator.

Automatically brings up the entire Pi Legion stack on Windows sign-in — idempotent, logged, and requiring **no Administrator privileges**.

### What `scripts/legion-autostart.ps1` Does
1. **One Windows backend**: Defaults to Basalt `qwen4`; pass `-BackendProfile ollama` for the Ollama 9B rollback setup. Autostart requires Windows Python 3.10+ and an already-provisioned backend. It refuses conflicts instead of switching engines or stopping competitors.
2. **WSL2 Ubuntu**: Boots WSL, probes the selected backend over mirrored loopback, and logs the user supervisor timer's observed state. It does not enable or start that timer for you.
3. **`tmux` Swarm (`pi`)**: Starts a lead, three workers, and a plain shell in `wall`, with a separate `ops` window, only if session `pi` is absent. A fresh start with `PI_WORKER_COUNT=2` uses the legacy four-pane wall. Autostart reloads config and re-tags an existing session without resizing it.
4. **Tailscale Check**: Verifies Tailscale IPv4 and `muse` peer visibility (read-only).
5. **Logging**: Writes `logs/autostart-YYYYMMDD.log` and `logs/autostart-latest.log` plus `logs/autostart-backend-*.jsonl` with `listener-up`, `model-ready`, and `first-completion` timings. `-SkipPreload` stops after the readiness check for the listener; Basalt can still load on its own.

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

### Permission System Upgrade and Rollback

Do not run the stock setup over the deployed Legion profile to force this
upgrade: it intentionally refuses to replace a different or unpinned version.
Rehearse in disposable Windows and WSL profiles first. For each existing
profile, stop new dispatch and finish active Pi sessions before changing the
extension. No Administrator or sudo is needed for the per-user package change.

1. Run `pi --version` and `pi list` in Windows and in native WSL separately.
   Record the package source, installed version, and user/project scope from
   each profile; check affected repositories for project-level overrides.
   If the starting version or scope differs from the reviewed baseline, stop
   and review it rather than assuming it is 54.1.0.
2. Follow the [Legion baseline and backup procedure](../LEGION-HARDENING-RUNBOOK.md#1-record-the-baseline-and-back-up).
   Separately copy the permission-specific files not covered by that procedure.
   Verify the snapshot includes the effective agent directory's `settings.json` and the affected
   projects' `.pi/settings.json`, existing global and project permission
   `config.json` / `config.local.json`, and agent definitions. Record which
   files were absent. Keep snapshots private and outside the checkout.
3. From a human terminal in each profile with the package installed at user
   scope, run the following and stop if either command fails. For a reviewed
   project-scope install, run the install from that trusted project with
   `--local` appended instead. Do not install into an additional scope.

   ```text
   pi install npm:@gotgenes/pi-permission-system@58.1.0
   pi list
   ```

4. Confirm the exact pin and unchanged policy files, then start a fresh Pi
   session. Check `/permission-system:settings path` and
   `/permission-system:rules`, normal allow/ask/deny behavior, that protected
   edits prompt for each call and deny without a human, and the new Bash path
   and skill-read decisions. Use inert fixtures, not live policy changes.
   See the [behavior notes](../../SAFETY-EXTENSIONS.md#permission-system-5810).
   Do not resume dispatch until the checks pass. Live Legion behavior is
   unverified until Muse records the evidence.
5. If any check fails, keep dispatch stopped and close the test Pi sessions.
   For the reviewed 54.1.0 baseline, run the following in the same profile and
   scope (again, add `--local` only for the project install). Restore the
   backed-up settings and policy files to their original locations, then
   repeat `pi list` and rerun the baseline approval and denial checks in a
   fresh session before resuming dispatch.

   ```text
   pi install npm:@gotgenes/pi-permission-system@54.1.0
   pi list
   ```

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

## 3. Configuration Backup & Upgrade Rollback (Prompt 12)

Before an upgrade, record the expected Windows/WSL revision and installed artifact versions or hashes. Use `scripts/config_backup.py` to make separate Windows and WSL config backups on WSL ext4, outside the checkout. These are private, unencrypted config snapshots, not full machine backups. Inspect the source files for embedded secrets and do not share the backups.

Follow the [Legion acceptance checklist](https://github.com/sumoward/pi-legion-setup/blob/main/docs/LEGION-HARDENING-RUNBOOK.md): rehearse restore into disposable homes, check a fresh clone, change one component, re-run the same benchmark, then exercise rollback and reboot. Verify the intended backend's health before dispatching work. Restore behavior is fixture-tested; Muse's 2026-12-20 report records no live rehearsal.

PR #12 adds pre-change backups to Windows backend switching and to Windows/WSL setup before config writes. A failed switch backup stops the change. See the [autostart guide](https://github.com/sumoward/pi-legion-setup/blob/main/docs/AUTOSTART.md) and [backend runbook](https://github.com/sumoward/pi-legion-setup/blob/main/docs/BACKEND-PROFILE-RUNBOOK.md); startup was verified on 29 December 2026, but backup and restore were not.
