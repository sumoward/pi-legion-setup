#!/usr/bin/env bash
# pi-supervisor.sh — Headless WSL2 background queue supervisor for Pi Legion
# Polls ~/pi-queue/queued/*.json, claims atomically via mv, respects PI_MAX_PARALLEL,
# executes each task headlessly (`pi --no-session -p`) inside an isolated git worktree
# with timeout & budget enforcement, transitions claimed/ -> done/ or failed/ with
# structured result metadata, and logs to daily report + cost-ledger.jsonl.
# NEVER merges PRs, publishes packages, sends emails, or spends beyond budgetCapUsd.

set -euo pipefail

export PATH="$HOME/.npm-global/bin:$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin:$PATH"

QUEUE_DIR="${PI_QUEUE_DIR:-$HOME/pi-queue}"
REPORT_DIR="${PI_REPORT_DIR:-$HOME/pi-reports}"
LOG_DIR="${PI_LOG_DIR:-$HOME/pi-logs}"
WORKTREE_HELPER="${PI_WORKTREE_HELPER:-$HOME/pi-worktree.sh}"
MAX_PARALLEL="${PI_MAX_PARALLEL:-2}"
SESSION="${PI_TMUX_SESSION:-pi}"
DEFAULT_MODEL="${PI_DEFAULT_MODEL:-ollama/qwen3.5:9b}"
DEFAULT_TIMEOUT_SEC="${PI_TASK_TIMEOUT_SEC:-1800}"
COST_LEDGER="${PI_COST_LEDGER_PATH:-$LOG_DIR/cost-ledger.jsonl}"

mkdir -p "$QUEUE_DIR/queued" "$QUEUE_DIR/claimed" "$QUEUE_DIR/done" "$QUEUE_DIR/failed" "$REPORT_DIR" "$LOG_DIR"

TODAY="$(date +%Y-%m-%d)"
REPORT_FILE="$REPORT_DIR/$TODAY.md"

