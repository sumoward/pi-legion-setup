#!/usr/bin/env bash
# Native Linux setup for Pi Legion Swarm (no Windows/WSL required).
# Usage: ./linux/setup.sh [--check] [--yes] [--skip-ollama]
set -euo pipefail
CHECK=0; YES=0; SKIP_OLLAMA=0; PI_VERSION="${PI_VERSION:-1.10.0}"
for a in "$@"; do case "$a" in
  --check) CHECK=1;; --yes|-y) YES=1;; --skip-ollama) SKIP_OLLAMA=1;;
  -h|--help) sed -n '2,4p' "$0"; exit 0;; *) echo "Unknown option: $a" >&2; exit 2;; esac; done
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
say(){ printf '%s\n' "$*"; }
need(){ command -v "$1" >/dev/null 2>&1; }
missing=()
for c in git tmux curl node npm; do need "$c" || missing+=("$c"); done
if [ "${#missing[@]}" -gt 0 ]; then
  say "Missing: ${missing[*]}"
  if [ "$CHECK" = 1 ]; then say "Check only: nothing installed."; exit 1; fi
  if [ "$YES" != 1 ]; then read -r -p "Install missing packages with sudo? [y/N] " r; [ "$r" = y ] || [ "$r" = Y ] || exit 1; fi
  if need apt-get; then sudo apt-get update && sudo apt-get install -y git tmux curl nodejs npm
  elif need dnf; then sudo dnf install -y git tmux curl nodejs npm
  elif need pacman; then sudo pacman -Sy --noconfirm git tmux curl nodejs npm
  else echo "No apt/dnf/pacman found; install git tmux curl node npm manually." >&2; exit 1; fi
fi
say "git: $(git --version)"; say "tmux: $(tmux -V)"; say "node: $(node --version)"
if [ "$CHECK" = 1 ]; then
  need pi && say "pi: $(pi --version 2>/dev/null || echo present)" || say "pi: not installed (setup would install @earendil-works/pi-coding-agent@$PI_VERSION)"
  curl -fsS --max-time 3 http://localhost:11434/api/tags >/dev/null 2>&1 && say "ollama: reachable at localhost:11434" || say "ollama: not reachable (setup can install it, or use --skip-ollama)"
  say "Check only: nothing changed."; exit 0
fi
mkdir -p "$HOME/.npm-global/bin" "$HOME/.pi/agent" "$HOME/code"
export PATH="$HOME/.npm-global/bin:$PATH"
npm config set prefix "$HOME/.npm-global"
grep -q '.npm-global/bin' "$HOME/.bashrc" 2>/dev/null || echo 'export PATH="$HOME/.npm-global/bin:$PATH"' >> "$HOME/.bashrc"
if ! need pi || [ "$(pi --version 2>/dev/null || true)" != "$PI_VERSION" ]; then
  npm install -g "@earendil-works/pi-coding-agent@$PI_VERSION"
fi
# Swarm scripts (same orchestrator as the WSL path; it is plain bash + tmux)
install -m 0755 "$ROOT/wsl/pi-swarm.sh" "$HOME/pi-swarm.sh"
install -m 0755 "$ROOT/wsl/pi-worktree.sh" "$HOME/pi-worktree.sh"
[ -f "$ROOT/config/models.wsl.json" ] && cp "$ROOT/config/models.wsl.json" "$HOME/.pi/agent/models.json"
for f in model-fallback.json damage-control-rules.yaml; do
  [ -f "$ROOT/config/$f" ] && cp "$ROOT/config/$f" "$HOME/.pi/agent/$f" || true
done
if [ "$SKIP_OLLAMA" != 1 ] && ! curl -fsS --max-time 3 http://localhost:11434/api/tags >/dev/null 2>&1; then
  if need ollama; then say "Ollama installed but not responding; start it with: ollama serve"
  else say "Installing Ollama (official installer)..."; curl -fsSL https://ollama.com/install.sh | sh; fi
fi
say "Done. Start the swarm with: ~/pi-swarm.sh start"
say "Local-only free mode inside Pi: /free"
