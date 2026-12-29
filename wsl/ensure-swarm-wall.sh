#!/usr/bin/env bash
# Idempotent, self-healing tmux wall launcher & watchdog for Pi Swarm (WSL2 / Linux).
#
# Ensures tmux session 'pi' (wall + ops) is running against the configured local
# backend (ollama or basalt) without ever duplicating panes or killing an existing
# session. Safe to invoke concurrently from legion-autostart.ps1 and systemd.
#
# Usage:
#   bash wsl/ensure-swarm-wall.sh [--once | --watch | --check] \
#     [--backend ollama|basalt] [--wait-seconds N]
set -euo pipefail

export PATH="$HOME/.npm-global/bin:$HOME/.local/bin:$PATH:/usr/local/bin:/usr/bin:/bin"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENV_FILE="${XDG_CONFIG_HOME:-$HOME/.config}/pi-swarm/autostart.env"
if [[ -f "$ENV_FILE" ]]; then
  # shellcheck disable=SC1090
  source "$ENV_FILE"
fi

MODE="once"
BACKEND_EXPLICIT=0
BACKEND="${PI_LOCAL_PROFILE:-ollama}"
WAIT_SECONDS="${PI_WALL_BACKEND_WAIT_SEC:-90}"
WATCH_INTERVAL="${PI_WALL_WATCH_INTERVAL_SEC:-15}"
SESSION="${PI_TMUX_SESSION:-pi}"
CODE_DIR="${PI_CODE_DIR:-$HOME/code}"
STATE_DIR="${XDG_STATE_HOME:-$HOME/.local/state}/pi-swarm"
STOP_SENTINEL="${XDG_RUNTIME_DIR:-/tmp}/pi-swarm-wall-stopped-${USER:-$(id -u)}-${SESSION//[^A-Za-z0-9_.-]/_}"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --once) MODE="once"; shift ;;
    --watch) MODE="watch"; shift ;;
    --check) MODE="check"; shift ;;
    --backend)
      [[ $# -ge 2 ]] || { echo "--backend requires ollama or basalt" >&2; exit 2; }
      BACKEND="$2"; BACKEND_EXPLICIT=1; shift 2 ;;
    --wait-seconds)
      [[ $# -ge 2 ]] || { echo "--wait-seconds requires an integer" >&2; exit 2; }
      WAIT_SECONDS="$2"; shift 2 ;;
    -h|--help)
      sed -n '2,12p' "$0"
      exit 0 ;;
    *)
      echo "Unknown option: $1" >&2
      exit 2 ;;
  esac
done

resolve_backend() {
  if (( ! BACKEND_EXPLICIT )) && [[ -f "$ENV_FILE" ]]; then
    # shellcheck disable=SC1090
    source "$ENV_FILE"
    BACKEND="${PI_LOCAL_PROFILE:-ollama}"
  fi
  case "$BACKEND" in
    ollama)
      BACKEND_URL="http://127.0.0.1:11434/api/tags"
      BACKEND_MODEL="ollama/qwen3.5:9b"
      ;;
    basalt)
      BACKEND_URL="http://127.0.0.1:8080/health"
      BACKEND_MODEL="basalt/qwen4"
      ;;
    *)
      echo "Unsupported backend profile: ${BACKEND} (expected ollama or basalt)" >&2
      return 2
      ;;
  esac
}

resolve_backend || exit $?

if ! [[ "$WAIT_SECONDS" =~ ^[0-9]+$ ]]; then
  echo "Invalid --wait-seconds value: ${WAIT_SECONDS}" >&2
  exit 2
fi

SWARM_SCRIPT="${PI_SWARM_SCRIPT:-}"
if [[ -z "$SWARM_SCRIPT" ]]; then
  if [[ -f "$HOME/pi-swarm.sh" ]]; then
    SWARM_SCRIPT="$HOME/pi-swarm.sh"
  else
    SWARM_SCRIPT="${SCRIPT_DIR}/pi-swarm.sh"
  fi
fi

