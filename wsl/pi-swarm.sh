#!/usr/bin/env bash
# pi-swarm.sh — WSL2 tmux multi-agent swarm launcher for Pi Legion
# One Pi agent per tmux window, one git worktree/branch per task, ONE Windows Ollama.

set -euo pipefail

export PATH="$HOME/.npm-global/bin:$HOME/.local/bin:$PATH"

SESSION="${PI_TMUX_SESSION:-pi}"
DEFAULT_MODEL="${PI_DEFAULT_MODEL:-ollama/qwen3.5:9b}"
MAX_PARALLEL="${PI_MAX_PARALLEL:-2}"
WORKTREE_HELPER="${PI_WORKTREE_HELPER:-$HOME/pi-worktree.sh}"
LOG_DIR="${PI_LOG_DIR:-$HOME/pi-logs}"
QUEUE_DIR="${PI_QUEUE_DIR:-$HOME/pi-queue}"

mkdir -p "$LOG_DIR" "$QUEUE_DIR/queued" "$QUEUE_DIR/claimed" "$QUEUE_DIR/done" "$QUEUE_DIR/failed"

usage() {
  cat <<'EOF'
Pi Legion tmux Swarm Launcher (WSL2 Ubuntu)

Usage:
  ~/pi-swarm.sh start
      Start (or attach to) the 'pi' tmux session with an ops dashboard + main Pi window.

  ~/pi-swarm.sh spawn <repo-path> <task-id> [model] [purpose]
      Create a dedicated git worktree (branch pi/<task-id>) and launch a Pi agent window.
      Example: ~/pi-swarm.sh spawn ~/repos/my-app feat-auth ollama/qwen3.5:9b "Add auth unit tests"

  ~/pi-swarm.sh status
      Show active tmux agent windows, Ollama reachability, and task queue counts.

  ~/pi-swarm.sh attach
      Attach to the running 'pi' tmux session.

  ~/pi-swarm.sh stop <task-id>
      Stop the tmux window for <task-id> (preserves git worktree & branch).

  ~/pi-swarm.sh cleanup <repo-path> <task-id>
      Stop the tmux window and remove the worktree (only if clean; branch preserved).

  ~/pi-swarm.sh kill-all
      Stop the entire 'pi' tmux session (never deletes repos or branches).
EOF
}

check_deps() {
  for bin in tmux git pi curl; do
    if ! command -v "$bin" >/dev/null 2>&1; then
      echo "[ERROR] Missing required command: $bin. Re-run 03-wsl-pi-tmux-ssh.ps1." >&2
      exit 1
    fi
  done
}

ollama_status() {
  if curl -fsS --max-time 2 http://localhost:11434/api/tags >/dev/null 2>&1; then
    echo "OK (http://localhost:11434)"
  else
    local host_ip
    host_ip="$(awk '/^nameserver/ {print $2; exit}' /etc/resolv.conf 2>/dev/null || true)"
    if [[ -n "$host_ip" ]] && curl -fsS --max-time 2 "http://${host_ip}:11434/api/tags" >/dev/null 2>&1; then
      echo "OK (http://${host_ip}:11434)"
    else
      echo "UNREACHABLE (check Windows Ollama / mirrored networking)"
    fi
  fi
}

ensure_session() {
  if tmux has-session -t "$SESSION" 2>/dev/null; then
    return 0
  fi

  # Window 0: ops dashboard (live status every 5s)
  local dash_cmd
  dash_cmd='while true; do clear; echo "=== PI LEGION SWARM OPS ($(date "+%Y-%m-%d %H:%M:%S")) ==="; echo ""; echo "[tmux windows]"; tmux list-windows -t "'"$SESSION"'" -F "  #I: #W  (#{pane_current_path}) [#{?window_activity_flag,ACTIVITY,idle}]" 2>/dev/null || true; echo ""; echo "[Ollama]"; curl -fsS --max-time 2 http://localhost:11434/api/ps 2>/dev/null | jq -r ".models[]? | \"  ACTIVE: \" + .name + \" (VRAM: \" + ((.size_vram/1073741824*10|floor)/10|tostring) + \" GB)\"" 2>/dev/null || echo "  (idle or check networking)"; echo ""; echo "[Queue]"; echo "  queued : $(ls -1 "'"$QUEUE_DIR"'/queued" 2>/dev/null | wc -l)"; echo "  claimed: $(ls -1 "'"$QUEUE_DIR"'/claimed" 2>/dev/null | wc -l)"; echo "  done   : $(ls -1 "'"$QUEUE_DIR"'/done" 2>/dev/null | wc -l)"; echo "  failed : $(ls -1 "'"$QUEUE_DIR"'/failed" 2>/dev/null | wc -l)"; echo ""; echo "Keys: Ctrl-b w (windows) | Ctrl-b d (detach) | Win+H (voice in focused pane)"; sleep 5; done'

  tmux new-session -d -s "$SESSION" -n "ops" "bash -lc '$dash_cmd'"
  tmux set-option -t "$SESSION" status-left "#[fg=cyan][PI-SWARM] "
  tmux set-option -t "$SESSION" status-right "#[fg=yellow]%H:%M %d-%b "
  tmux set-option -t "$SESSION" mouse on

  # Window 1: main interactive Pi window
  tmux new-window -t "$SESSION" -n "main" -c "$HOME/repos" "bash -lc 'export PATH=\"\$HOME/.npm-global/bin:\$PATH\"; echo \"Pi Main | Model: $DEFAULT_MODEL | Switch with /model\"; exec pi'"
}

