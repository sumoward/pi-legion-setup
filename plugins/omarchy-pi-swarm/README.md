# omarchy-pi-swarm

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Omarchy](https://img.shields.io/badge/Omarchy-plugin-6C71C4.svg)](https://omarchy.org)

Read-only glanceable [Pi Swarm](https://github.com/sumoward/pi-legion-setup)
surface for Omarchy: bar widget + panel + service (Quickshell) showing
idle/running/blocked, queue count, current task and last handoff. The
dashboard stays the deep view.

**No merge, approve, dispatch, stop or spend actions — in v1 or by
accident.** The plugin runs unsandboxed inside `omarchy-shell`, so the
panel can only open the dashboard/workspace and refresh. Every verb in
`bin/omarchy-pi-swarm` is a read, an open, or a notification, and tests
enforce that.

![Pi Swarm panel preview](preview.svg)

## Features

- **Bar widget + panel + service** (`BarWidget.qml`, `Service.qml`): one
  headless service polls the read-only status API
  (`swarm-history/status.py`, `/api/status`); the pill shows
  `Pi running · q2`, click opens the FT panel, right-click the dashboard.
- **Hotkey/menu/CLI parity**: panel, dashboard, workspace, status, queue,
  blocked, PR-ready and handoffs are the same verbs everywhere
  (`config/bindings.lua`, `config/menu.json`, CLI). Proposed keys sit on
  the Super+Ctrl plane; `omarchy-pi-swarm hotkeys --audit <bindings>`
  reports conflicts first and existing bindings are never moved.
- **Notifications with actions** for done / blocked / PR-ready /
  eval-fail, stacked by sender (`Pi Swarm`, per-kind synchronous hint),
  suppressed while Omarchy DND is on. Actions only open the
  dashboard/panel. First poll never notifies.
- **Financial Times theme**: `theme/financial-times.json` tokens only in
  the plugin, plus a Herdr sync snippet (`theme/herdr.toml`).
- **Default-agent registration + agents feed**:
  `omarchy-pi-swarm default-agent` shows the `omarchy default agent`
  registration plan (`--apply` runs it); `omarchy-pi-swarm agents`
  prints the collectors-contract usage record for the agents panel.
- **Dedicated workspace**: `omarchy-pi-swarm workspace` jumps to the
  `pi-swarm` Hyprland workspace (`config/workspace.conf` snippet).
- **Waybar/tmux fallbacks**: `status --waybar`, `status --tmux`.

## Install

```bash
chmod +x install.sh uninstall.sh bin/omarchy-pi-swarm
./install.sh
# status API (from the pi-legion-setup checkout):
python3 swarm-history/status.py --serve   # 127.0.0.1:8791, read-only
omarchy-pi-swarm status
```

Then audit hotkeys before adding any line from `config/bindings.lua`:

```bash
omarchy-pi-swarm hotkeys --audit ~/.config/hypr/bindings.lua
```

Settings (`statusUrl`, `dashboardUrl`, `pollIntervalMs`, `notifications`,
`showWhenIdle`) live in the manifest schema / shell.json overrides. The
status URL must be loopback or Tailscale — the API has no auth, and the
CLI refuses anything else unless you explicitly pass `--allow-remote`.

## Usage

```bash
omarchy-pi-swarm status [--json|--waybar|--tmux]
omarchy-pi-swarm queue|handoffs|blocked|pr-ready [--json]
omarchy-pi-swarm panel|dashboard|workspace [--print]
omarchy-pi-swarm menu|hotkeys|agents|theme|default-agent
omarchy-pi-swarm watch [--interval 5] [--no-notify]
```

## Marketplace status

Marketplace-ready in shape — `manifest.json` (schemaVersion 1, namespaced
id, service + bar-widget), README, MIT `LICENSE`, `preview.svg` +
`scripts/make-preview.sh` — with two honest gaps before submission:

1. The marketplace wants **one plugin per public repo** with those files
   at the root; this plugin currently lives inside `pi-legion-setup`.
   Split it to its own repo (e.g. `sumoward/omarchy-pi-swarm`) to submit.
2. A root **`preview.png`** is required; render it with
   `scripts/make-preview.sh`, or better, screenshot the real panel on
   Omarchy. The PNG is not committed here (binary; generated on the Dell).

## UNVERIFIED

Not yet loaded on the Dell Omarchy machine: QML in `omarchy-shell`,
`togglePanel` IPC, menu registration, full Omarchy theme-directory
mapping, Herdr theme key names, the registered default-agent name, and
agents-panel usage merging. Each is labelled in place; verify on the
Dell and update this file with what actually worked.

## Tests

```bash
python3 -m unittest tests.test_omarchy_surface -v   # from repo root
```

## Removal

```bash
./uninstall.sh
```

Hotkey lines you added to your Hyprland bindings are removed manually —
install never edits them.
