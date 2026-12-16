#!/usr/bin/env bash
# pi-swarm.sh — WSL2 tmux multi-agent swarm launcher for Pi Legion
# Repos live under ~/code (WSL ext4). Real git worktrees per worker.
# 4-pane terminal wall: lead (Kimi plan/review, read-mostly) | worker1 (Qwen 9B build)
#                     | worker2 (reviewer/heavy)             | shell (tests & lint)
# Plus live 'ops' dashboard window and .swarm/<task>.json state files readable by Muse SSH.

set -euo pipefail

export PATH="$HOME/.npm-global/bin:$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin:$PATH"

SESSION="${PI_TMUX_SESSION:-pi}"
CODE_DIR="${PI_CODE_DIR:-$HOME/code}"
SWARM_DIR="${PI_SWARM_DIR:-$CODE_DIR/.swarm}"
WORKTREE_HELPER="${PI_WORKTREE_HELPER:-$HOME/pi-worktree.sh}"
LOG_DIR="${PI_LOG_DIR:-$HOME/pi-logs}"
QUEUE_DIR="${PI_QUEUE_DIR:-$HOME/pi-queue}"

LEAD_MODEL="${PI_LEAD_MODEL:-fallback/builder}"
WORKER1_MODEL="${PI_WORKER1_MODEL:-ollama/qwen3.5:9b}"
WORKER2_MODEL="${PI_WORKER2_MODEL:-fallback/builder}"
DEFAULT_MODEL="${PI_DEFAULT_MODEL:-fallback/builder}"
BUDGET_CAP="${PI_BUDGET_CAP_USD:-0.50}"
MAX_PARALLEL="${PI_MAX_PARALLEL:-2}"

mkdir -p "$CODE_DIR" "$SWARM_DIR" "$LOG_DIR" \
  "$QUEUE_DIR/queued" "$QUEUE_DIR/claimed" "$QUEUE_DIR/done" "$QUEUE_DIR/failed"
chmod 755 "$CODE_DIR" "$SWARM_DIR" 2>/dev/null || true

# Pull MOONSHOT_API_KEY from Windows User env into memory if unset (never stored on disk)
load_moonshot_key_if_needed() {
  if [[ -z "${MOONSHOT_API_KEY:-}" ]] && [[ -x /mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe ]]; then
    local win_key
    win_key="$(/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe -NoProfile -Command "[Environment]::GetEnvironmentVariable('MOONSHOT_API_KEY','User')" 2>/dev/null | tr -d '\r\n' || true)"
    if [[ -n "$win_key" ]]; then
      export MOONSHOT_API_KEY="$win_key"
    fi
  fi
}

sanitize_id() {
  echo "$1" | tr '[:upper:]' '[:lower:]' | sed -E 's/[^a-z0-9._-]+/-/g; s/^-+//; s/-+$//' | cut -c1-40
}

usage() {
  cat <<'EOF'
Pi Legion tmux Swarm Launcher (WSL2 Ubuntu — ~/code ext4)

Usage:
  ~/pi-swarm.sh start [repo-path] [task-id]
      Start (or attach to) the 'pi' tmux session with the 4-pane terminal wall
      (lead | worker1 | worker2 | shell) + live ops dashboard.

  ~/pi-swarm.sh dispatch <repo-path> <task-id> [purpose]
      1. Creates a git checkpoint tag BEFORE dispatch.
      2. Creates REAL git worktrees for worker1 (wt1) and worker2 (wt2).
      3. Writes .swarm/<task-id>.json (id, branch, model, budget, status, cost).
      4. Launches all 4 role panes (lead/worker1/worker2/shell) in tmux 'pi'.

  ~/pi-swarm.sh send <lead|worker1|worker2|shell> "<message>"
      Send a prompt or command directly into a role pane.

  ~/pi-swarm.sh peek <lead|worker1|worker2|shell> [lines]
      Capture recent terminal output from a role pane.

  ~/pi-swarm.sh state <task-id> [status] [cost_usd]
      Print or update .swarm/<task-id>.json state (readable by Muse SSH).

  ~/pi-swarm.sh spawn <repo-path> <task-id> [model] [purpose]
      Spawn an extra ad-hoc agent window in its own real git worktree.

  ~/pi-swarm.sh status
      Show Ollama status, active tmux panes, real git worktrees, and .swarm state files.

  ~/pi-swarm.sh attach
      Attach to the running 'pi' tmux session.

  ~/pi-swarm.sh stop <task-id>
      Stop an extra agent window (preserves git worktree & branch).

  ~/pi-swarm.sh cleanup <repo-path> <task-id>
      Remove worker1/worker2 worktrees if clean (branches & checkpoints preserved).

  ~/pi-swarm.sh kill-all
      Stop the entire 'pi' tmux session (never deletes repos, branches, or checkpoints).
EOF
}

