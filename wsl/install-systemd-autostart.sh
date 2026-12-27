#!/usr/bin/env bash
# Idempotent WSL2 user-systemd autostart installer/verifier for Pi Swarm services
# on Lenovo Legion (gaming-1, WSL2 Ubuntu). No sudo required.
#
# Installs and enables:
#   - pi-swarm-dashboard.service (loopback :8790 — history + /voice; skipped if pi-dashboard.service exists)
#   - pi-status-api.service      (loopback :8791 — read-only T3 status API)
# Optionally with --wall:
#   - pi-swarm-wall.service      (auto-recovers tmux session 'pi' on WSL boot/restart)
# Optionally with --peer-link:
#   - pi-peer-link.service + pi-peer-link.timer (Dell heartbeat probe; quiet no-op when off)
# Optionally with --with-supervisor:
#   - pi-supervisor.service + pi-supervisor.timer
#
# Usage:
#   bash wsl/install-systemd-autostart.sh [--wall] [--peer-link] [--backend ollama|basalt] [--with-supervisor] [--dry-run]
#   bash wsl/install-systemd-autostart.sh --check [--wall] [--peer-link] [--with-supervisor]
#   bash wsl/install-systemd-autostart.sh --uninstall [--wall] [--peer-link] [--all] [--dry-run]
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
UNIT_SRC="${REPO_ROOT}/supervisor/systemd"
UNIT_DST="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
CONFIG_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/pi-swarm"
ENV_FILE="${CONFIG_DIR}/autostart.env"
LOG_DIR="$HOME/pi-logs"

WITH_SUPERVISOR=0
WITH_WALL=0
WITH_PEER_LINK=0
BACKEND_PROFILE=""
CHECK_ONLY=0
DRY_RUN=0
UNINSTALL=0
UNINSTALL_ALL=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --with-supervisor) WITH_SUPERVISOR=1; shift ;;
    --wall) WITH_WALL=1; shift ;;
    --peer-link) WITH_PEER_LINK=1; shift ;;
    --backend)
      [[ $# -ge 2 ]] || { echo "--backend requires ollama or basalt" >&2; exit 2; }
      BACKEND_PROFILE="$2"; shift 2 ;;
    --check) CHECK_ONLY=1; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    --uninstall) UNINSTALL=1; shift ;;
    --all) UNINSTALL_ALL=1; shift ;;
    -h|--help)
      sed -n '2,18p' "$0"
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 2
      ;;
  esac
done

if [[ -n "$BACKEND_PROFILE" && "$BACKEND_PROFILE" != "ollama" && "$BACKEND_PROFILE" != "basalt" ]]; then
  echo "Unsupported --backend value: ${BACKEND_PROFILE} (expected ollama or basalt)" >&2
  exit 2
fi

if (( CHECK_ONLY && UNINSTALL )); then
  echo "Cannot combine --check and --uninstall; use --uninstall --dry-run to preview removal." >&2
  exit 2
fi
if (( UNINSTALL_ALL && ! UNINSTALL )); then
  echo "--all requires --uninstall." >&2
  exit 2
fi

UNITS=()
ENABLE_UNITS=()
if [[ -f "${UNIT_DST}/pi-dashboard.service" ]]; then
  SKIP_DASHBOARD=1
else
  SKIP_DASHBOARD=0
  UNITS+=("pi-swarm-dashboard.service")
  ENABLE_UNITS+=("pi-swarm-dashboard.service")
fi
UNITS+=("pi-status-api.service")
ENABLE_UNITS+=("pi-status-api.service")
if (( WITH_WALL )); then
  UNITS+=("pi-swarm-wall.service")
  ENABLE_UNITS+=("pi-swarm-wall.service")
fi
if (( WITH_PEER_LINK )); then
  UNITS+=("pi-peer-link.service" "pi-peer-link.timer")
  ENABLE_UNITS+=("pi-peer-link.timer")
fi
if (( WITH_SUPERVISOR )); then
  UNITS+=("pi-supervisor.service" "pi-supervisor.timer")
  ENABLE_UNITS+=("pi-supervisor.timer")
fi

has_user_systemd() {
  command -v systemctl >/dev/null 2>&1 && systemctl --user list-units >/dev/null 2>&1
}

health_responds() {
  curl --noproxy '*' -fsS --max-time 2 "$1" >/dev/null 2>&1
}

probe_health() {
  local name="$1" url="$2"
  if health_responds "$url"; then
    echo "HEALTH_${name}=OK"
  else
    echo "HEALTH_${name}=DOWN"
  fi
}

