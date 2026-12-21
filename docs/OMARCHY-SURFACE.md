# Omarchy surface (queue item 7) — design

Glanceable Pi Swarm on the Dell Omarchy machine. The dashboard stays the
deep view; this surface answers "idle, running, or blocked — and what's
next?" without opening anything.

## Shape

```
swarm-history/status.py  /api/status   (existing, read-only, loopback/Tailscale)
        |
plugins/omarchy-pi-swarm/bin/omarchy-pi-swarm   (stdlib CLI, all logic, tested)
        |  watch: JSON lines (status + transition events), notifications
Service.qml  (headless singleton, one poller for the whole shell)
        |
BarWidget.qml  (bar pill + FT panel; open-only actions via CLI verbs)
```

Logic lives in the CLI, QML stays thin — the same pattern as Meeting HUD.
That keeps transitions, DND, hotkey audit and parity unit-testable off
the Dell, and means hotkey, menu, panel and terminal all run identical
verb implementations.

## Read-only rule (v1)

Plugins run **unsandboxed** inside `omarchy-shell` with the user's
permissions. So v1 has no write path at all: no merge, approve, dispatch,
stop, kill, spend, submit or delete verb, IPC method, panel button or
notification action. Notification/panel actions only open the dashboard
or panel. Tests assert the forbidden verbs are absent from the CLI,
hotkeys, menu and QML. If a future version adds actions, it needs its
own safety design first — not a quiet extra button.

## What it shows

From the existing status payload, normalized to one surface record:
state (`idle` / `running` / `blocked` / `pr_ready` / `queued` /
`unknown`), queue + claimed + blocked + PR-ready counts, current task
(title, model, free/paid lane), last handoff. A dead status API is
`unknown` with the error in the tooltip/panel, never a crashed widget
and never a fake "idle".

## Hotkeys, menu, CLI parity

Proposed on the Super+Ctrl plane, free-key audit first, existing
bindings never moved:

| Keys | Verb |
| --- | --- |
| Super+Ctrl+Shift+S | panel |
| Super+Ctrl+Shift+Alt+S | workspace |
| Super+Ctrl+Shift+D | dashboard |
| Super+Ctrl+Shift+Q | queue (status notification) |

`omarchy-pi-swarm hotkeys --audit ~/.config/hypr/bindings.lua` parses
`o.bind(...)` (Quattro) and `bindd =` (classic) lines, knows
Super+Shift+Ctrl+A is Omarchy's default-agent launcher, and exits
non-zero on conflict. Install never edits bindings. Menu entries
(`config/menu.json`) may only name CLI verbs — parity is tested, so the
three surfaces cannot drift.

## Notifications

Transition-based, from id-set diffs between polls: task **done**, new
**blocked** (including failed/rejected), **PR-ready**, factory
**eval-fail** (recorded failing eval evidence). First poll never
notifies, so starting the shell does not replay history. Sent via
`notify-send --app-name="Pi Swarm"` with a per-kind synchronous hint so
they stack/replace by sender+kind, urgent for blocked/eval-fail, with
Open-dashboard / Show-panel actions handled off the poll loop. Omarchy
DND (`omarchy-shell notifications isDnd`) suppresses sending entirely —
respected, not bypassed with critical urgency.

## FT theme + Herdr sync

`plugins/omarchy-pi-swarm/theme/financial-times.json` is the token
source of truth (salmon paper, ink, claret/teal, rule, serif display).
Plugin QML carries FT tokens only — a test rejects any other hex colour
in QML except Omarchy's own urgent/warning tokens. `theme/herdr.toml`
carries the same tokens for the Herdr view-wall so bar, panel and Herdr
match. Full Omarchy theme-directory mapping and Herdr key names are
UNVERIFIED until applied on the Dell.

## Default agent + agents panel

`omarchy-pi-swarm default-agent` prints the registration plan
(`omarchy default agent <name>`, or Setup > Defaults > Agent in the
Omarchy Menu; Super+Shift+Ctrl+A then launches it). `--apply` runs it
only with an explicit name, because picking a default may install that
agent first and whether `pi` is a registered name is UNVERIFIED on the
Dell. `omarchy-pi-swarm agents` emits the collectors-contract record
(`docs/AGENTS-PANEL.md` shape: collector/model/endpoint/collected_at/
data/error) as the usage feed; merging into Omarchy's own agents-panel
usage (`omarchy agent usage-update`) is UNVERIFIED until checked there.
`--write PATH` drops the feed JSON where a collector would.

## Workspace/layout

`omarchy-pi-swarm workspace` jumps to the dedicated named Hyprland
workspace `pi-swarm`; `config/workspace.conf` is the opt-in layout/rule
snippet (Herdr view-wall + dashboard + terminal). Window-rule matches
must be reviewed on the Dell before enabling.

## Marketplace prep

Manifest (schemaVersion 1, `io.github.sumoward.pi-swarm`, service +
bar-widget, settings schema), README with install/usage/removal, MIT
licence, `preview.svg` + `scripts/make-preview.sh`. Two gaps before
submission, stated plainly: the marketplace wants one plugin per repo
with root manifest/README/LICENSE/preview, so this directory must split
to its own repo; and a root `preview.png` must be rendered (script) or
screenshotted on real Omarchy (preferred). No submission is made by
this change.

## UNVERIFIED (Dell checklist)

1. QML loads in `omarchy-shell`; pill + panel render, vertical bar too.
2. `omarchy-shell io.github.sumoward.pi-swarm togglePanel` IPC works.
3. Proposed hotkeys are actually free on the Dell (run the audit there).
4. Notifications stack, actions open, DND suppresses.
5. FT theme-directory mapping; Herdr theme keys + sync.
6. Default-agent name registration; agents-panel usage merge.
7. Menu registration wiring; workspace window rules.
8. `omarchy plugin validate` passes; preview.png from a real screenshot.
