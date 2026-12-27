#!/usr/bin/env bash
# Idempotent boot-autostart setup & post-reboot verifier for Omarchy Dell
# (omarchy-dell, Latitude 5310, user sumom).
#
# Never invokes sudo silently; if a system-level service (such as tailscaled)
# is not enabled, prints the exact sudo command to run.
#
# Usage:
#   bash scripts/dell-omarchy-autostart.sh [--install | --verify | --dry-run]
set -euo pipefail

MODE="install"
for arg in "$@"; do
  case "$arg" in
    --install) MODE="install" ;;
    --verify)  MODE="verify" ;;
    --dry-run) MODE="dry-run" ;;
    -h|--help)
      sed -n '2,12p' "$0"
      exit 0
      ;;
    *)
      echo "Unknown option: $arg" >&2
      exit 2
      ;;
  esac
done

STATE_DIR="${XDG_STATE_HOME:-$HOME/.local/state}/omarchy-autostart"
LOG_FILE="${STATE_DIR}/latest.log"
USER_UNITS_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
HYPR_AUTOSTART="${XDG_CONFIG_HOME:-$HOME/.config}/hypr/autostart.conf"
AUTOSTART_LINES=()

log() {
  local level="$1" msg="$2"
  local ts line
  ts="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  line="[${ts}] [${level}] ${msg}"
  AUTOSTART_LINES+=("$line")
  echo "$line"
}

flush_log() {
  if [[ "$MODE" != "dry-run" ]]; then
    mkdir -p "$STATE_DIR"
    printf '%s\n' "${AUTOSTART_LINES[@]}" > "$LOG_FILE"
  fi
}
trap flush_log EXIT

log "INFO" "=== Omarchy Dell Autostart (${MODE}) User=${USER:-$(whoami)} Host=$(hostname 2>/dev/null || echo unknown) ==="

# 1. User linger (keeps user systemd units running across boot/logout; no sudo)
if command -v loginctl >/dev/null 2>&1; then
  linger="$(loginctl show-user "${USER:-$(whoami)}" -p Linger --value 2>/dev/null || echo unknown)"
  if [[ "$MODE" == "install" && "$linger" != "yes" ]]; then
    loginctl enable-linger "${USER:-$(whoami)}" >/dev/null 2>&1 || true
    linger="$(loginctl show-user "${USER:-$(whoami)}" -p Linger --value 2>/dev/null || echo unknown)"
  fi
  if [[ "$linger" == "yes" ]]; then
    log "PASS" "User systemd linger is enabled (Linger=yes)."
  else
    log "WARN" "User systemd linger is '${linger}'. Run: sudo loginctl enable-linger ${USER:-$(whoami)}"
  fi
else
  log "WARN" "loginctl not found; skipping linger check."
fi

# 2. System tailscaled check (read-only; never runs sudo automatically)
if command -v systemctl >/dev/null 2>&1; then
  ts_active="$(systemctl is-active tailscaled 2>/dev/null || echo inactive)"
  ts_enabled="$(systemctl is-enabled tailscaled 2>/dev/null || echo disabled)"
  if [[ "$ts_active" == "active" && "$ts_enabled" == "enabled" ]]; then
    log "PASS" "tailscaled is active and enabled on boot."
  else
    log "WARN" "tailscaled state: active=${ts_active}, enabled=${ts_enabled}. Run: sudo systemctl enable --now tailscaled"
  fi
else
  log "WARN" "systemctl not found; skipping systemd checks."
fi

# 3. Enable any installed user-level Omarchy / Herdr / Pi Swarm agent units
CANDIDATE_UNITS=(
  "omarchy-shell.service"
  "herdr.service"
  "pi-swarm-agent.service"
  "omarchy-pi-swarm.service"
)
FOUND_UNITS=0
if command -v systemctl >/dev/null 2>&1 && systemctl --user list-units >/dev/null 2>&1; then
  for unit in "${CANDIDATE_UNITS[@]}"; do
    if [[ -f "${USER_UNITS_DIR}/${unit}" ]] || systemctl --user list-unit-files "$unit" 2>/dev/null | grep -q "$unit"; then
      FOUND_UNITS=$((FOUND_UNITS + 1))
      if [[ "$MODE" == "install" ]]; then
        systemctl --user enable --now "$unit" >/dev/null 2>&1 || true
      fi
      st="$(systemctl --user is-active "$unit" 2>/dev/null || echo inactive)"
      en="$(systemctl --user is-enabled "$unit" 2>/dev/null || echo disabled)"
      log "INFO" "User unit ${unit}: active=${st} enabled=${en}"
    fi
  done
  if (( FOUND_UNITS == 0 )); then
    log "INFO" "No optional user agent units installed in ${USER_UNITS_DIR}; Omarchy desktop services autostart via Hyprland."
  fi
else
  log "WARN" "User systemd session unavailable."
fi

# 4. Check Hyprland autostart & installed Omarchy plugins (read-only, never clobbers bindings)
if [[ -f "$HYPR_AUTOSTART" ]]; then
  log "PASS" "Hyprland autostart config present: ${HYPR_AUTOSTART}"
else
  log "INFO" "No custom ${HYPR_AUTOSTART} found (Omarchy default Hyprland autostart applies)."
fi

PLUGIN_DIRS=(
  "${XDG_DATA_HOME:-$HOME/.local/share}/omarchy/plugins"
  "${XDG_CONFIG_HOME:-$HOME/.config}/omarchy/plugins"
)
PLUGIN_COUNT=0
for pdir in "${PLUGIN_DIRS[@]}"; do
  if [[ -d "$pdir" ]]; then
    while IFS= read -r entry; do
      [[ -n "$entry" ]] || continue
      PLUGIN_COUNT=$((PLUGIN_COUNT + 1))
      log "PASS" "Omarchy plugin detected: $(basename "$entry") (${pdir})"
    done < <(find "$pdir" -mindepth 1 -maxdepth 1 \( -type d -o -type l \) 2>/dev/null | sort)
  fi
done
log "INFO" "Total detected Omarchy plugins: ${PLUGIN_COUNT}"

if command -v pgrep >/dev/null 2>&1; then
  if pgrep -x omarchy-shell >/dev/null 2>&1 || pgrep -f quickshell >/dev/null 2>&1; then
    log "PASS" "Omarchy shell process is running."
  else
    log "INFO" "Omarchy shell process not detected in this shell (normal over non-graphical SSH)."
  fi
fi

log "INFO" "=== Omarchy Dell Autostart (${MODE}) Complete ==="
