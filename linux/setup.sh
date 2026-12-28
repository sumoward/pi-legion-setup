#!/usr/bin/env bash
# Native Linux setup for Pi Legion Swarm (no Windows/WSL required).
# Usage: ./linux/setup.sh [--check] [--yes] [--skip-ollama]
set -euo pipefail
CHECK=0; YES=0; SKIP_OLLAMA=0; PI_VERSION="${PI_VERSION:-1.12.0}"
for a in "$@"; do case "$a" in
  --check) CHECK=1;; --yes|-y) YES=1;; --skip-ollama) SKIP_OLLAMA=1;;
  -h|--help) sed -n '2,4p' "$0"; exit 0;; *) echo "Unknown option: $a" >&2; exit 2;; esac; done
if [[ ! "$PI_VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
  echo "PI_VERSION must be an exact x.y.z release." >&2; exit 2
fi
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PI_PREFIX="$HOME/.npm-global"
say(){ printf '%s\n' "$*"; }
need(){ command -v "$1" >/dev/null 2>&1; }
pinned_pi_installed(){
  [ -f "$PI_PREFIX/lib/node_modules/@earendil-works/pi-coding-agent/dist/cli.js" ] &&
    [ -x "$PI_PREFIX/bin/pi" ] &&
    [ "$("$PI_PREFIX/bin/pi" --version 2>/dev/null)" = "$PI_VERSION" ]
}
missing=()
for c in git tmux curl node npm bwrap socat jq; do need "$c" || missing+=("$c"); done
if ! need python3; then
  say "Missing: python3 (required for the pre-setup configuration backup). Install it before setup."
  exit 1
fi
if [ "$CHECK" != 1 ]; then
  python3 "$ROOT/scripts/config_backup.py" backup wsl --auto
fi
if [ "${#missing[@]}" -gt 0 ]; then
  say "Missing: ${missing[*]}"
  if [ "$CHECK" = 1 ]; then say "Check only: nothing installed."; exit 1; fi
  if [ "$YES" != 1 ]; then read -r -p "Install missing packages with sudo? [y/N] " r; [ "$r" = y ] || [ "$r" = Y ] || exit 1; fi
  if need apt-get; then sudo apt-get update && sudo apt-get install -y git tmux curl nodejs npm bubblewrap socat jq
  elif need dnf; then sudo dnf install -y git tmux curl nodejs npm bubblewrap socat jq
  elif need pacman; then sudo pacman -Sy --noconfirm git tmux curl nodejs npm bubblewrap socat jq
  else echo "No apt/dnf/pacman found; install git tmux curl node npm python3 bubblewrap socat jq manually." >&2; exit 1; fi
fi
say "git: $(git --version)"; say "tmux: $(tmux -V)"; say "node: $(node --version)"
if [ "$SKIP_OLLAMA" != 1 ] && ! curl -fsS --max-time 3 http://127.0.0.1:11434/api/tags >/dev/null 2>&1; then
  say "Ollama is not reachable at 127.0.0.1:11434. Provision the reviewed release separately, or use --skip-ollama."
  exit 1
fi
if [ "$CHECK" = 1 ]; then
  pinned_pi_installed && say "pi: $PI_VERSION in $PI_PREFIX" ||
    say "pi: setup would install @earendil-works/pi-coding-agent@$PI_VERSION in $PI_PREFIX"
  say "Check only: nothing changed."; exit 0
fi
mkdir -p "$PI_PREFIX/bin" "$HOME/.pi/agent/extensions" "$HOME/code"
export PATH="$PI_PREFIX/bin:$PATH"
npm config set prefix "$PI_PREFIX"
grep -q '.npm-global/bin' "$HOME/.bashrc" 2>/dev/null || echo 'export PATH="$HOME/.npm-global/bin:$PATH"' >> "$HOME/.bashrc"
if ! pinned_pi_installed; then
  npm install -g "@earendil-works/pi-coding-agent@$PI_VERSION"
fi
# Swarm scripts (same orchestrator as the WSL path; it is plain bash + tmux)
install -m 0755 "$ROOT/wsl/pi-swarm.sh" "$HOME/pi-swarm.sh"
install -m 0755 "$ROOT/wsl/pi-worktree.sh" "$HOME/pi-worktree.sh"
install -Dm 0644 "$ROOT/wsl/pi_local.py" "$HOME/.local/share/pi-swarm/wsl/pi_local.py"
install -Dm 0644 "$ROOT/wsl/pi_plan_gate.py" "$HOME/.local/share/pi-swarm/wsl/pi_plan_gate.py"
install -Dm 0644 "$ROOT/wsl/pi_git_guard.py" "$HOME/.local/share/pi-swarm/wsl/pi_git_guard.py"
install -Dm 0644 "$ROOT/wsl/pi_handoff.py" "$HOME/.local/share/pi-swarm/wsl/pi_handoff.py"
install -Dm 0644 "$ROOT/wsl/pi_build_gate.py" "$HOME/.local/share/pi-swarm/wsl/pi_build_gate.py"
install -Dm 0644 "$ROOT/wsl/pi_role_limits.mjs" "$HOME/.local/share/pi-swarm/wsl/pi_role_limits.mjs"
install -Dm 0644 "$ROOT/config/models.basalt.example.json" "$HOME/.local/share/pi-swarm/config/models.basalt.example.json"
cp "$ROOT/config/models.wsl.json" "$HOME/.pi/agent/models.json"
cp "$ROOT/config/model-fallback.json" "$HOME/.pi/agent/model-fallback.json"
rules="$HOME/.pi/damage-control-rules.yaml"
if [[ ! -e "$rules" && ! -L "$rules" ]]; then
  cp "$ROOT/config/damage-control-rules.yaml" "$rules"
fi
cp "$ROOT"/extensions/local-templates/*.ts "$HOME/.pi/agent/extensions/"
say "Done. Start the swarm with: PI_LOCAL_PROFILE=ollama ~/pi-swarm.sh start"
say "Fail-closed local-only launch: python3 wsl/pi_local.py ollama"