cmd="${1:-start}"
case "$cmd" in
  start)
    check_deps
    ensure_session
    if [[ -t 1 ]]; then
      exec tmux attach-session -t "$SESSION"
    else
      echo "[OK] tmux session '$SESSION' started in background."
    fi
    ;;

  spawn)
    check_deps
    repo="${2:-}"
    task_id="${3:-}"
    model="${4:-$DEFAULT_MODEL}"
    purpose="${5:-Task $task_id}"
    if [[ -z "$repo" || -z "$task_id" ]]; then
      usage; exit 1
    fi

    ensure_session

    # Concurrency guardrail: count active agent windows (excluding ops and main)
    active_agents="$(tmux list-windows -t "$SESSION" -F '#W' | grep -c '^agent-' || true)"
    if [[ "$active_agents" -ge "$MAX_PARALLEL" ]]; then
      echo "[WARN] Already running $active_agents agent(s) (PI_MAX_PARALLEL=$MAX_PARALLEL)." >&2
      echo "Stop an existing agent or raise PI_MAX_PARALLEL (watch 12GB VRAM / 64GB RAM)." >&2
      exit 2
    fi

    wt_path="$("$WORKTREE_HELPER" create "$repo" "$task_id")"
    win_name="agent-$(echo "$task_id" | tr '[:upper:]' '[:lower:]' | sed -E 's/[^a-z0-9_-]+/-/g' | cut -c1-20)"

    if tmux list-windows -t "$SESSION" -F '#W' | grep -qx "$win_name"; then
      echo "[INFO] Window $win_name already exists in session '$SESSION'."
      exit 0
    fi

    log_file="$LOG_DIR/${win_name}-$(date +%Y%m%d-%H%M%S).log"
    tmux new-window -t "$SESSION" -n "$win_name" -c "$wt_path" \
      "bash -lc 'export PATH=\"\$HOME/.npm-global/bin:\$PATH\"; export PI_TASK_ID=\"$task_id\"; export PI_PURPOSE=\"$purpose\"; echo \"=== Agent: $win_name | Branch: pi/$task_id | Model: $model ===\"; echo \"Purpose: $purpose\"; echo \"Worktree: $wt_path\"; exec pi'"

    tmux pipe-pane -t "$SESSION:$win_name" -o "cat >> '$log_file'"
    echo "[OK] Spawned $win_name in $wt_path (branch pi/$task_id, log: $log_file)"
    ;;

  status)
    echo "=== Pi Legion Swarm Status ==="
    echo "Ollama : $(ollama_status)"
    if tmux has-session -t "$SESSION" 2>/dev/null; then
      echo "Session: $SESSION (RUNNING)"
      tmux list-windows -t "$SESSION" -F "  #I: #W  -> #{pane_current_path}"
    else
      echo "Session: $SESSION (stopped)"
    fi
    echo "Queue  : queued=$(ls -1 "$QUEUE_DIR/queued" 2>/dev/null | wc -l) claimed=$(ls -1 "$QUEUE_DIR/claimed" 2>/dev/null | wc -l) done=$(ls -1 "$QUEUE_DIR/done" 2>/dev/null | wc -l) failed=$(ls -1 "$QUEUE_DIR/failed" 2>/dev/null | wc -l)"
    ;;

  attach)
    exec tmux attach-session -t "$SESSION"
    ;;

  stop)
    task_id="${2:-}"
    if [[ -z "$task_id" ]]; then usage; exit 1; fi
    win_name="agent-$(echo "$task_id" | tr '[:upper:]' '[:lower:]' | sed -E 's/[^a-z0-9_-]+/-/g' | cut -c1-20)"
    if tmux list-windows -t "$SESSION" -F '#W' 2>/dev/null | grep -qx "$win_name"; then
      tmux kill-window -t "$SESSION:$win_name"
      echo "[OK] Stopped window $win_name (worktree & branch preserved)."
    else
      echo "[INFO] Window $win_name not running."
    fi
    ;;

  cleanup)
    repo="${2:-}"
    task_id="${3:-}"
    if [[ -z "$repo" || -z "$task_id" ]]; then usage; exit 1; fi
    "$0" stop "$task_id" || true
    "$WORKTREE_HELPER" remove "$repo" "$task_id"
    ;;

  kill-all)
    if tmux has-session -t "$SESSION" 2>/dev/null; then
      tmux kill-session -t "$SESSION"
      echo "[OK] Killed tmux session '$SESSION' (repos and branches untouched)."
    else
      echo "[INFO] Session '$SESSION' is not running."
    fi
    ;;

  *)
    usage
    exit 1
    ;;
esac