check_deps() {
  for bin in tmux git pi curl jq; do
    if ! command -v "$bin" >/dev/null 2>&1; then
      echo "[ERROR] Missing required command: $bin. Re-run 03-wsl-pi-tmux-ssh.ps1." >&2
      exit 1
    fi
  done
}

ollama_status() {
  if curl -fsS --max-time 2 http://localhost:11434/api/tags >/dev/null 2>&1; then
    local loaded
    loaded="$(curl -fsS --max-time 2 http://localhost:11434/api/ps 2>/dev/null | jq -r '[.models[]?.name] | join(", ")' 2>/dev/null || true)"
    echo "OK (http://localhost:11434 | loaded: ${loaded:-none})"
  else
    echo "UNREACHABLE (check Windows Ollama / mirrored networking)"
  fi
}

write_state_json() {
  local task_id="$1"
  local repo="$2"
  local branch1="$3"
  local branch2="$4"
  local wt1="$5"
  local wt2="$6"
  local checkpoint="$7"
  local status="$8"
  local cost="${9:-0}"
  local purpose="${10:-Task $task_id}"
  local now
  now="$(date -u +%Y-%m-%dT%H:%M:%SZ)"

  local state_file="$SWARM_DIR/${task_id}.json"
  local tmp_file="${state_file}.tmp"

  jq -n \
    --arg id "$task_id" \
    --arg repo "$repo" \
    --arg branch "$branch1" \
    --arg b1 "$branch1" \
    --arg b2 "$branch2" \
    --arg wt1 "$wt1" \
    --arg wt2 "$wt2" \
    --arg ckpt "$checkpoint" \
    --arg model "$LEAD_MODEL" \
    --arg m_lead "$LEAD_MODEL" \
    --arg m_w1 "$WORKER1_MODEL" \
    --arg m_w2 "$WORKER2_MODEL" \
    --argjson budget "$BUDGET_CAP" \
    --arg status "$status" \
    --argjson cost "$cost" \
    --arg purpose "$purpose" \
    --arg now "$now" \
    '{
      id: $id,
      purpose: $purpose,
      repo: $repo,
      branch: $branch,
      branches: { worker1: $b1, worker2: $b2 },
      worktrees: { worker1: $wt1, worker2: $wt2 },
      checkpoint: $ckpt,
      model: $model,
      roles: {
        lead: $m_lead,
        worker1: $m_w1,
        worker2: $m_w2,
        shell: "bash"
      },
      budget: $budget,
      status: $status,
      cost: $cost,
      failover_log: [],
      created_at: $now,
      updated_at: $now
    }' > "$tmp_file"
  mv "$tmp_file" "$state_file"
  chmod 644 "$state_file"

  # Mirror into <repo>/.swarm/<task>.json (git-excluded so worktree stays clean)
  if [[ -d "$repo/.git" ]]; then
    mkdir -p "$repo/.swarm"
    cp "$state_file" "$repo/.swarm/${task_id}.json"
    chmod 644 "$repo/.swarm/${task_id}.json"
    if ! grep -qxF ".swarm/" "$repo/.git/info/exclude" 2>/dev/null; then
      echo ".swarm/" >> "$repo/.git/info/exclude"
    fi
  fi
}

role_prompt_file() {
  local role="$1"
  local task_id="$2"
  local repo="$3"
  local wt_path="$4"
  local out="$SWARM_DIR/prompt-${task_id}-${role}.txt"

  case "$role" in
    lead)
      cat > "$out" <<EOF
