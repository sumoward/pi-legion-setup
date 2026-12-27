#!/usr/bin/env bash
# Idempotent WSL2 user-systemd autostart installer/verifier for Pi Swarm services
# on Lenovo Legion (gaming-1, WSL2 Ubuntu). No sudo required.
#
# Installs and enables:
#   - pi-swarm-dashboard.service (loopback :8790 — history + /voice)
#   - pi-status-api.service      (loopback :8791 — read-only T3 status API)
# Optionally with --with-supervisor:
#   - pi-supervisor.service + pi-supervisor.timer
#
# Usage:
#   bash wsl/install-systemd-autostart.sh [--with-supervisor] [--check] [--dry-run] [--uninstall [--all]]
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
UNIT_SRC="${REPO_ROOT}/supervisor/systemd"
UNIT_DST="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
LOG_DIR="$HOME/pi-logs"

WITH_SUPERVISOR=0
CHECK_ONLY=0
DRY_RUN=0
UNINSTALL=0
UNINSTALL_ALL=0

for arg in "$@"; do
  case "$arg" in
    --with-supervisor) WITH_SUPERVISOR=1 ;;
    --check) CHECK_ONLY=1 ;;
    --dry-run) DRY_RUN=1 ;;
    --uninstall) UNINSTALL=1 ;;
    --all) UNINSTALL_ALL=1 ;;
    -h|--help)
      sed -n '2,15p' "$0"
      exit 0
      ;;
    *)
      echo "Unknown option: $arg" >&2
      exit 2
      ;;
  esac
done

UNITS=("pi-swarm-dashboard.service" "pi-status-api.service")
ENABLE_UNITS=("pi-swarm-dashboard.service" "pi-status-api.service")
if (( WITH_SUPERVISOR )); then
  UNITS+=("pi-supervisor.service" "pi-supervisor.timer")
  ENABLE_UNITS+=("pi-supervisor.timer")
fi

has_user_systemd() {
  command -v systemctl >/dev/null 2>&1 && systemctl --user list-units >/dev/null 2>&1
}

probe_health() {
  local name="$1" url="$2"
  if command -v curl >/dev/null 2>&1 && curl --noproxy '*' -fsS --max-time 2 "$url" >/dev/null 2>&1; then
    echo "HEALTH_${name}=OK"
  else
    echo "HEALTH_${name}=DOWN"
  fi
}

if (( UNINSTALL )); then
  REMOVE_UNITS=("pi-swarm-dashboard.service")
  if (( UNINSTALL_ALL )); then
    REMOVE_UNITS+=("pi-status-api.service")
  fi
  if (( DRY_RUN )); then
    echo "DRY_RUN=1 UNINSTALL=${REMOVE_UNITS[*]}"
    exit 0
  fi
  for u in "${REMOVE_UNITS[@]}"; do
    if has_user_systemd; then
      systemctl --user disable --now "$u" >/dev/null 2>&1 || true
    fi
    rm -f "${UNIT_DST}/${u}"
    echo "UNINSTALLED=${u}"
  done
  if has_user_systemd; then
    systemctl --user daemon-reload >/dev/null 2>&1 || true
  fi
  echo "LINGER=PRESERVED (unchanged so other user services keep running)"
  exit 0
fi

if (( CHECK_ONLY )); then
  if has_user_systemd; then
    for u in "${ENABLE_UNITS[@]}"; do
      st="$(systemctl --user is-active "$u" 2>/dev/null || echo inactive)"
      en="$(systemctl --user is-enabled "$u" 2>/dev/null || echo disabled)"
      echo "UNIT=${u} active=${st} enabled=${en}"
    done
  else
    echo "SYSTEMD_USER=UNAVAILABLE"
  fi
  if command -v loginctl >/dev/null 2>&1; then
    linger="$(loginctl show-user "${USER:-$(whoami)}" -p Linger --value 2>/dev/null || echo unknown)"
    echo "LINGER=${linger}"
  fi
  probe_health "DASHBOARD_8790" "http://127.0.0.1:8790/api/health"
  probe_health "STATUS_API_8791" "http://127.0.0.1:8791/api/health"
  exit 0
fi

for u in "${UNITS[@]}"; do
  if [[ ! -f "${UNIT_SRC}/${u}" ]]; then
    echo "Missing unit template: ${UNIT_SRC}/${u}" >&2
    exit 1
  fi
done

if (( DRY_RUN )); then
  echo "DRY_RUN=1 UNIT_DST=${UNIT_DST} UNITS=${UNITS[*]}"
  exit 0
fi

mkdir -p "$UNIT_DST" "$LOG_DIR"
for u in "${UNITS[@]}"; do
  cp "${UNIT_SRC}/${u}" "${UNIT_DST}/${u}"
done

if ! has_user_systemd; then
  echo "SYSTEMD_USER=UNAVAILABLE (units copied to ${UNIT_DST}; enable systemd=true in /etc/wsl.conf)"
  exit 0
fi

systemctl --user daemon-reload
for u in "${ENABLE_UNITS[@]}"; do
  systemctl --user enable --now "$u" >/dev/null 2>&1 || true
  st="$(systemctl --user is-active "$u" 2>/dev/null || echo inactive)"
  echo "UNIT=${u} active=${st}"
done

if command -v loginctl >/dev/null 2>&1; then
  linger="$(loginctl show-user "${USER:-$(whoami)}" -p Linger --value 2>/dev/null || echo unknown)"
  if [[ "$linger" != "yes" ]]; then
    loginctl enable-linger "${USER:-$(whoami)}" >/dev/null 2>&1 || true
    linger="$(loginctl show-user "${USER:-$(whoami)}" -p Linger --value 2>/dev/null || echo unknown)"
  fi
  echo "LINGER=${linger}"
fi

# Give freshly started Python HTTP listeners a brief moment before probing.
sleep 1
probe_health "DASHBOARD_8790" "http://127.0.0.1:8790/api/health"
probe_health "STATUS_API_8791" "http://127.0.0.1:8791/api/health"
