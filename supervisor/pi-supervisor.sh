#!/usr/bin/env bash
# pi-supervisor.sh — Lightweight WSL2 background supervisor for Pi Legion
# Polls ~/pi-queue/queued/*.json, claims atomically via mv, respects concurrency caps,
# dispatches into ~/pi-swarm.sh (one worktree/branch per task), and writes daily reports.
# NEVER merges PRs, publishes packages, sends emails, or spends money without human approval.

set -euo pipefail

export PATH="$HOME/.npm-global/bin:$HOME/.local/bin:$PATH"

QUEUE_DIR="${PI_QUEUE_DIR:-$HOME/pi-queue}"
REPORT_DIR="${PI_REPORT_DIR:-$HOME/pi-reports}"
LOG_DIR="${PI_LOG_DIR:-$HOME/pi-logs}"
SWARM_BIN="${PI_SWARM_BIN:-$HOME/pi-swarm.sh}"
MAX_PARALLEL="${PI_MAX_PARALLEL:-2}"
SESSION="${PI_TMUX_SESSION:-pi}"
DEFAULT_MODEL="${PI_DEFAULT_MODEL:-ollama/qwen3.5:9b}"

mkdir -p "$QUEUE_DIR/queued" "$QUEUE_DIR/claimed" "$QUEUE_DIR/done" "$QUEUE_DIR/failed" "$REPORT_DIR" "$LOG_DIR"

TODAY="$(date +%Y-%m-%d)"
REPORT_FILE="$REPORT_DIR/$TODAY.md"

log_report() {
  if [[ ! -f "$REPORT_FILE" ]]; then
    {
      echo "# Pi Legion Daily Report — $TODAY"
      echo ""
      echo "| Time | Task ID | Event | Details |"
      echo "|---|---|---|---|"
    } > "$REPORT_FILE"
  fi
  echo "| $(date +%H:%M:%S) | $1 | $2 | $3 |" >> "$REPORT_FILE"
}

active_agent_count() {
  if ! tmux has-session -t "$SESSION" 2>/dev/null; then
    echo 0
    return
  fi
  tmux list-windows -t "$SESSION" -F '#W' | grep -c '^agent-' || true
}

process_once() {
  local running
  running="$(active_agent_count)"
  if [[ "$running" -ge "$MAX_PARALLEL" ]]; then
    echo "[SUPERVISOR] At capacity ($running/$MAX_PARALLEL active agents). Skipping poll."
    return 0
  fi

  shopt -s nullglob
  local files=("$QUEUE_DIR/queued"/*.json)
  shopt -u nullglob

  if [[ ${#files[@]} -eq 0 ]]; then
    echo "[SUPERVISOR] No queued tasks."
    return 0
  fi

  for task_file in "${files[@]}"; do
    running="$(active_agent_count)"
    if [[ "$running" -ge "$MAX_PARALLEL" ]]; then
      break
    fi

    local base
    base="$(basename "$task_file")"
    local claimed_file="$QUEUE_DIR/claimed/$base"

    # Atomic claim on ext4 filesystem
    if ! mv -n "$task_file" "$claimed_file" 2>/dev/null; then
      continue
    fi

    local task_id repo model purpose
    task_id="$(jq -r '.id // empty' "$claimed_file")"
    repo="$(jq -r '.repo // empty' "$claimed_file")"
    model="$(jq -r ".model // \"$DEFAULT_MODEL\"" "$claimed_file")"
    purpose="$(jq -r '.title // .purpose // "Queued task"' "$claimed_file")"

    # Expand leading ~/ in repo path
    repo="${repo/#\~/$HOME}"

    if [[ -z "$task_id" || -z "$repo" || ! -d "$repo/.git" ]]; then
      echo "[SUPERVISOR] Invalid task payload ($base): missing id or git repo ($repo)." >&2
      mv "$claimed_file" "$QUEUE_DIR/failed/$base"
      log_report "${task_id:-$base}" "FAILED" "Invalid task JSON or missing git repo ($repo)"
      continue
    fi

    echo "[SUPERVISOR] Dispatching $task_id -> $repo ($model)"
    if "$SWARM_BIN" spawn "$repo" "$task_id" "$model" "$purpose"; then
      log_report "$task_id" "SPAWNED" "repo=$repo model=$model purpose=$purpose"
    else
      mv "$claimed_file" "$QUEUE_DIR/failed/$base"
      log_report "$task_id" "FAILED" "pi-swarm.sh spawn returned non-zero"
    fi
  done
}

cmd="${1:-once}"
case "$cmd" in
  once)
    process_once
    ;;
  report)
    if [[ -f "$REPORT_FILE" ]]; then
      cat "$REPORT_FILE"
    else
      echo "No report yet for $TODAY ($REPORT_FILE)."
    fi
    ;;
  *)
    echo "Usage: $0 [once|report]"
    exit 1
    ;;
esac