ROLE: LEAD (Plan & Review — Read-Mostly).
Task ID: ${task_id} | Repo: ${repo} | Kimi Budget Cap: \$${BUDGET_CAP}.
Rules:
- Plan architecture, decompose tasks for worker1 (build) and worker2 (review/docs), and keep spend under \$${BUDGET_CAP}.
- Read-mostly: do NOT directly edit implementation files unless explicitly asked by Brian.
- NEVER auto-merge, NEVER git push, NEVER access .env or ~/.ssh, NEVER run nano.
- At completion, inspect test results and worker2's review, then output a clear Merge Recommendation for Brian to approve.
EOF
      ;;
    worker1)
      cat > "$out" <<EOF
ROLE: WORKER1 (Builder — Local Qwen 9B in isolated git worktree wt1).
Task ID: ${task_id} | Worktree: ${wt_path} | Branch: pi/${task_id}-worker1.
Rules:
- Implement clean code and unit tests inside ${wt_path} ONLY.
- Commit work to branch pi/${task_id}-worker1 when tests pass.
- NEVER auto-merge, NEVER git push, NEVER access .env or ~/.ssh, NEVER run nano.
- Keep edits minimal, tested, and deterministic.
EOF
      ;;
    worker2)
      cat > "$out" <<EOF
ROLE: WORKER2 (Reviewer / Heavy — Diff Review & Docs in worktree wt2).
Task ID: ${task_id} | Worktree: ${wt_path} | Branch: pi/${task_id}-worker2.
Rules:
- Review worker1's diff critically (bugs, edge cases, security, style) and write concise README/docs examples.
- Use Kimi advisor / fallback/builder only at high-value review gates; keep total task cost under \$${BUDGET_CAP}.
- NEVER auto-merge, NEVER git push, NEVER access .env or ~/.ssh, NEVER run nano.
EOF
      ;;
  esac
  chmod 644 "$out"
  echo "$out"
}