if (( UNINSTALL )); then
  REMOVE_UNITS=()
  if (( UNINSTALL_ALL )); then
    REMOVE_UNITS=("pi-swarm-dashboard.service" "pi-status-api.service" "pi-swarm-wall.service" "pi-peer-link.timer" "pi-peer-link.service")
  elif (( WITH_WALL || WITH_PEER_LINK )); then
    if (( WITH_WALL )); then
      REMOVE_UNITS+=("pi-swarm-wall.service")
    fi
    if (( WITH_PEER_LINK )); then
      REMOVE_UNITS+=("pi-peer-link.timer" "pi-peer-link.service")
    fi
  else
    REMOVE_UNITS=("pi-swarm-dashboard.service")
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
  CHECK_UNITS=("${ENABLE_UNITS[@]}")
  if (( SKIP_DASHBOARD )); then
    CHECK_UNITS=("pi-dashboard.service" "${CHECK_UNITS[@]}")
  fi
  if (( ! WITH_WALL )) && [[ -f "${UNIT_DST}/pi-swarm-wall.service" ]]; then
    CHECK_UNITS+=("pi-swarm-wall.service")
  fi
  if (( ! WITH_PEER_LINK )) && [[ -f "${UNIT_DST}/pi-peer-link.timer" ]]; then
    CHECK_UNITS+=("pi-peer-link.timer")
  fi
  if has_user_systemd; then
    for u in "${CHECK_UNITS[@]}"; do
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
  if command -v systemctl >/dev/null 2>&1; then
    ssh_unit=""
    for cand in ssh.service sshd.service; do
      if systemctl list-unit-files "$cand" 2>/dev/null | grep -q "$cand"; then
        ssh_unit="$cand"
        break
      fi
    done
    if [[ -n "$ssh_unit" ]]; then
      ssh_act="$(systemctl is-active "$ssh_unit" 2>/dev/null || echo inactive)"
      ssh_en="$(systemctl is-enabled "$ssh_unit" 2>/dev/null || echo disabled)"
      echo "SSHD_SYSTEMD=${ssh_unit} active=${ssh_act} enabled=${ssh_en}"
    fi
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
  echo "DRY_RUN=1 UNIT_DST=${UNIT_DST} UNITS=${UNITS[*]} SKIP_DASHBOARD=${SKIP_DASHBOARD} BACKEND=${BACKEND_PROFILE:-unchanged}"
  exit 0
fi

mkdir -p "$UNIT_DST" "$LOG_DIR"
if [[ -n "$BACKEND_PROFILE" ]]; then
  mkdir -p "$CONFIG_DIR"
  if [[ -f "$ENV_FILE" ]]; then
    grep -v '^PI_LOCAL_PROFILE=' "$ENV_FILE" > "${ENV_FILE}.tmp" || true
    printf 'PI_LOCAL_PROFILE=%s\n' "$BACKEND_PROFILE" >> "${ENV_FILE}.tmp"
    mv "${ENV_FILE}.tmp" "$ENV_FILE"
  else
    printf 'PI_LOCAL_PROFILE=%s\n' "$BACKEND_PROFILE" > "$ENV_FILE"
  fi
  echo "AUTOSTART_ENV=${ENV_FILE} PI_LOCAL_PROFILE=${BACKEND_PROFILE}"
fi
if (( SKIP_DASHBOARD )); then
  echo "UNIT=pi-swarm-dashboard.service skipped (pi-dashboard.service already installed on :8790)"
fi
for u in "${UNITS[@]}"; do
  cp "${UNIT_SRC}/${u}" "${UNIT_DST}/${u}"
done

if ! has_user_systemd; then
  echo "SYSTEMD_USER=UNAVAILABLE (units copied to ${UNIT_DST}; enable systemd=true in /etc/wsl.conf)"
  exit 0
fi

systemctl --user daemon-reload
for u in "${ENABLE_UNITS[@]}"; do
  case "$u" in
    pi-swarm-dashboard.service) port=8790 ;;
    pi-status-api.service) port=8791 ;;
    *) port= ;;
  esac
  if [[ -n "$port" ]] && ! systemctl --user is-active --quiet "$u" 2>/dev/null &&
      health_responds "http://127.0.0.1:${port}/api/health"; then
    systemctl --user enable "$u" >/dev/null 2>&1 || true
    echo "UNIT=${u} enabled_for_boot (start skipped: port ${port} already served)"
    continue
  fi
  systemctl --user enable --now "$u" >/dev/null 2>&1 || true
  if [[ "$u" == "pi-swarm-wall.service" && -n "$BACKEND_PROFILE" ]]; then
    systemctl --user restart "$u" >/dev/null 2>&1 || true
  fi
  st="$(systemctl --user is-active "$u" 2>/dev/null || echo inactive)"
  echo "UNIT=${u} active=${st}"
done
if [[ -n "$BACKEND_PROFILE" && "$WITH_WALL" -eq 0 ]] &&
    systemctl --user is-active --quiet pi-swarm-wall.service 2>/dev/null; then
  systemctl --user restart pi-swarm-wall.service >/dev/null 2>&1 || true
  echo "UNIT=pi-swarm-wall.service restarted (backend=${BACKEND_PROFILE})"
fi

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