backend_ready() {
  local body
  body="$(curl --noproxy '*' -fsS --max-time 3 "$BACKEND_URL" 2>/dev/null)" || return 1
  # Basalt answers /health while it loads. Agents started then are refused and leave an empty wall.
  [[ "$BACKEND" != basalt ]] || grep -Eq '"loaded": *true' <<<"$body"
}

wait_for_backend() {
  local deadline=$(( $(date +%s) + WAIT_SECONDS ))
  while true; do
    if backend_ready; then
      return 0
    fi
    if (( $(date +%s) >= deadline )); then
      return 1
    fi
    sleep 2
  done
}

wall_running() {
  tmux has-session -t "$SESSION" 2>/dev/null &&
    tmux list-windows -t "$SESSION" -F '#{window_name}' 2>/dev/null | grep -qx 'wall'
}

ensure_wall_locked() {
  if wall_running; then
    [[ -f "$HOME/.tmux.conf" ]] && tmux source-file "$HOME/.tmux.conf" 2>/dev/null 9>&- || true
    if [[ -f "$SWARM_SCRIPT" ]]; then
      bash "$SWARM_SCRIPT" tag-panes >/dev/null 2>&1 9>&- || true
    fi
    echo "TMUX_ACTION=ALREADY_RUNNING backend=${BACKEND} session=${SESSION}"
    return 0
  fi

  if ! wait_for_backend; then
    echo "TMUX_ACTION=BACKEND_UNREACHABLE backend=${BACKEND} url=${BACKEND_URL}" >&2
    return 1
  fi

  if [[ ! -f "$SWARM_SCRIPT" ]]; then
    echo "Missing swarm launcher script: ${SWARM_SCRIPT}" >&2
    return 1
  fi

  if tmux has-session -t "$SESSION" 2>/dev/null; then
    tmux kill-session -t "$SESSION" 2>/dev/null 9>&- || true
  fi

  PI_LOCAL_PROFILE="$BACKEND" \
  PI_LEAD_MODEL="$BACKEND_MODEL" \
  PI_WORKER1_MODEL="$BACKEND_MODEL" \
  PI_WORKER2_MODEL="$BACKEND_MODEL" \
  PI_WORKER3_MODEL="$BACKEND_MODEL" \
    bash "$SWARM_SCRIPT" start "$CODE_DIR" default >/dev/null 9>&-
  [[ -f "$HOME/.tmux.conf" ]] && tmux source-file "$HOME/.tmux.conf" 2>/dev/null 9>&- || true
  echo "TMUX_ACTION=STARTED backend=${BACKEND} model=${BACKEND_MODEL} session=${SESSION}"
}

ensure_once() {
  mkdir -p "$STATE_DIR"
  if command -v flock >/dev/null 2>&1; then
    local lock_file="${STATE_DIR}/wall.lock"
    (
      flock -w 30 9 || { echo "TMUX_ACTION=LOCK_TIMEOUT" >&2; exit 1; }
      ensure_wall_locked
    ) 9>"$lock_file"
  else
    ensure_wall_locked
  fi
}

if [[ "$MODE" == "check" ]]; then
  if backend_ready; then
    echo "WALL_BACKEND=OK (${BACKEND})"
  else
    echo "WALL_BACKEND=DOWN (${BACKEND})"
  fi
  if wall_running; then
    echo "WALL_SESSION=RUNNING (${SESSION})"
    exit 0
  else
    echo "WALL_SESSION=ABSENT (${SESSION})"
    exit 1
  fi
fi

if [[ "$MODE" == "once" ]]; then
  rm -f "$STOP_SENTINEL" 2>/dev/null || true
  ensure_once
  exit $?
fi

# Watch mode: keep the tmux wall alive across WSL restarts or unexpected exits.
# Exiting on SIGTERM/SIGINT never kills the tmux session itself (KillMode=process).
STOP_WATCH=0
trap 'STOP_WATCH=1' TERM INT

while (( ! STOP_WATCH )); do
  if [[ ! -f "$STOP_SENTINEL" ]] && ! wall_running; then
    resolve_backend && ensure_once || true
  fi
  # Sleep in 1s increments so SIGTERM exits promptly.
  for (( i = 0; i < WATCH_INTERVAL && ! STOP_WATCH; i++ )); do
    sleep 1
  done
done
exit 0
