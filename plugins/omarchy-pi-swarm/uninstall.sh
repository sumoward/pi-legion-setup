#!/bin/bash
# Remove the Pi Swarm Omarchy surface CLI + plugin. Hotkey lines you added
# to bindings.lua/conf are yours to remove (install never edited them).
set -euo pipefail

bin=$HOME/.local/bin/omarchy-pi-swarm
program=$HOME/.local/share/omarchy-pi-swarm/omarchy-pi-swarm
plugin=io.github.sumoward.pi-swarm

if [[ -L $bin && $(readlink -- "$bin") == "$program" ]]; then
  rm -f -- "$bin"
fi
rm -f -- "$program"
if command -v omarchy >/dev/null; then
  omarchy plugin remove "$plugin" || true
fi
echo "Removed Pi Swarm surface. Remove any Pi Swarm lines from your Hyprland bindings manually."
