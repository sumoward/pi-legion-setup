#!/usr/bin/env bash
# Idempotent user-systemd installer for the switchboard services (SB-22).
# Pattern: wsl/install-systemd-autostart.sh. No machine or tailnet names:
# the checkout path is substituted into the units at install time.
#
# Installs and enables:
#   - pi-switchboard.service (gateway, loopback 8793)
#   - pi-speech.service (speech engine, loopback 8794; enable skipped
#     until ~/.local/bin/pi-speech and ~/.local/share/pi-speech exist)
# The device token and the engine's own token are generated once into
# ~/.config/switchboard/ (chmod 600) and kept afterwards.
#
# Usage:
#   bash switchboard/install.sh [--dry-run]
#   bash switchboard/install.sh --uninstall [--dry-run]
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
UNIT_SRC="${REPO_DIR}/supervisor/systemd"
UNIT_DST="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
CONFIG_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/switchboard"
ENV_FILE="${CONFIG_DIR}/switchboard.env"
SPEECH_ENV_FILE="${CONFIG_DIR}/pi-speech.env"
UNITS=("pi-switchboard.service" "pi-speech.service")

DRY_RUN=0
UNINSTALL=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run) DRY_RUN=1; shift ;;
    --uninstall) UNINSTALL=1; shift ;;
    -h|--help) sed -n '2,16p' "$0"; exit 0 ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
  esac
done

# Why a service cannot run yet, or nothing when it can.
missing_for() {
  case "$1" in
    pi-switchboard.service)
      # websockets.asyncio.server came with version 13; older ones fail.
      /usr/bin/python3 -c 'import websockets.asyncio.server' >/dev/null 2>&1 ||
        if command -v pacman >/dev/null 2>&1; then
          echo "websockets 13 or newer is missing: sudo pacman -S python-websockets"
        else
          echo "websockets 13 or newer is missing: sudo apt-get install python3-websockets"
        fi ;;
    pi-speech.service)
      [[ -x "$HOME/.local/bin/pi-speech" && -d "$HOME/.local/share/pi-speech" ]] ||
        echo "speech engine not linked: see docs/SWITCHBOARD.md" ;;
  esac
}

make_token() {
  local file="$1" name="$2"
  if grep -qE "^${name}=.+" "$file" 2>/dev/null; then
    echo "ENV_FILE=${file} exists (token kept)"
    return
  fi
  # A last line without its newline would swallow the token.
  if [[ -s "$file" && -n "$(tail -c1 "$file")" ]]; then echo >> "$file"; fi
  (umask 077; python3 -c 'import secrets, sys; print(sys.argv[1] + "=" + secrets.token_urlsafe(32))' "$name" >> "$file")
  chmod 600 "$file"
  echo "ENV_FILE=${file} created (token generated, not shown)"
}

has_user_systemd() {
  command -v systemctl >/dev/null 2>&1 && systemctl --user list-units >/dev/null 2>&1
}

if (( UNINSTALL )); then
  if (( DRY_RUN )); then
    echo "DRY_RUN=1 UNINSTALL would remove from ${UNIT_DST}: ${UNITS[*]}"
    echo "DRY_RUN=1 would keep: ${ENV_FILE} and ${SPEECH_ENV_FILE}"
    exit 0
  fi
  for u in "${UNITS[@]}"; do
    if has_user_systemd; then
      systemctl --user disable --now "$u" >/dev/null 2>&1 || true
    fi
    rm -f "${UNIT_DST}/${u}"
    echo "UNINSTALLED=${u}"
  done
  if has_user_systemd; then
    systemctl --user daemon-reload >/dev/null 2>&1 || true
  fi
  echo "TOKEN_KEPT=${ENV_FILE} ${SPEECH_ENV_FILE}"
  echo "LINGER=PRESERVED (unchanged so other user services keep running)"
  exit 0
fi

