#!/bin/bash
# Install the Pi Swarm Omarchy surface (read-only v1).
# - CLI to ~/.local/bin/omarchy-pi-swarm (refuses to overwrite strangers)
# - plugin via `omarchy plugin add` when available, else prints manual steps
# - hotkeys are NOT installed automatically: audit first, add free lines only
set -euo pipefail

root=$(realpath -- "$(dirname -- "${BASH_SOURCE[0]}")")
bin=$HOME/.local/bin/omarchy-pi-swarm
program=$HOME/.local/share/omarchy-pi-swarm/omarchy-pi-swarm
plugin=io.github.sumoward.pi-swarm

if [[ ( -e $bin || -L $bin ) && $(readlink -- "$bin" || true) != "$program" ]]; then
  printf 'Refusing to overwrite %s\n' "$bin" >&2
  exit 1
fi
mkdir -p -- "${bin%/*}" "${program%/*}"
staged=$(mktemp -- "${program%/*}/.omarchy-pi-swarm.XXXXXX")
trap 'rm -f -- "$staged"' EXIT
install -m 0755 -- "$root/bin/omarchy-pi-swarm" "$staged"
mv -fT -- "$staged" "$program"
trap - EXIT
if [[ ! -L $bin ]]; then ln -s -- "$program" "$bin"; fi

if command -v omarchy >/dev/null; then
  if [[ -e $HOME/.config/omarchy/plugins/$plugin ]]; then
    omarchy plugin enable "$plugin" || true
  else
    omarchy plugin add "$root" --enable --yes || \
      echo "Plugin add failed; see README manual steps." >&2
  fi
else
  echo "omarchy CLI not found: copy $root to ~/.config/omarchy/plugins/$plugin and rescan." >&2
fi

printf 'Installed Pi Swarm surface CLI: %s\n' "$bin"
echo "Next (manual, by design):"
echo "  1. Start the status API: python3 swarm-history/status.py --serve"
echo "  2. Audit hotkeys: $bin hotkeys --audit ~/.config/hypr/bindings.lua"
echo "  3. Add only free lines from config/bindings.lua, then hyprctl reload"
echo "  4. Default agent (optional): $bin default-agent  # check name first"
