#!/usr/bin/env bash
# Idempotent user-systemd installer for the switchboard services (SB-22).
# Pattern: wsl/install-systemd-autostart.sh. No machine or tailnet names:
# the checkout path is substituted into the units at install time.
#
# Installs and enables:
#   - pi-switchboard.service (gateway, loopback 8793)
#   - pi-speech.service (speech engine; enable skipped when the binary
#     is not on PATH)
# The device token is generated once into
# ~/.config/switchboard/switchboard.env (chmod 600) and kept afterwards.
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
LOG_DIR="$HOME/pi-logs"
UNITS=("pi-switchboard.service" "pi-speech.service")

DRY_RUN=0
UNINSTALL=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run) DRY_RUN=1; shift ;;
    --uninstall) UNINSTALL=1; shift ;;
    -h|--help) sed -n '2,15p' "$0"; exit 0 ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
  esac
done

has_user_systemd() {
  command -v systemctl >/dev/null 2>&1 && systemctl --user list-units >/dev/null 2>&1
}

if (( UNINSTALL )); then
  if (( DRY_RUN )); then
    echo "DRY_RUN=1 UNINSTALL would remove from ${UNIT_DST}: ${UNITS[*]}"
    echo "DRY_RUN=1 would keep: ${ENV_FILE} and ${LOG_DIR}"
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
  echo "TOKEN_KEPT=${ENV_FILE}"
  echo "LOGS_KEPT=${LOG_DIR}"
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
  if [[ -f "$ENV_FILE" ]]; then
    echo "DRY_RUN=1 ENV_FILE=${ENV_FILE} exists (token kept)"
  else
    echo "DRY_RUN=1 would create ${ENV_FILE} with a fresh token (chmod 600)"
  fi
  exit 0
fi

mkdir -p "$UNIT_DST" "$CONFIG_DIR" "$LOG_DIR"

if [[ -f "$ENV_FILE" ]]; then
  echo "ENV_FILE=${ENV_FILE} exists (token kept)"
else
  token="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
  (umask 077; printf 'SWITCHBOARD_DEVICE_TOKEN=%s\nVOICE_TOKEN=%s\n' "$token" "$token" > "$ENV_FILE")
  chmod 600 "$ENV_FILE"
  unset token
  echo "ENV_FILE=${ENV_FILE} created (token generated, not shown)"
fi

# Copy each unit with the checkout path substituted. A cmp guard keeps
# the second run from rewriting identical files (mtime and bytes stay).
for u in "${UNITS[@]}"; do
  dst="${UNIT_DST}/${u}"
  tmp="${dst}.tmp"
  sed "s|__REPO_DIR__|${REPO_DIR}|g" "${UNIT_SRC}/${u}" > "$tmp"
  if [[ -f "$dst" ]] && cmp -s "$tmp" "$dst"; then
    rm -f "$tmp"
    echo "UNIT=${u} unchanged (skipped)"
  else
    mv "$tmp" "$dst"
    echo "UNIT=${u} installed"
  fi
done

if ! has_user_systemd; then
  echo "SYSTEMD_USER=UNAVAILABLE (units copied to ${UNIT_DST}; enable user systemd for boot)"
  exit 0
fi

systemctl --user daemon-reload
for u in "${UNITS[@]}"; do
  if [[ "$u" == "pi-speech.service" ]] && ! command -v pi-speech >/dev/null 2>&1; then
    echo "UNIT=${u} enable skipped (pi-speech binary not on PATH)"
    continue
  fi
  systemctl --user enable --now "$u" >/dev/null 2>&1 || true
  st="$(systemctl --user is-active "$u" 2>/dev/null || echo inactive)"
  echo "UNIT=${u} active=${st}"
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

if command -v curl >/dev/null 2>&1; then
  if curl --noproxy '*' -fsS --max-time 2 "http://127.0.0.1:8793/health" >/dev/null 2>&1; then
    echo "HEALTH_GATEWAY=OK"
  else
    echo "HEALTH_GATEWAY=DOWN"
  fi
fi