ensure_wsl_interop() {
  if [[ -n "${WSL_INTEROP:-}" && -S "${WSL_INTEROP}" ]]; then
    return 0
  fi
  local sock
  for sock in /run/WSL/*_interop; do
    if [[ -S "$sock" ]]; then
      export WSL_INTEROP="$sock"
      return 0
    fi
  done
  return 1
}

load_moonshot_key_if_needed() {
  if [[ -z "${MOONSHOT_API_KEY:-}" ]] && [[ -x /mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe ]]; then
    ensure_wsl_interop || true
    local win_key
    win_key="$(/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe -NoProfile -Command "[Environment]::GetEnvironmentVariable('MOONSHOT_API_KEY','User')" 2>/dev/null | tr -d '\r\n' || true)"
    if [[ -n "$win_key" ]]; then
      export MOONSHOT_API_KEY="$win_key"
    fi
  fi
}

sanitize_id() {
  printf '%s' "$1" | tr '[:upper:]' '[:lower:]' | sed -E 's/[^a-z0-9._-]+/-/g; s/^-+//; s/-+$//' | cut -c1-40 | sed -E 's/-+$//'
}

log_report() {
  if [[ ! -f "$REPORT_FILE" ]]; then
    {
      echo "# Pi Legion Daily Report — $TODAY"
      echo ""
      echo "| Time | Task ID | Event | Details |"
      echo "|---|---|---|---|"
    } > "$REPORT_FILE"
  fi
  local safe_details
  safe_details="$(printf '%s' "$3" | tr '\r\n|' '   ')"
  echo "| $(date +%H:%M:%S) | $1 | $2 | $safe_details |" >> "$REPORT_FILE"
}

reap_dead_pids() {
  shopt -s nullglob
  local pid_files=("$QUEUE_DIR/claimed"/*.pid)
  shopt -u nullglob
  for pf in "${pid_files[@]}"; do
    local pid
    pid="$(tr -d '\r\n ' < "$pf" 2>/dev/null || true)"
    if [[ -z "$pid" ]] || ! kill -0 "$pid" 2>/dev/null; then
      rm -f "$pf"
    fi
  done
}

active_job_count() {
  reap_dead_pids
  local count=0
  shopt -s nullglob
  local pid_files=("$QUEUE_DIR/claimed"/*.pid)
  shopt -u nullglob
  count="${#pid_files[@]}"

  if tmux has-session -t "$SESSION" 2>/dev/null; then
    local tmux_agents
    tmux_agents="$(tmux list-windows -t "$SESSION" -F '#W' 2>/dev/null | grep -c '^agent-' || true)"
    count=$(( count + tmux_agents ))
  fi
  echo "$count"
}

build_task_prompt() {
  local json_file="$1"
  local task_id="$2"
  local branch="$3"
  local title purpose body criteria

  title="$(jq -r '.title // empty' "$json_file")"
  purpose="$(jq -r '.purpose // empty' "$json_file")"
  body="$(jq -r '.prompt // empty' "$json_file")"
  criteria="$(jq -r 'if (.acceptanceCriteria | type) == "array" and (.acceptanceCriteria | length) > 0 then (.acceptanceCriteria | map("- " + tostring) | join("\n")) else "" end' "$json_file")"

  printf 'Task ID: %s\nBranch: %s\n' "$task_id" "$branch"
  [[ -n "$title" ]] && printf 'Title: %s\n' "$title"
  [[ -n "$purpose" && "$purpose" != "$title" ]] && printf 'Purpose: %s\n' "$purpose"
  printf '\nInstructions:\n%s\n' "${body:-${purpose:-$title}}"
  if [[ -n "$criteria" ]]; then
    printf '\nAcceptance Criteria:\n%s\n' "$criteria"
  fi
  printf '\nSafety Rules:\n- Work ONLY inside this isolated git worktree.\n- Run relevant tests before finishing.\n- Commit verified changes to branch %s.\n- NEVER merge to main, NEVER push to main, NEVER publish or access secrets (.env, ~/.ssh, auth.json).\n' "$branch"
}

finalize_task_json() {
  local src_json="$1"
  local dst_json="$2"
  local final_status="$3"
  local exit_code="$4"
  local wt_dir="$5"
  local branch="$6"
  local log_file="$7"
  local diff_stat="$8"
  local now
  now="$(date -u +%Y-%m-%dT%H:%M:%SZ)"

  local tmp="${dst_json}.tmp.$$"
  jq \
    --arg st "$final_status" \
    --argjson ec "$exit_code" \
    --arg wt "$wt_dir" \
    --arg br "$branch" \
    --arg lf "$log_file" \
    --arg ds "$diff_stat" \
    --arg now "$now" \
    '.result = {
      status: $st,
      exitCode: $ec,
      worktree: $wt,
      branch: $br,
      logFile: $lf,
      diffStat: $ds,
      completedAt: $now
    }' "$src_json" > "$tmp" && mv "$tmp" "$dst_json"
  rm -f "$src_json"
}

execute_claimed_task() {
  local claimed_file="$1"
  local base="$2"
  local pid_file="$QUEUE_DIR/claimed/${base}.pid"

  echo "$$" > "$pid_file"
  trap 'rm -f "$pid_file"' EXIT

  local raw_id task_id repo model purpose budget_cap timeout_sec free_mode
  raw_id="$(jq -r '.id // empty' "$claimed_file")"
  repo="$(jq -r '.repo // empty' "$claimed_file")"
  model="$(jq -r --arg dm "$DEFAULT_MODEL" '.model // $dm' "$claimed_file")"
  purpose="$(jq -r '.purpose // .title // "Queued task"' "$claimed_file")"
  budget_cap="$(jq -r 'if has("budgetCapUsd") then (.budgetCapUsd | tostring) else "0.50" end' "$claimed_file")"
  timeout_sec="$(jq -r --argjson dt "$DEFAULT_TIMEOUT_SEC" '(.timeoutSec // $dt) | tonumber' "$claimed_file" 2>/dev/null || echo "$DEFAULT_TIMEOUT_SEC")"

  # Expand leading ~/ in repo path (supports ~/code and backward-compatible ~/repos)
  repo="${repo/#\~/$HOME}"
  task_id="$(sanitize_id "$raw_id")"

  if [[ -z "$task_id" || -z "$repo" || ! -d "$repo/.git" ]]; then
    echo "[SUPERVISOR] Invalid task payload ($base): missing id or git repo ($repo)." >&2
    finalize_task_json "$claimed_file" "$QUEUE_DIR/failed/$base" "failed" 1 "" "" "" "Invalid payload or missing git repo"
    log_report "${raw_id:-$base}" "FAILED" "Invalid task JSON or missing git repo ($repo)"
    return 1
  fi

  # Enforce Free Mode when budgetCapUsd == 0 or model == fallback/free
  free_mode="0"
  if awk -v b="$budget_cap" 'BEGIN { exit !(b+0 <= 0) }' 2>/dev/null || [[ "$model" == "fallback/free" ]]; then
    free_mode="1"
    budget_cap="0"
    if [[ "$model" == moonshot/* || "$model" == "fallback/builder" ]]; then
      model="fallback/free"
    fi
  else
    load_moonshot_key_if_needed
  fi

  local wt_dir branch log_file full_prompt
  if ! wt_dir="$("$WORKTREE_HELPER" create "$repo" "$task_id")"; then
    finalize_task_json "$claimed_file" "$QUEUE_DIR/failed/$base" "failed" 1 "" "" "" "Failed to create git worktree"
    log_report "$task_id" "FAILED" "pi-worktree.sh create failed for $repo"
    return 1
  fi
  branch="pi/$task_id"
  log_file="$LOG_DIR/sup-${task_id}-$(date +%Y%m%d-%H%M%S).log"
  full_prompt="$(build_task_prompt "$claimed_file" "$task_id" "$branch")"

  echo "[SUPERVISOR] Running headless task $task_id in $wt_dir (model=$model, free=$free_mode, budget=\$$budget_cap, timeout=${timeout_sec}s)"
  log_report "$task_id" "STARTED" "repo=$repo model=$model free=$free_mode budget=\$$budget_cap"

  local pi_exit=0
  (
    cd "$wt_dir"
    export PI_TASK_ID="$task_id"
    export PI_ROLE="supervisor"
    export PI_PURPOSE="$purpose"
    export PI_BUDGET_CAP_USD="$budget_cap"
    export PI_COST_LEDGER_PATH="$COST_LEDGER"
    if [[ "$free_mode" == "1" ]]; then
      export PI_FREE_MODE=1
      unset MOONSHOT_API_KEY
    fi
    timeout "$timeout_sec" pi --model "$model" --no-session -p "$full_prompt" < /dev/null
  ) > "$log_file" 2>&1 || pi_exit=$?

  local diff_stat=""
  if [[ -n "$(git -C "$wt_dir" status --porcelain 2>/dev/null || true)" ]]; then
    diff_stat="$(git -C "$wt_dir" status -sb 2>/dev/null | head -n 10 || true)"
  else
    diff_stat="$(git -C "$wt_dir" log -n 1 --stat --oneline 2>/dev/null || true)"
  fi

  # Append supervisor completion record to cost-ledger.jsonl for audit visibility
  jq -nc \
    --arg ts "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
    --arg taskId "$task_id" \
    --arg role "supervisor" \
    --arg model "$model" \
    --argjson exitCode "$pi_exit" \
    --arg mode "$( [[ "$free_mode" == "1" ]] && echo free || echo hybrid )" \
    '{ts: $ts, taskId: $taskId, role: $role, event: "supervisor_complete", model: $model, mode: $mode, exitCode: $exitCode}' \
    >> "$COST_LEDGER" 2>/dev/null || true

  if [[ "$pi_exit" -eq 0 ]]; then
    finalize_task_json "$claimed_file" "$QUEUE_DIR/done/$base" "done" 0 "$wt_dir" "$branch" "$log_file" "$diff_stat"
    log_report "$task_id" "DONE" "branch=$branch model=$model log=$log_file"
    echo "[SUPERVISOR] Task $task_id DONE (branch=$branch, log=$log_file)"
  else
    local reason="pi exit=$pi_exit"
    [[ "$pi_exit" -eq 124 ]] && reason="timeout after ${timeout_sec}s"
    finalize_task_json "$claimed_file" "$QUEUE_DIR/failed/$base" "failed" "$pi_exit" "$wt_dir" "$branch" "$log_file" "$reason"
    log_report "$task_id" "FAILED" "$reason log=$log_file"
    echo "[SUPERVISOR] Task $task_id FAILED ($reason, log=$log_file)" >&2
  fi
}

process_once() {
  local sync_mode="${1:-0}"
  local running
  running="$(active_job_count)"
  if [[ "$running" -ge "$MAX_PARALLEL" ]]; then
    echo "[SUPERVISOR] At capacity ($running/$MAX_PARALLEL active jobs). Skipping poll."
    return 0
  fi

  shopt -s nullglob
  local files=("$QUEUE_DIR/queued"/*.json)
  shopt -u nullglob

  if [[ ${#files[@]} -eq 0 ]]; then
    echo "[SUPERVISOR] No queued tasks."
    return 0
  fi

  local pids=()
  for task_file in "${files[@]}"; do
    running="$(active_job_count)"
    if [[ "$running" -ge "$MAX_PARALLEL" ]]; then
      break
    fi

    local base claimed_file
    base="$(basename "$task_file")"
    claimed_file="$QUEUE_DIR/claimed/$base"

    # Atomic claim on ext4 filesystem
    if ! mv -n "$task_file" "$claimed_file" 2>/dev/null; then
      continue
    fi

    if [[ "$sync_mode" == "1" ]]; then
      execute_claimed_task "$claimed_file" "$base" || true
    else
      execute_claimed_task "$claimed_file" "$base" &
      pids+=("$!")
      # Brief yield so child writes its .pid lock before next loop iteration counts capacity
      sleep 0.2
    fi
  done

  if [[ ${#pids[@]} -gt 0 ]]; then
    for p in "${pids[@]}"; do
      wait "$p" || true
    done
  fi
}

cmd="${1:-once}"
case "$cmd" in
  once)
    if [[ "${2:-}" == "--sync" ]]; then
      process_once 1
    else
      process_once 0
    fi
    ;;
  report)
    if [[ -f "$REPORT_FILE" ]]; then
      cat "$REPORT_FILE"
    else
      echo "No report yet for $TODAY ($REPORT_FILE)."
    fi
    ;;
  status)
    echo "=== Pi Legion Supervisor Status ==="
    echo "Active jobs : $(active_job_count) / $MAX_PARALLEL"
    echo "Queued      : $(find "$QUEUE_DIR/queued" -maxdepth 1 -name '*.json' 2>/dev/null | wc -l)"
    echo "Claimed     : $(find "$QUEUE_DIR/claimed" -maxdepth 1 -name '*.json' 2>/dev/null | wc -l)"
    echo "Done        : $(find "$QUEUE_DIR/done" -maxdepth 1 -name '*.json' 2>/dev/null | wc -l)"
    echo "Failed      : $(find "$QUEUE_DIR/failed" -maxdepth 1 -name '*.json' 2>/dev/null | wc -l)"
    ;;
  *)
    echo "Usage: $0 [once [--sync]|report|status]"
    exit 1
    ;;
esac