create_wall_session() {
  local repo="${1:-$CODE_DIR}"
  local task_id="${2:-default}"
  local wt1="${3:-$repo}"
  local wt2="${4:-$repo}"
  local purpose="${5:-Swarm session $task_id}"

  load_moonshot_key_if_needed

  local p_lead p_w1 p_w2
  p_lead="$(role_prompt_file lead "$task_id" "$repo" "$repo")"
  p_w1="$(role_prompt_file worker1 "$task_id" "$repo" "$wt1")"
  p_w2="$(role_prompt_file worker2 "$task_id" "$repo" "$wt2")"

  if tmux has-session -t "$SESSION" 2>/dev/null; then
    return 0
  fi

  # Window 0: 'wall' — 4-pane live terminal wall (lead | worker1 / worker2 | shell)
  local p_lead_id p_w1_id p_w2_id p_shell_id
  p_lead_id="$(tmux new-session -d -P -F '#{pane_id}' -s "$SESSION" -n "wall" -c "$repo" \
    "bash -lc 'export PATH=\"\$HOME/.npm-global/bin:\$PATH\" PI_TASK_ID=\"$task_id\" PI_ROLE=lead PI_PURPOSE=\"$purpose\" PI_BUDGET_CAP_USD=\"$BUDGET_CAP\"; echo \"=== [LEAD] Model: $LEAD_MODEL | Task: $task_id | Budget: \\\$$BUDGET_CAP ===\"; exec pi --model \"$LEAD_MODEL\" --append-system-prompt \"$p_lead\"'")"

  # Split top-right: worker1 (Qwen 9B in real worktree wt1)
  p_w1_id="$(tmux split-window -h -P -F '#{pane_id}' -t "$p_lead_id" -c "$wt1" \
    "bash -lc 'export PATH=\"\$HOME/.npm-global/bin:\$PATH\" PI_TASK_ID=\"$task_id\" PI_ROLE=worker1 PI_PURPOSE=\"$purpose\" PI_BUDGET_CAP_USD=\"$BUDGET_CAP\"; echo \"=== [WORKER1] Model: $WORKER1_MODEL | WT: $wt1 ===\"; exec pi --model \"$WORKER1_MODEL\" --append-system-prompt \"$p_w1\"'")"

  # Split bottom-left (under lead): worker2 (Reviewer/Heavy in real worktree wt2)
  p_w2_id="$(tmux split-window -v -P -F '#{pane_id}' -t "$p_lead_id" -c "$wt2" \
    "bash -lc 'export PATH=\"\$HOME/.npm-global/bin:\$PATH\" PI_TASK_ID=\"$task_id\" PI_ROLE=worker2 PI_PURPOSE=\"$purpose\" PI_BUDGET_CAP_USD=\"$BUDGET_CAP\"; echo \"=== [WORKER2] Model: $WORKER2_MODEL | WT: $wt2 ===\"; exec pi --model \"$WORKER2_MODEL\" --append-system-prompt \"$p_w2\"'")"

  # Split bottom-right (under worker1): shell (tests & lint)
  p_shell_id="$(tmux split-window -v -P -F '#{pane_id}' -t "$p_w1_id" -c "$wt1" \
    "bash -lc 'export PATH=\"\$HOME/.npm-global/bin:\$PATH\" PI_TASK_ID=\"$task_id\" PI_ROLE=shell; echo \"=== [SHELL] Tests & Lint | Dir: $wt1 ===\"; git status -sb 2>/dev/null || true; exec bash -l'")"

  tmux select-layout -t "$SESSION:wall" tiled
  tmux select-pane -t "$p_lead_id" -T "lead"
  tmux select-pane -t "$p_w1_id" -T "worker1"
  tmux select-pane -t "$p_w2_id" -T "worker2"
  tmux select-pane -t "$p_shell_id" -T "shell"

  tmux set-option -t "$SESSION" pane-border-status top
  tmux set-option -t "$SESSION" pane-border-format " #[fg=cyan]#{pane_index}:#[bold]#{pane_title}#[nobold] (#{pane_current_path}) "
  tmux set-option -t "$SESSION" status-left "#[fg=cyan][PI-SWARM:$task_id] "
  tmux set-option -t "$SESSION" status-right "#[fg=yellow]Budget:\$${BUDGET_CAP} | %H:%M "
  tmux set-option -t "$SESSION" mouse on

  # Window 1: live ops dashboard
  local dash_cmd
  dash_cmd='while true; do clear; echo "=== PI LEGION SWARM OPS ($(date "+%Y-%m-%d %H:%M:%S")) ==="; echo ""; echo "[tmux wall panes]"; tmux list-panes -t "'"$SESSION"':wall" -F "  pane #P: #{pane_title} -> #{pane_current_path} (#{pane_current_command})" 2>/dev/null || true; echo ""; echo "[Ollama (:11434)]"; curl -fsS --max-time 2 http://localhost:11434/api/ps 2>/dev/null | jq -r ".models[]? | \"  LOADED: \" + .name + \" (VRAM: \" + ((.size_vram/1073741824*10|floor)/10|tostring) + \" GB, expires: \" + .expires_at + \")\"" 2>/dev/null || echo "  (idle or unreachable)"; echo ""; echo "[.swarm state files]"; for f in "'"$SWARM_DIR"'"/*.json; do [ -f "$f" ] || continue; jq -r "\"  \" + .id + \" | status=\" + .status + \" | model=\" + .model + \" | cost=$\" + (.cost|tostring) + \"/$\" + (.budget|tostring) + \" | branch=\" + .branch" "$f" 2>/dev/null || true; done; echo ""; echo "Keys: Ctrl-b z (zoom pane) | Ctrl-b arrows (switch pane) | Ctrl-b w (windows) | Ctrl-b d (detach)"; sleep 5; done'
  tmux new-window -t "$SESSION" -n "ops" "bash -lc '$dash_cmd'"
  tmux select-window -t "$SESSION:wall"
  tmux select-pane -t "$p_lead_id"
}

find_pane_by_role() {
  local role="$1"
  tmux list-panes -t "$SESSION:wall" -F "#{pane_id} #{pane_title}" 2>/dev/null | awk -v r="$role" '$2 == r {print $1; exit}'
}