for u in "${UNITS[@]}"; do
  if [[ ! -f "${UNIT_SRC}/${u}" ]]; then
    echo "Missing unit template: ${UNIT_SRC}/${u}" >&2
    exit 1
  fi
done

if (( DRY_RUN )); then
  echo "DRY_RUN=1 UNIT_DST=${UNIT_DST} UNITS=${UNITS[*]} REPO_DIR=${REPO_DIR}"
  for f in "$ENV_FILE" "$SPEECH_ENV_FILE"; do
    if [[ -s "$f" ]]; then
      echo "DRY_RUN=1 ENV_FILE=${f} exists (token kept)"
    else
      echo "DRY_RUN=1 would create ${f} with a fresh token (chmod 600)"
    fi
  done
  for u in "${UNITS[@]}"; do
    why="$(missing_for "$u")"
    [[ -z "$why" ]] || echo "DRY_RUN=1 would not enable ${u}: ${why}"
  done
  exit 0
fi

mkdir -p "$UNIT_DST" "$CONFIG_DIR"

make_token "$ENV_FILE" SWITCHBOARD_DEVICE_TOKEN
make_token "$SPEECH_ENV_FILE" VOICE_TOKEN

# Copy each unit with the checkout path substituted. A cmp guard keeps
# the second run from rewriting identical files (mtime and bytes stay).
changed=" "
for u in "${UNITS[@]}"; do
  dst="${UNIT_DST}/${u}"
  tmp="${dst}.tmp"
  sed "s|__REPO_DIR__|${REPO_DIR}|g" "${UNIT_SRC}/${u}" > "$tmp"
  if [[ -f "$dst" ]] && cmp -s "$tmp" "$dst"; then
    rm -f "$tmp"
    echo "UNIT=${u} unchanged (skipped)"
  else
    mv "$tmp" "$dst"
    changed+="${u} "
    echo "UNIT=${u} installed"
  fi
done

if ! has_user_systemd; then
  echo "SYSTEMD_USER=UNAVAILABLE (units copied to ${UNIT_DST}; enable user systemd for boot)"
  exit 0
fi

systemctl --user daemon-reload
failed=0
gateway=0
for u in "${UNITS[@]}"; do
  why="$(missing_for "$u")"
  if [[ -n "$why" ]]; then
    echo "UNIT=${u} enable skipped (${why})"
    # Typing works without speech; nothing works without the gateway.
    [[ "$u" != pi-switchboard.service ]] || failed=1
    continue
  fi
  systemctl --user enable --now "$u" >/dev/null 2>&1 || true
  if [[ "$changed" == *" ${u} "* ]]; then   # a running service needs the new unit
    systemctl --user restart "$u" >/dev/null 2>&1 || true
  fi
  st="$(systemctl --user is-active "$u" 2>/dev/null || echo inactive)"
  echo "UNIT=${u} active=${st}"
  [[ "$st" == active ]] || failed=1
  [[ "$u" != pi-switchboard.service ]] || gateway=1
done

if command -v loginctl >/dev/null 2>&1; then
  user="${USER:-$(whoami)}"
  linger="$(loginctl show-user "$user" -p Linger --value 2>/dev/null || echo unknown)"
  if [[ "$linger" != "yes" ]]; then
    loginctl enable-linger "$user" >/dev/null 2>&1 || true
    linger="$(loginctl show-user "$user" -p Linger --value 2>/dev/null || echo unknown)"
  fi
  echo "LINGER=${linger}"
fi

if (( gateway )) && command -v curl >/dev/null 2>&1; then
  if curl --noproxy '*' -fsS --max-time 2 --retry 8 --retry-delay 1 --retry-connrefused "http://127.0.0.1:8793/health" >/dev/null 2>&1; then
    echo "HEALTH_GATEWAY=OK"
  else
    echo "HEALTH_GATEWAY=DOWN"
    failed=1
  fi
fi
if (( failed )); then
  echo "Not everything started. See: journalctl --user -u pi-switchboard.service -u pi-speech.service -n 50" >&2
fi
exit "$failed"
