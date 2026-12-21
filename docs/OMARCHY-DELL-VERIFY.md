# Omarchy surface: Dell verification record

Queue item (g), 2026-12-21. Surface design: `docs/OMARCHY-SURFACE.md`;
plugin: `plugins/omarchy-pi-swarm/` (Service.qml, BarWidget.qml,
config/bindings.{lua,conf}, config/menu.json, FT theme).

## Status 2026-12-21 ~23:10 GMT: on-Dell verification BLOCKED, static verified

The Dell (`omarchy-dell`, <dell-tailnet-ip>, user `sumom`) was offline:
Legion `tailscale status` reported `offline, last seen 20m ago` at
~23:12 GMT, and SSH over the tailnet could not connect. This matches
Brian being about to run `omarchy update` (6 updates incl. kernel)
and reboot that night; T3 phone pairing had completed ~22:41, so the
machine was healthy shortly before. Per instructions the Dell was
skipped rather than chased, and no sudo was assumed. **QML rendering,
hotkeys and notifications on the real Omarchy shell therefore remain
UNVERIFIED** — the checks below are the exact list to run when it is
back. Nothing here claims on-device proof that did not happen.

## Static verification done off-Dell (2026-12-21)

- `tests/test_omarchy_surface.py`: **17 tests, OK** (stdlib unittest).
  Covers status normalisation (idle/running/blocked/unknown — dead
  API is `unknown`, never fake `idle`), transition notifications
  (done/blocked/PR-ready/eval-fail, first poll silent, DND
  respected), hotkey/menu/CLI verb parity, read-only rule (no
  merge/approve/dispatch/stop/kill/spend verbs anywhere), FT-token
  -only colours in QML.
- Hotkey plane (audit-first, install never edits bindings):
  Super+Ctrl+Shift+S panel, Super+Ctrl+Shift+Alt+S workspace,
  Super+Ctrl+Shift+D dashboard, Super+Ctrl+Shift+Q queue;
  Super+Shift+Ctrl+A (Omarchy default-agent) untouched.
- Notifications: `notify-send --app-name="Pi Swarm"`, per-kind
  synchronous hint, urgent only for blocked/eval-fail, actions only
  open dashboard/panel, Omarchy DND suppresses entirely.

## On-Dell checklist (run when the Dell is back; no sudo needed)

1. `tailscale status` on Legion/Muse shows `omarchy-dell` online;
   `ssh sumom@omarchy-dell hostname` works. Confirm the update
   landed: `uname -r` (new kernel) and no pending `omarchy update`.
2. Plugin present + enabled: `ls ~/.config/omarchy/plugins/` (or the
   path `install.sh` used) contains `omarchy-pi-swarm`; bar pill
   visible with FT styling (salmon/ink/claret), text like
   `Pi idle` / `Pi running · q2`.
3. QML loads clean: `omarchy-shell` log/journal shows no QML errors
   for `io.github.sumoward.pi-swarm`; Service.qml poller running
   (status changes without restarting the shell).
4. Hotkeys: run the audit first —
   `omarchy-pi-swarm hotkeys --audit ~/.config/hypr/bindings.lua`
   (or `bindings.conf`) exits 0 — then press each of the four
   Super+Ctrl+Shift combos and confirm panel/workspace/dashboard/
   queue-notification. Confirm Super+Shift+Ctrl+A still launches
   the default agent (Antigravity).
5. Notifications: trigger a transition (or
   `omarchy-pi-swarm notify --kind blocked --title test --body test`)
   → notification appears, stacks/replaces by kind, Open-dashboard
   action works; enable Omarchy DND and confirm suppression.
6. Dead-API honesty: stop/point away the status API → pill shows
   `unknown` with the error, never `idle`, shell does not crash.
7. Record results (pass/fail per item, kernel version, Omarchy
   version) back into this file with the date; only then drop the
   UNVERIFIED labels in `docs/OMARCHY-SURFACE.md`.