cmd="${1:-start}"
case "$cmd" in
  start)
    check_deps
    repo="${2:-$CODE_DIR}"
    task_id="${3:-default}"
    repo="${repo/#\~/$HOME}"
    create_wall_session "$repo" "$task_id" "$repo" "$repo" "Interactive Pi Swarm"
    if [[ -t 1 ]]; then
      exec tmux attach-session -t "$SESSION"
    else
      echo "[OK] tmux session '$SESSION' started in background (4-pane wall: lead/worker1/worker2/shell + ops)."
    fi
    ;;

  dispatch)
    check_deps
    repo="${2:-}"
    raw_id="${3:-}"
    purpose="${4:-Swarm task $raw_id}"
    if [[ -z "$repo" || -z "$raw_id" ]]; then usage; exit 1; fi
    repo="${repo/#\~/$HOME}"
    repo="$(realpath "$repo")"
    task_id="$(sanitize_id "$raw_id")"

    # 1. Git checkpoint BEFORE dispatch
    ckpt="$("$WORKTREE_HELPER" checkpoint "$repo" "$task_id")"
    echo "[CHECKPOINT] Created git tag: $ckpt"

    # 2. Real git worktrees for worker1 and worker2
    wt1="$("$WORKTREE_HELPER" create "$repo" "${task_id}-worker1")"
    wt2="$("$WORKTREE_HELPER" create "$repo" "${task_id}-worker2")"
    echo "[WORKTREE] worker1 -> $wt1 (branch pi/${task_id}-worker1)"
    echo "[WORKTREE] worker2 -> $wt2 (branch pi/${task_id}-worker2)"

    # 3. Write .swarm/<task>.json state
    write_state_json "$task_id" "$repo" "pi/${task_id}-worker1" "pi/${task_id}-worker2" "$wt1" "$wt2" "$ckpt" "running" "0" "$purpose"
    echo "[STATE] Written $SWARM_DIR/${task_id}.json"

    # 4. Restart session cleanly onto new task worktrees
    if tmux has-session -t "$SESSION" 2>/dev/null; then
      tmux kill-session -t "$SESSION"
    fi
    create_wall_session "$repo" "$task_id" "$wt1" "$wt2" "$purpose"
    echo "[OK] Dispatched task '$task_id' into 4-pane tmux session '$SESSION' (lead | worker1 | worker2 | shell)."
    ;;

  send)
    role="${2:-}"
    msg="${3:-}"
    if [[ -z "$role" || -z "$msg" ]]; then usage; exit 1; fi
    pane_id="$(find_pane_by_role "$role")"
    if [[ -z "$pane_id" ]]; then
      echo "[ERROR] Role pane '$role' not found in session '$SESSION:wall'." >&2
      exit 1
    fi
    tmux send-keys -t "$pane_id" -l "$msg"
    tmux send-keys -t "$pane_id" Enter
    echo "[OK] Sent to pane $role ($pane_id)"
    ;;

  peek)
    role="${2:-}"
    lines="${3:-60}"
    if [[ -z "$role" ]]; then usage; exit 1; fi
    pane_id="$(find_pane_by_role "$role")"
    if [[ -z "$pane_id" ]]; then
      echo "[ERROR] Role pane '$role' not found in session '$SESSION:wall'." >&2
      exit 1
    fi
    tmux capture-pane -t "$pane_id" -p -S "-$lines"
    ;;

  state)
    task_id="$(sanitize_id "${2:-}")"
    new_status="${3:-}"
    new_cost="${4:-}"
    if [[ -z "$task_id" ]]; then
      ls -la "$SWARM_DIR"/*.json 2>/dev/null || echo "No .swarm state files yet."
      exit 0
    fi
    sf="$SWARM_DIR/${task_id}.json"
    if [[ ! -f "$sf" ]]; then
      echo "[ERROR] State file not found: $sf" >&2
      exit 1
    fi
    if [[ -n "$new_status" ]]; then
      now="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
      tmp="${sf}.tmp"
      if [[ -n "$new_cost" ]]; then
        jq --arg st "$new_status" --argjson c "$new_cost" --arg now "$now" \
          '.status = $st | .cost = $c | .updated_at = $now' "$sf" > "$tmp"
      else
        jq --arg st "$new_status" --arg now "$now" \
          '.status = $st | .updated_at = $now' "$sf" > "$tmp"
      fi
      mv "$tmp" "$sf"
      chmod 644 "$sf"
      repo_path="$(jq -r '.repo // empty' "$sf")"
      if [[ -n "$repo_path" && -d "$repo_path/.swarm" ]]; then
        cp "$sf" "$repo_path/.swarm/${task_id}.json"
        chmod 644 "$repo_path/.swarm/${task_id}.json"
      fi
    fi
    cat "$sf"
    ;;

  spawn)
    check_deps
    repo="${2:-}"
    task_id="${3:-}"
    model="${4:-$DEFAULT_MODEL}"
    purpose="${5:-Task $task_id}"
    if [[ -z "$repo" || -z "$task_id" ]]; then usage; exit 1; fi
    repo="${repo/#\~/$HOME}"
    create_wall_session "$repo" "$task_id" "$repo" "$repo" "$purpose"

    active_agents="$(tmux list-windows -t "$SESSION" -F '#W' | grep -c '^agent-' || true)"
    if [[ "$active_agents" -ge "$MAX_PARALLEL" ]]; then
      echo "[WARN] Already running $active_agents extra agent(s) (PI_MAX_PARALLEL=$MAX_PARALLEL)." >&2
      exit 2
    fi

    wt_path="$("$WORKTREE_HELPER" create "$repo" "$task_id")"
    win_name="agent-$(sanitize_id "$task_id" | cut -c1-20)"
    log_file="$LOG_DIR/${win_name}-$(date +%Y%m%d-%H%M%S).log"
    tmux new-window -t "$SESSION" -n "$win_name" -c "$wt_path" \
      "bash -lc 'export PATH=\"\$HOME/.npm-global/bin:\$PATH\" PI_TASK_ID=\"$task_id\" PI_PURPOSE=\"$purpose\" PI_BUDGET_CAP_USD=\"$BUDGET_CAP\"; echo \"=== Agent: $win_name | Branch: pi/$task_id | Model: $model ===\"; exec pi --model \"$model\"'"
    tmux pipe-pane -t "$SESSION:$win_name" -o "cat >> '$log_file'"
    echo "[OK] Spawned $win_name in $wt_path (branch pi/$task_id, log: $log_file)"
    ;;

  status)
    echo "=== Pi Legion Swarm Status ==="
    echo "CodeDir: $CODE_DIR"
    echo "Ollama : $(ollama_status)"
    if tmux has-session -t "$SESSION" 2>/dev/null; then
      echo "Session: $SESSION (RUNNING)"
      tmux list-panes -t "$SESSION:wall" -F "  pane #P [#{pane_title}]: #{pane_current_path} (#{pane_current_command})" 2>/dev/null || true
      tmux list-windows -t "$SESSION" -F "  win #I: #W"
    else
      echo "Session: $SESSION (stopped)"
    fi
    echo "States :"
    shopt -s nullglob
    state_files=("$SWARM_DIR"/*.json)
    shopt -u nullglob
    if [[ ${#state_files[@]} -eq 0 ]]; then
      echo "  (none)"
    else
      for sf in "${state_files[@]}"; do
        jq -r '"  " + .id + " | status=" + .status + " | branch=" + .branch + " | model=" + .model + " | cost=$" + (.cost|tostring) + "/$" + (.budget|tostring)' "$sf"
      done
    fi
    ;;

  attach)
    exec tmux attach-session -t "$SESSION"
    ;;

  stop)
    task_id="${2:-}"
    if [[ -z "$task_id" ]]; then usage; exit 1; fi
    win_name="agent-$(sanitize_id "$task_id" | cut -c1-20)"
    if tmux list-windows -t "$SESSION" -F '#W' 2>/dev/null | grep -qx "$win_name"; then
      tmux kill-window -t "$SESSION:$win_name"
      echo "[OK] Stopped window $win_name (worktree & branch preserved)."
    else
      echo "[INFO] Window $win_name not running."
    fi
    ;;

  cleanup)
    repo="${2:-}"
    raw_id="${3:-}"
    if [[ -z "$repo" || -z "$raw_id" ]]; then usage; exit 1; fi
    task_id="$(sanitize_id "$raw_id")"
    "$WORKTREE_HELPER" remove "$repo" "${task_id}-worker1" || true
    "$WORKTREE_HELPER" remove "$repo" "${task_id}-worker2" || true
    "$WORKTREE_HELPER" remove "$repo" "$task_id" || true
    ;;

  kill-all)
    if tmux has-session -t "$SESSION" 2>/dev/null; then
      tmux kill-session -t "$SESSION"
      echo "[OK] Killed tmux session '$SESSION' (repos, branches, and checkpoints untouched)."
    else
      echo "[INFO] Session '$SESSION' is not running."
    fi
    ;;

  *)
    usage
    exit 1
    ;;
esac
