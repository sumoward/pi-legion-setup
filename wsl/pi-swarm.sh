#!/usr/bin/env bash
# pi-swarm.sh — WSL2 tmux multi-agent swarm launcher & orchestrator for Pi Legion
# Repos live under ~/code (WSL ext4, backward-compatible with ~/repos). Real git worktrees per worker.
# Uses immutable tmux pane option `@pi_role` (lead|worker1|worker2|shell|ops) so Pi OSC
# title rewrites never break routing, even when pane indices are swapped.
# Supports Swarm Task Mode: job-init (in-place respawn, NO kill-session), delegate, job-done,
# human-only approve-merge, state, and 12 GB VRAM guard.

set -euo pipefail

export PATH="$HOME/.npm-global/bin:$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin:$PATH"

SESSION="${PI_TMUX_SESSION:-pi}"
CODE_DIR="${PI_CODE_DIR:-$HOME/code}"
SWARM_DIR="${PI_SWARM_DIR:-$CODE_DIR/.swarm}"
WORKTREE_HELPER="${PI_WORKTREE_HELPER:-$HOME/pi-worktree.sh}"
LOG_DIR="${PI_LOG_DIR:-$HOME/pi-logs}"
QUEUE_DIR="${PI_QUEUE_DIR:-$HOME/pi-queue}"

LOCAL_PROFILE="${PI_LOCAL_PROFILE:-basalt}"
LOCAL_RUNNER="${PI_LOCAL_RUNNER:-$(dirname "$(realpath "${BASH_SOURCE[0]:-$0}")")/pi_local.py}"
if [[ ! -f "$LOCAL_RUNNER" && -z "${PI_LOCAL_RUNNER:-}" ]]; then
  LOCAL_RUNNER="$HOME/.local/share/pi-swarm/wsl/pi_local.py"
fi
LEAD_MODEL="${PI_LEAD_MODEL:-local/$LOCAL_PROFILE}"
WORKER1_MODEL="${PI_WORKER1_MODEL:-local/$LOCAL_PROFILE}"
WORKER2_MODEL="${PI_WORKER2_MODEL:-local/$LOCAL_PROFILE}"
DEFAULT_MODEL="${PI_DEFAULT_MODEL:-local/$LOCAL_PROFILE}"
BUDGET_CAP="${PI_BUDGET_CAP_USD:-0.50}"
DAILY_BUDGET_CAP="${PI_DAILY_BUDGET_CAP_USD:-1.00}"
DAILY_BUDGET_CAP="${DAILY_BUDGET_CAP#"${DAILY_BUDGET_CAP%%[![:space:]]*}"}"
DAILY_BUDGET_CAP="${DAILY_BUDGET_CAP%"${DAILY_BUDGET_CAP##*[![:space:]]}"}"
if [[ -z "$DAILY_BUDGET_CAP" ]]; then
  DAILY_BUDGET_CAP=1.00
elif [[ ! "$DAILY_BUDGET_CAP" =~ ^([0-9]+(\.[0-9]*)?|\.[0-9]+)$ ]]; then
  DAILY_BUDGET_CAP=0
fi
MAX_PARALLEL="${PI_MAX_PARALLEL:-2}"

if [[ "${PI_FREE_MODE:-0}" == "1" || "$BUDGET_CAP" =~ ^0+(\.0+)?$ ]]; then
  unset MOONSHOT_API_KEY MISTRAL_API_KEY
fi

mkdir -p "$CODE_DIR" "$SWARM_DIR" "$LOG_DIR" \
  "$QUEUE_DIR/queued" "$QUEUE_DIR/claimed" "$QUEUE_DIR/done" "$QUEUE_DIR/failed"
chmod 755 "$CODE_DIR" "$SWARM_DIR" 2>/dev/null || true

# Discover active WSL interop socket when running over Tailscale SSH or systemd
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

# Pull MOONSHOT_API_KEY from Windows User env into memory if unset (never stored on disk)
load_moonshot_key_if_needed() {
  if [[ "${PI_FREE_MODE:-0}" == "1" || "$BUDGET_CAP" =~ ^0+(\.0+)?$ ]]; then
    return
  fi
  if [[ -z "${MOONSHOT_API_KEY:-}" ]] && [[ -x /mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe ]]; then
    ensure_wsl_interop || true
    local win_key
    win_key="$(/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe -NoProfile -Command "[Environment]::GetEnvironmentVariable('MOONSHOT_API_KEY','User')" 2>/dev/null | tr -d '\r\n' || true)"
    if [[ -n "$win_key" ]]; then
      export MOONSHOT_API_KEY="$win_key"
      if tmux has-session -t "$SESSION" 2>/dev/null; then
        tmux set-environment -t "$SESSION" MOONSHOT_API_KEY "$win_key" 2>/dev/null || true
      fi
    fi
  fi
}

# Unified ID sanitizer (40-char default cap, strips trailing hyphens after truncation)
sanitize_id() {
  local raw="$1"
  local max_len="${2:-40}"
  printf '%s' "$raw" | tr '[:upper:]' '[:lower:]' | sed -E 's/[^a-z0-9._-]+/-/g; s/^-+//; s/-+$//' | cut -c1-"$max_len" | sed -E 's/-+$//'
}

# Safe inline string sanitizer for tmux bash -lc arguments (strips quotes, backticks, $, backslashes)
sanitize_inline() {
  local raw="$1"
  local max_len="${2:-180}"
  printf '%s' "$raw" | tr -d "'\"\`\$\\" | tr '\r\n' ' ' | cut -c1-"$max_len"
}

requested_profile() {
  case "$1" in
    fallback/free) printf '%s\n' "$LOCAL_PROFILE" ;;
    local/basalt|local/ollama) printf '%s\n' "${1#local/}" ;;
    basalt/qwen4) echo basalt ;;
    ollama/qwen3.5:9b) echo ollama ;;
    moonshot/*|mistral/*)
      if [[ "${2:-}" == free || "${PI_FREE_MODE:-0}" == 1 || "${3:-$BUDGET_CAP}" =~ ^0+(\.0+)?$ ]]; then
        echo unsupported
      fi
      ;;
    *) echo unsupported ;;
  esac
}

check_local_profile() {
  local profile="$1"
  [[ -n "$profile" ]] || return 0
  if [[ "$profile" != basalt && "$profile" != ollama ]]; then
    echo "Held: request local/basalt or local/ollama; no automatic fallback." >&2
    return 69
  fi
  if [[ ! -f "$LOCAL_RUNNER" ]]; then
    echo "Held: isolated local runner is not installed ($LOCAL_RUNNER)." >&2
    return 69
  fi
  python3 "$LOCAL_RUNNER" "$profile" --check
}

check_wall_profiles() {
  local mode="$1" budget="$2" model profile
  shift 2
  local -A checked=()
  for model; do
    profile="$(requested_profile "$model" "$mode" "$budget")"
    if [[ -n "$profile" && -z "${checked[$profile]:-}" ]]; then
      check_local_profile "$profile" || return
      checked[$profile]=1
    fi
  done
}

tag_pane_profile() {
  tmux set-option -p -t "$1" @pi_local_profile "$(requested_profile "$2" "$3" "$4")"
}

wall_reset_model() {
  local role="$1" profile
  profile="$(printf '%s\n' "$wall_profiles" | awk -F'|' -v role="$role" '$1 == role {print $2; exit}')"
  case "$profile" in
    basalt|ollama) ;;
    *) profile="$LOCAL_PROFILE" ;;
  esac
  printf 'local/%s\n' "${PI_LOCAL_PROFILE:-$profile}"
}

usage() {
  cat <<'EOF'
Pi Legion tmux Swarm Launcher & Orchestrator (WSL2 Ubuntu — ~/code ext4)

Usage:
  ~/pi-swarm.sh start [repo-path] [task-id]
      Start (or attach to) the 'pi' tmux session (4-pane wall + ops) if absent.

  ~/pi-swarm.sh job-init [--fresh] <repo-path> <task-id> <mode:free|hybrid> <budget_usd> "<purpose>"
      Initialize a fresh Swarm Task WITHOUT killing tmux:
      1. Creates git repo under ~/code if new, plus pre-dispatch checkpoint tag.
      2. Creates REAL git worktrees wt1 (worker1) and wt2 (worker2).
      3. Writes .swarm/<task-id>.json (v2) + ACTIVE pointer + must-delegate role prompts.
      4. Respawns existing wall panes in-place (clean 0% context, @pi_role preserved).
      5. Launches lead with --exclude-tools write,edit (set PI_LEAD_ALLOW_EDITS=1 to opt out).

  ~/pi-swarm.sh delegate <worker1|worker2|shell> "<subtask>" [task-id]
      Delegate a subtask to a worker pane, record assignment in .swarm/<task>.json,
      send via tmux using immutable @pi_role, and confirm landing.

  ~/pi-swarm.sh job-done <task-id> "<merge-recommendation>"
      Record worker commits, mark .swarm/<task-id>.json status='done', store merge
      recommendation (NEVER merges or pushes).

  ~/pi-swarm.sh approve-merge [task-id] [--cleanup]
      HUMAN-ONLY merge gate (hard-refuses if PI_ROLE is set). Reviews worker1/worker2
      logs & diffstats, prompts [y/N] on /dev/tty, merges --no-ff into base branch,
      sets merge_approved=true & status='merged', and optionally cleans up worktrees.

  ~/pi-swarm.sh tag-panes
      Ensure immutable @pi_role pane options are tagged on an existing session.

  ~/pi-swarm.sh check-vram <model>
      Check Windows Ollama (:11434) VRAM state and warn if 27B risks thrashing warm 9B.

  ~/pi-swarm.sh send <lead|worker1|worker2|shell> "<message>"
  ~/pi-swarm.sh peek <lead|worker1|worker2|shell> [lines]
  ~/pi-swarm.sh state [task-id] [status] [cost_usd]
  ~/pi-swarm.sh dispatch <repo-path> <task-id> [purpose]
  ~/pi-swarm.sh spawn <repo-path> <task-id> [model] [purpose]
  ~/pi-swarm.sh reset-wall <repo-path> <task-id> <lead|all>
  ~/pi-swarm.sh status | attach | stop <task-id> | cleanup <repo-path> <task-id> | kill-all
EOF
}

check_deps() {
  for bin in tmux git curl jq python3; do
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

# 12 GB VRAM admission guard: warn when requesting qwen3.8:27b (17 GB) while qwen3.5:9b is warm & busy
check_vram_guard() {
  local requested_model="$1"
  local force_flag="${2:-0}"

  if [[ "$force_flag" == "1" || "${PI_FORCE_27B:-0}" == "1" ]]; then
    return 0
  fi
  if [[ "$requested_model" != *"27b"* ]]; then
    return 0
  fi

  local loaded
  loaded="$(curl -fsS --max-time 2 http://localhost:11434/api/ps 2>/dev/null | jq -r '[.models[]?.name] | join(",")' 2>/dev/null || true)"
  if [[ "$loaded" != *"qwen3.5:9b"* ]]; then
    return 0
  fi

  local busy_workers=0
  local active_id
  active_id="$(active_task_id || true)"
  if [[ -n "$active_id" && -f "$SWARM_DIR/${active_id}.json" ]]; then
    busy_workers="$(jq '[.workers[]? | select(.status == "busy")] | length' "$SWARM_DIR/${active_id}.json" 2>/dev/null || echo 0)"
  fi

  if [[ "$busy_workers" -gt 0 ]]; then
    echo "[WARN] [VRAM GUARD] Requested '$requested_model' (~17 GB) while 'qwen3.5:9b' (~6.1 GB) is loaded in 12 GB VRAM with $busy_workers busy worker(s). Running 9B + 27B concurrently causes severe GPU/RAM swap thrashing. Wait for idle, use ollama/qwen3.5:9b, or pass --force-27b / PI_FORCE_27B=1." >&2
    return 2
  fi
  return 0
}

# Robust dynamic role resolver — checks immutable @pi_role FIRST, never assumes index!
find_pane_by_role() {
  local role="$1"
  local pid=""

  if [[ "$role" == "ops" ]]; then
    pid="$(tmux list-panes -s -t "$SESSION" -F "#{pane_id}|#{@pi_role}|#{window_name}" 2>/dev/null | awk -F'|' 'tolower($2)=="ops" || tolower($3)=="ops" {print $1; exit}')"
    [[ -n "$pid" ]] && { echo "$pid"; return 0; }
    return 1
  fi

  # 1. Immutable @pi_role option (immune to Pi OSC title rewrites & swapped pane indices)
  pid="$(tmux list-panes -t "$SESSION:wall" -F "#{pane_id}|#{@pi_role}" 2>/dev/null | awk -F'|' -v r="$role" 'tolower($2)==r {print $1; exit}')"
  [[ -n "$pid" ]] && { echo "$pid"; return 0; }

  # 2. Exact pane_title match
  pid="$(tmux list-panes -t "$SESSION:wall" -F "#{pane_id}|#{pane_title}" 2>/dev/null | awk -F'|' -v r="$role" 'tolower($2)==r {print $1; exit}')"
  [[ -n "$pid" ]] && { echo "$pid"; return 0; }

  # 3. Fallback by path/title for worker1 / worker2
  if [[ "$role" == "worker1" || "$role" == "worker2" ]]; then
    pid="$(tmux list-panes -t "$SESSION:wall" -F "#{pane_id}|#{pane_title}|#{pane_current_path}" 2>/dev/null | awk -F'|' -v r="$role" 'tolower($2) ~ r || tolower($3) ~ r {print $1; exit}')"
    [[ -n "$pid" ]] && { echo "$pid"; return 0; }
  fi

  # 4. Fallback for shell (bash/zsh/sh)
  if [[ "$role" == "shell" ]]; then
    pid="$(tmux list-panes -t "$SESSION:wall" -F "#{pane_id}|#{pane_title}|#{pane_current_command}" 2>/dev/null | awk -F'|' 'tolower($2)=="shell" || $3=="bash" || $3=="zsh" || $3=="sh" {print $1; exit}')"
    [[ -n "$pid" ]] && { echo "$pid"; return 0; }
  fi

  # 5. Fallback for lead (wall pane that is neither worker1, worker2, nor shell)
  if [[ "$role" == "lead" ]]; then
    pid="$(tmux list-panes -t "$SESSION:wall" -F "#{pane_id}|#{pane_title}|#{pane_current_path}|#{pane_current_command}" 2>/dev/null | awk -F'|' 'tolower($2) !~ /worker[12]/ && tolower($3) !~ /worker[12]/ && tolower($2) != "shell" && $4 != "bash" && $4 != "zsh" {print $1; exit}')"
    [[ -n "$pid" ]] && { echo "$pid"; return 0; }
  fi

  return 1
}

tag_existing_panes() {
  if ! tmux has-session -t "$SESSION" 2>/dev/null; then
    return 0
  fi
  for role in lead worker1 worker2 shell ops; do
    local pid
    pid="$(find_pane_by_role "$role" || true)"
    if [[ -n "$pid" ]]; then
      tmux set-option -p -t "$pid" @pi_role "$role" 2>/dev/null || true
    fi
  done
  tmux set-option -t "$SESSION" pane-border-status top 2>/dev/null || true
  tmux set-option -t "$SESSION" pane-border-format " #[fg=cyan]#{pane_index}:#[bold]#{@pi_role}#[nobold] (#{pane_current_path}) " 2>/dev/null || true
  tmux set-option -t "$SESSION" allow-rename off 2>/dev/null || true
}

active_task_id() {
  if [[ -f "$SWARM_DIR/ACTIVE" ]]; then
    tr -d '\r\n' < "$SWARM_DIR/ACTIVE"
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
  local mode="${11:-hybrid}"
  local budget="${12:-$BUDGET_CAP}"
  local m_lead="${13:-$LEAD_MODEL}"
  local m_w1="${14:-$WORKER1_MODEL}"
  local m_w2="${15:-$WORKER2_MODEL}"
  local now
  now="$(date -u +%Y-%m-%dT%H:%M:%SZ)"

  local state_file="$SWARM_DIR/${task_id}.json"
  local tmp_file="${state_file}.tmp.$$"

  jq -n \
    --arg id "$task_id" \
    --arg repo "$repo" \
    --arg branch "$branch1" \
    --arg b1 "$branch1" \
    --arg b2 "$branch2" \
    --arg wt1 "$wt1" \
    --arg wt2 "$wt2" \
    --arg ckpt "$checkpoint" \
    --arg mode "$mode" \
    --arg model "$m_lead" \
    --arg m_lead "$m_lead" \
    --arg m_w1 "$m_w1" \
    --arg m_w2 "$m_w2" \
    --argjson budget "$budget" \
    --arg status "$status" \
    --argjson cost "$cost" \
    --arg purpose "$purpose" \
    --arg now "$now" \
    '{
      version: 2,
      id: $id,
      purpose: $purpose,
      repo: $repo,
      branch: $branch,
      branches: { worker1: $b1, worker2: $b2 },
      worktrees: { worker1: $wt1, worker2: $wt2 },
      checkpoint: $ckpt,
      mode: $mode,
      model: $model,
      roles: {
        lead: $m_lead,
        worker1: $m_w1,
        worker2: $m_w2,
        shell: "bash"
      },
      workers: {
        lead:    { model: $m_lead, branch: "main", status: "planning", assignment: $purpose, cost: 0, updated_at: $now },
        worker1: { model: $m_w1,   branch: $b1,    worktree: $wt1, status: "idle", assignment: "", commit: "", cost: 0, updated_at: $now },
        worker2: { model: $m_w2,   branch: $b2,    worktree: $wt2, status: "idle", assignment: "", commit: "", cost: 0, updated_at: $now },
        shell:   { model: "bash",  cwd: $wt1,      status: "idle", last_cmd: "", tests_passed: null, updated_at: $now }
      },
      budget: $budget,
      status: $status,
      cost: $cost,
      merge_approved: false,
      merge_recommendation: "",
      failover_log: [],
      created_at: $now,
      updated_at: $now
    }' > "$tmp_file"
  mv "$tmp_file" "$state_file"
  chmod 644 "$state_file"
  printf '%s\n' "$task_id" > "$SWARM_DIR/ACTIVE"
  chmod 644 "$SWARM_DIR/ACTIVE"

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
  local wt1="$4"
  local wt2="$5"
  local mode="${6:-hybrid}"
  local budget="${7:-$BUDGET_CAP}"
  local profile="${8:-}"
  local out="$SWARM_DIR/prompt-${task_id}-${role}.txt"

  if [[ -n "$profile" ]]; then
    {
      printf 'Task ID: %s | Role: %s | Local profile: %s\n' "$task_id" "$role" "$profile"
      case "$role" in
        lead) printf '%s\n' 'Plan, delegate and review only; do not edit implementation files.' \
          'Give the operator specific worker1 (build/test), worker2 (review/docs) and shell (tests/lint) assignments.' \
          'Ask the operator for their receipts and provide a merge recommendation; only the operator may mark completion.' ;;
        worker1) printf '%s\n' 'Implement and test only in /workspace. Report test results; ask the operator to commit.' ;;
        worker2) printf '%s\n' 'Review the builder branch (git diff main..pi/'"${task_id}"'-worker1) and update docs only in /workspace.' \
          'Report review findings and tests; ask the operator to commit.' ;;
      esac
      printf '%s\n' 'Never merge, push, or access secrets. The operator runs any host-side Swarm commands.'
    } > "$out"
  else
  case "$role" in
    lead)
      cat > "$out" <<EOF
ROLE: LEAD (Orchestrator — Plan, Delegate & Review ONLY. write & edit tools are DISABLED by engine flag!).
Task ID: ${task_id} | Repo: ${repo} | Mode: ${mode} | Budget Cap: \$${budget}.
Worktrees ready:
  - worker1 (builder, local Qwen 9B): ${wt1} (branch pi/${task_id}-worker1)
  - worker2 (reviewer/docs):          ${wt2} (branch pi/${task_id}-worker2)
  - shell (tests/lint):               ${wt1}

MANDATORY DELEGATION PROTOCOL:
1. Do NOT write implementation files or tests yourself. Your job is planning, delegating, verifying, and writing the Merge Recommendation.
2. Delegate using bash commands (exact syntax):
   - ~/pi-swarm.sh delegate worker1 "<clear build + test task in ${wt1}; commit to pi/${task_id}-worker1>"
   - ~/pi-swarm.sh delegate worker2 "<review worker1 diff and write README/docs in ${wt2}; commit to pi/${task_id}-worker2>"
   - ~/pi-swarm.sh delegate shell "python3 -m unittest discover -v"   (IMPORTANT: shell pane is raw bash — ONLY send valid shell commands, NEVER English prose!)
3. Inspect worker outputs via: ~/pi-swarm.sh peek worker1 60  (and worker2 / shell).
4. When tests pass and worker2 review is done, run:
   ~/pi-swarm.sh job-done ${task_id} "<concise merge recommendation for Brian>"
5. Hard safety rules: NEVER auto-merge, NEVER git push, NEVER access .env or ~/.ssh, NEVER run nano.
EOF
      ;;
    worker1)
      cat > "$out" <<EOF
ROLE: WORKER1 (Builder — Local Qwen 9B in isolated git worktree wt1).
Task ID: ${task_id} | Worktree: ${wt1} | Branch: pi/${task_id}-worker1 | Mode: ${mode}.
Rules:
- Implement clean code and unit tests inside ${wt1} ONLY.
- Run tests locally to confirm green, then git add & git commit to branch pi/${task_id}-worker1.
- NEVER auto-merge, NEVER git push, NEVER access .env or ~/.ssh, NEVER run nano.
- Keep edits minimal, tested, and deterministic.
EOF
      ;;
    worker2)
      cat > "$out" <<EOF
ROLE: WORKER2 (Reviewer & Docs — in isolated git worktree wt2).
Task ID: ${task_id} | Worktree: ${wt2} | Branch: pi/${task_id}-worker2 | Mode: ${mode}.
Rules:
- Inspect worker1's diff (git -C ${wt1} diff main..HEAD or git diff main..pi/${task_id}-worker1) critically for bugs, edge cases, and security.
- Write concise README usage examples and review notes inside ${wt2} ONLY, then git add & git commit to branch pi/${task_id}-worker2.
- NEVER auto-merge, NEVER git push, NEVER access .env or ~/.ssh, NEVER run nano.
EOF
      ;;
  esac
  fi
  chmod 644 "$out"
  echo "$out"
}

pane_launch_cmd() {
  local role="$1"
  local task_id="$2"
  local model="$3"
  local prompt_file="$4"
  local wt_dir="$5"
  local mode="$6"
  local budget="$7"
  local purpose="$8"
  local lead_strict="${9:-0}"

  local profile
  profile="$(requested_profile "$model" "$mode" "$budget")"
  if [[ "$role" != shell && -n "$profile" ]]; then
    printf 'exec python3 %q %q --system-prompt-file %q' "$LOCAL_RUNNER" "$profile" "$prompt_file"
    if [[ "$role" == lead && "$lead_strict" == 1 && "${PI_LEAD_ALLOW_EDITS:-0}" != 1 ]]; then
      printf ' --lead-strict'
    fi
    printf '\n'
    return
  fi

  local free_flag="" key_guard=""
  if [[ "$mode" == "free" || "$model" == "fallback/free" || "${PI_FREE_MODE:-0}" == "1" || "$budget" =~ ^0+(\.0+)?$ ]]; then
    free_flag="PI_FREE_MODE=1"
    key_guard="unset MOONSHOT_API_KEY MISTRAL_API_KEY;"
  fi

  local lead_env=""
  local pi_extra_flags=""
  if [[ "$role" == "lead" && "$lead_strict" == "1" && "${PI_LEAD_ALLOW_EDITS:-0}" != "1" ]]; then
    lead_env="PI_LEAD_STRICT=1"
    pi_extra_flags="--exclude-tools write,edit"
  fi

  local safe_task safe_model safe_purpose safe_dir safe_prompt
  safe_task="$(sanitize_id "$task_id" 40)"
  safe_model="$(sanitize_inline "$model" 80)"
  safe_purpose="$(sanitize_inline "$purpose" 180)"
  safe_dir="$(sanitize_inline "$wt_dir" 240)"
  safe_prompt="$(sanitize_inline "$prompt_file" 240)"

  if [[ "$role" == "shell" ]]; then
    echo "bash -lc '$key_guard export PATH=\"\$HOME/.npm-global/bin:\$PATH\" PI_TASK_ID=\"$safe_task\" PI_ROLE=shell; echo \"=== [SHELL] Tests & Lint | Task: $safe_task | Dir: $safe_dir ===\"; git status -sb 2>/dev/null || true; exec bash -l'"
  else
    echo "bash -lc '$key_guard export PATH=\"\$HOME/.npm-global/bin:\$PATH\" PI_TASK_ID=\"$safe_task\" PI_ROLE=\"$role\" PI_PURPOSE=\"$safe_purpose\" PI_BUDGET_CAP_USD=\"$budget\" PI_DAILY_BUDGET_CAP_USD=\"$DAILY_BUDGET_CAP\" ${free_flag} ${lead_env}; echo \"=== [${role^^}] Model: $safe_model | Task: $safe_task | Mode: $mode ===\"; exec pi --model \"$safe_model\" ${pi_extra_flags} --append-system-prompt \"$safe_prompt\"'"
  fi
}

create_wall_session() {
  local repo="${1:-$CODE_DIR}"
  local task_id="${2:-default}"
  local wt1="${3:-$repo}"
  local wt2="${4:-$repo}"
  local purpose="${5:-Swarm session $task_id}"
  local mode="${6:-hybrid}"
  local budget="${7:-$BUDGET_CAP}"
  local m_lead="${8:-$LEAD_MODEL}"
  local m_w1="${9:-$WORKER1_MODEL}"
  local m_w2="${10:-$WORKER2_MODEL}"
  local lead_strict="${11:-0}"

  task_id="$(sanitize_id "$task_id" 40)"
  [[ -z "$task_id" ]] && task_id="default"

  if [[ -z "$(requested_profile "$m_lead" "$mode" "$budget")" || -z "$(requested_profile "$m_w1" "$mode" "$budget")" || -z "$(requested_profile "$m_w2" "$mode" "$budget")" ]]; then
    load_moonshot_key_if_needed
  fi

  local p_lead p_w1 p_w2
  p_lead="$(role_prompt_file lead "$task_id" "$repo" "$wt1" "$wt2" "$mode" "$budget" "$(requested_profile "$m_lead" "$mode")")"
  p_w1="$(role_prompt_file worker1 "$task_id" "$repo" "$wt1" "$wt2" "$mode" "$budget" "$(requested_profile "$m_w1" "$mode")")"
  p_w2="$(role_prompt_file worker2 "$task_id" "$repo" "$wt1" "$wt2" "$mode" "$budget" "$(requested_profile "$m_w2" "$mode")")"

  if tmux has-session -t "$SESSION" 2>/dev/null; then
    tag_existing_panes
    return 0
  fi

  local cmd_lead cmd_w1 cmd_w2 cmd_shell
  cmd_lead="$(pane_launch_cmd lead "$task_id" "$m_lead" "$p_lead" "$repo" "$mode" "$budget" "$purpose" "$lead_strict")"
  cmd_w1="$(pane_launch_cmd worker1 "$task_id" "$m_w1" "$p_w1" "$wt1" "$mode" "$budget" "$purpose" "0")"
  cmd_w2="$(pane_launch_cmd worker2 "$task_id" "$m_w2" "$p_w2" "$wt2" "$mode" "$budget" "$purpose" "0")"
  cmd_shell="$(pane_launch_cmd shell "$task_id" "bash" "" "$wt1" "$mode" "$budget" "$purpose" "0")"

  # Window 0: 'wall' — 4-pane live terminal wall
  local p_lead_id p_w1_id p_w2_id p_shell_id
  p_lead_id="$(tmux new-session -d -P -F '#{pane_id}' -s "$SESSION" -n "wall" -c "$repo" "$cmd_lead")"
  p_w1_id="$(tmux split-window -h -P -F '#{pane_id}' -t "$p_lead_id" -c "$wt1" "$cmd_w1")"
  p_w2_id="$(tmux split-window -v -P -F '#{pane_id}' -t "$p_lead_id" -c "$wt2" "$cmd_w2")"
  p_shell_id="$(tmux split-window -v -P -F '#{pane_id}' -t "$p_w1_id" -c "$wt1" "$cmd_shell")"

  tmux select-layout -t "$SESSION:wall" tiled
  tmux set-option -p -t "$p_lead_id" @pi_role "lead"
  tmux set-option -p -t "$p_w1_id" @pi_role "worker1"
  tmux set-option -p -t "$p_w2_id" @pi_role "worker2"
  tmux set-option -p -t "$p_shell_id" @pi_role "shell"
  tag_pane_profile "$p_lead_id" "$m_lead" "$mode" "$budget"
  tag_pane_profile "$p_w1_id" "$m_w1" "$mode" "$budget"
  tag_pane_profile "$p_w2_id" "$m_w2" "$mode" "$budget"
  tmux select-pane -t "$p_lead_id" -T "lead"
  tmux select-pane -t "$p_w1_id" -T "worker1"
  tmux select-pane -t "$p_w2_id" -T "worker2"
  tmux select-pane -t "$p_shell_id" -T "shell"

  tmux set-option -t "$SESSION" allow-rename off
  tmux set-option -t "$SESSION" pane-border-status top
  tmux set-option -t "$SESSION" pane-border-format " #[fg=cyan]#{pane_index}:#[bold]#{@pi_role}#[nobold] (#{pane_current_path}) "
  tmux set-option -t "$SESSION" status-left "#[fg=cyan][PI-SWARM:$task_id] "
  tmux set-option -t "$SESSION" status-right "#[fg=yellow]Mode:${mode} Cap:\$${budget} | %H:%M "
  tmux set-option -t "$SESSION" mouse on

  # Window 1: live ops dashboard
  local dash_cmd
  dash_cmd='while true; do clear; echo "=== PI LEGION SWARM OPS ($(date "+%Y-%m-%d %H:%M:%S")) ==="; echo ""; echo "[tmux wall panes]"; tmux list-panes -t "'"$SESSION"':wall" -F "  pane #P [#{@pi_role}]: #{pane_current_path} (#{pane_current_command})" 2>/dev/null || true; echo ""; echo "[Ollama (:11434)]"; curl -fsS --max-time 2 http://localhost:11434/api/ps 2>/dev/null | jq -r ".models[]? | \"  LOADED: \" + .name + \" (VRAM: \" + ((.size_vram/1073741824*10|floor)/10|tostring) + \" GB, expires: \" + .expires_at + \")\"" 2>/dev/null || echo "  (idle or unreachable)"; echo ""; echo "[.swarm state files]"; for f in "'"$SWARM_DIR"'"/*.json; do [ -f "$f" ] || continue; jq -r "\"  \" + .id + \" | status=\" + .status + \" | mode=\" + (.mode//\"hybrid\") + \" | cost=$\" + (.cost|tostring) + \"/$\" + (.budget|tostring) + \" | branch=\" + .branch" "$f" 2>/dev/null || true; done; echo ""; echo "Keys: Ctrl-b z (zoom) | Ctrl-b arrows (switch pane) | Ctrl-b w (windows) | Ctrl-b d (detach)"; sleep 5; done'
  local ops_pane_id
  ops_pane_id="$(tmux new-window -P -F '#{pane_id}' -t "$SESSION" -n "ops" "bash -lc '$dash_cmd'")"
  tmux set-option -p -t "$ops_pane_id" @pi_role "ops"
  tmux select-window -t "$SESSION:wall"
  tmux select-pane -t "$p_lead_id"
}

respawn_wall_in_place() {
  local repo="$1"
  local task_id="$2"
  local wt1="$3"
  local wt2="$4"
  local purpose="$5"
  local mode="$6"
  local budget="$7"
  local m_lead="$8"
  local m_w1="$9"
  local m_w2="${10}"
  local lead_strict="${11:-1}"
  local scope="${12:-all}"

  if [[ -z "$(requested_profile "$m_lead" "$mode" "$budget")" || -z "$(requested_profile "$m_w1" "$mode" "$budget")" || -z "$(requested_profile "$m_w2" "$mode" "$budget")" ]]; then
    load_moonshot_key_if_needed
  fi

  local p_lead p_w1 p_w2
  p_lead="$(role_prompt_file lead "$task_id" "$repo" "$wt1" "$wt2" "$mode" "$budget" "$(requested_profile "$m_lead" "$mode")")"
  p_w1="$(role_prompt_file worker1 "$task_id" "$repo" "$wt1" "$wt2" "$mode" "$budget" "$(requested_profile "$m_w1" "$mode")")"
  p_w2="$(role_prompt_file worker2 "$task_id" "$repo" "$wt1" "$wt2" "$mode" "$budget" "$(requested_profile "$m_w2" "$mode")")"

  if ! tmux has-session -t "$SESSION" 2>/dev/null; then
    create_wall_session "$repo" "$task_id" "$wt1" "$wt2" "$purpose" "$mode" "$budget" "$m_lead" "$m_w1" "$m_w2" "$lead_strict"
    return 0
  fi

  tag_existing_panes

  local pid_lead pid_w1 pid_w2 pid_shell
  pid_lead="$(find_pane_by_role lead || true)"
  pid_w1="$(find_pane_by_role worker1 || true)"
  pid_w2="$(find_pane_by_role worker2 || true)"
  pid_shell="$(find_pane_by_role shell || true)"

  if [[ -z "$pid_lead" || -z "$pid_w1" || -z "$pid_w2" || -z "$pid_shell" ]]; then
    echo "[ERROR] Expected 4 wall panes (lead/worker1/worker2/shell) in session '$SESSION:wall'; refuse to create duplicates." >&2
    exit 1
  fi

  # Check real uncommitted work in currently attached worker directories before respawning
  local -a checked_panes=()
  [[ "$scope" == lead ]] || checked_panes=("$pid_w1" "$pid_w2")
  for check_pid in "${checked_panes[@]}"; do
    local cur_dir
    cur_dir="$(tmux display-message -p -t "$check_pid" '#{pane_current_path}' 2>/dev/null || true)"
    if [[ -n "$cur_dir" && -d "$cur_dir" && -e "$cur_dir/.git" ]]; then
      local dirty
      dirty="$(git -C "$cur_dir" status --porcelain 2>/dev/null | grep -Ev '^\?\? (__pycache__/|\.pytest_cache/|\.swarm/|.*\.pyc$)' || true)"
      if [[ -n "$dirty" ]]; then
        echo "[ERROR] Refusing to reset pane $check_pid: uncommitted changes in $cur_dir. Commit or stash first." >&2
        exit 3
      fi
    fi
  done

  local cmd_lead cmd_w1 cmd_w2 cmd_shell
  cmd_lead="$(pane_launch_cmd lead "$task_id" "$m_lead" "$p_lead" "$repo" "$mode" "$budget" "$purpose" "$lead_strict")"
  cmd_w1="$(pane_launch_cmd worker1 "$task_id" "$m_w1" "$p_w1" "$wt1" "$mode" "$budget" "$purpose" "0")"
  cmd_w2="$(pane_launch_cmd worker2 "$task_id" "$m_w2" "$p_w2" "$wt2" "$mode" "$budget" "$purpose" "0")"
  cmd_shell="$(pane_launch_cmd shell "$task_id" "bash" "" "$wt1" "$mode" "$budget" "$purpose" "0")"

  tmux respawn-pane -k -t "$pid_lead" -c "$repo" "$cmd_lead"
  tag_pane_profile "$pid_lead" "$m_lead" "$mode" "$budget"
  if [[ "$scope" != lead ]]; then
    tmux respawn-pane -k -t "$pid_w1" -c "$wt1" "$cmd_w1"
    tag_pane_profile "$pid_w1" "$m_w1" "$mode" "$budget"
    tmux respawn-pane -k -t "$pid_w2" -c "$wt2" "$cmd_w2"
    tag_pane_profile "$pid_w2" "$m_w2" "$mode" "$budget"
    tmux respawn-pane -k -t "$pid_shell" -c "$wt1" "$cmd_shell"
  fi

  tmux set-option -p -t "$pid_lead" @pi_role "lead"
  tmux set-option -p -t "$pid_w1" @pi_role "worker1"
  tmux set-option -p -t "$pid_w2" @pi_role "worker2"
  tmux set-option -p -t "$pid_shell" @pi_role "shell"
  tmux set-option -t "$SESSION" status-left "#[fg=cyan][PI-SWARM:$task_id] "
  tmux set-option -t "$SESSION" status-right "#[fg=yellow]Mode:${mode} Cap:\$${budget} | %H:%M "
}

cmd="${1:-start}"
case "$cmd" in
  start)
    check_deps
    repo="${2:-$CODE_DIR}"
    raw_id="${3:-default}"
    repo="${repo/#\~/$HOME}"
    task_id="$(sanitize_id "$raw_id" 40)"
    [[ -z "$task_id" ]] && task_id="default"
    if ! tmux has-session -t "$SESSION" 2>/dev/null; then
      check_wall_profiles hybrid "$BUDGET_CAP" "$LEAD_MODEL" "$WORKER1_MODEL" "$WORKER2_MODEL"
    fi
    create_wall_session "$repo" "$task_id" "$repo" "$repo" "Interactive Pi Swarm" "hybrid" "$BUDGET_CAP" "$LEAD_MODEL" "$WORKER1_MODEL" "$WORKER2_MODEL" "${PI_LEAD_STRICT:-0}"
    if [[ -t 1 ]]; then
      exec tmux attach-session -t "$SESSION"
    else
      echo "[OK] tmux session '$SESSION' ready (4-pane wall: lead/worker1/worker2/shell + ops)."
    fi
    ;;

  tag-panes)
    check_deps
    tag_existing_panes
    tmux list-panes -s -t "$SESSION" -F "  win=#{window_name} pane=#{pane_index}(#{pane_id}) @pi_role=#{@pi_role} cmd=#{pane_current_command} dir=#{pane_current_path}"
    ;;

  reset-wall)
    check_deps
    repo="${2:?repo path required}"
    repo="${repo/#\~/$HOME}"
    task_id="$(sanitize_id "${3:-fresh}" 40)"
    scope="${4:-all}"
    [[ -n "$task_id" && ( "$scope" == all || "$scope" == lead ) ]] || { usage; exit 1; }
    wall_profiles="$(tmux list-panes -t "$SESSION:wall" -F '#{@pi_role}|#{@pi_local_profile}' 2>/dev/null || true)"
    lead_model="$(wall_reset_model lead)"
    w1_model="$(wall_reset_model worker1)"
    w2_model="$(wall_reset_model worker2)"
    if [[ "$scope" == lead && -n "$wall_profiles" ]]; then
      check_wall_profiles free 0 "$lead_model"
    else
      check_wall_profiles free 0 "$lead_model" "$w1_model" "$w2_model"
    fi
    mkdir -p "$repo"
    respawn_wall_in_place "$repo" "$task_id" "$repo" "$repo" "Interactive local project" free 0 \
      "$lead_model" "$w1_model" "$w2_model" 0 "$scope"
    if [[ "$scope" == all ]]; then
      rm -f "$SWARM_DIR/ACTIVE"
    fi
    ;;

  check-vram)
    req_model="${2:-ollama/qwen3.8:27b}"
    if check_vram_guard "$req_model" "0"; then
      echo "[OK] VRAM admission check passed for '$req_model' (Ollama: $(ollama_status))."
    else
      exit 2
    fi
    ;;

  job-init)
    check_deps
    shift
    fresh_flag=""
    positional=()
    while [[ $# -gt 0 ]]; do
      case "$1" in
        --fresh)
          fresh_flag="--fresh"
          shift
          ;;
        *)
          positional+=("$1")
          shift
          ;;
      esac
    done

    repo="${positional[0]:-}"
    raw_id="${positional[1]:-}"
    mode="${positional[2]:-hybrid}"
    budget="${positional[3]:-$BUDGET_CAP}"
    purpose="${positional[4]:-Swarm task $raw_id}"
    if [[ -z "$repo" || -z "$raw_id" ]]; then usage; exit 1; fi
    repo="${repo/#\~/$HOME}"
    if [[ "$repo" == /mnt/[a-zA-Z]/* ]]; then
      echo "[ERROR] Refusing /mnt/c repo path ($repo). Use ~/code/<repo>." >&2
      exit 1
    fi
    # Cap base task_id to 31 chars so "${task_id}-worker1" fits within unified 40-char cap
    task_id="$(sanitize_id "$raw_id" 31)"
    if [[ -z "$task_id" ]]; then
      echo "[ERROR] Invalid task ID: '$raw_id'" >&2
      exit 1
    fi

    # Initialize git repo under ~/code if new
    if [[ ! -d "$repo" ]]; then
      mkdir -p "$repo"
    fi
    repo="$(realpath "$repo")"
    if [[ ! -d "$repo/.git" ]]; then
      git -C "$repo" init -b main >/dev/null
      if [[ ! -f "$repo/README.md" ]]; then
        printf '# %s\n\n%s\n' "$(basename "$repo")" "$purpose" > "$repo/README.md"
      fi
      git -C "$repo" add -A
      git -C "$repo" commit -m "chore: initialize $(basename "$repo") for swarm task $task_id" >/dev/null
    fi
    for excl in ".swarm/" "__pycache__/" "*.pyc" ".pytest_cache/"; do
      if ! grep -qxF "$excl" "$repo/.git/info/exclude" 2>/dev/null; then
        echo "$excl" >> "$repo/.git/info/exclude"
      fi
    done

    # Select models based on mode (free vs hybrid)
    local_lead="$LEAD_MODEL"
    local_w1="$WORKER1_MODEL"
    local_w2="$WORKER2_MODEL"
    if [[ "$mode" == "free" ]]; then
      local_lead="local/$LOCAL_PROFILE"
      local_w1="$local_lead"
      local_w2="$local_lead"
      budget="0"
    fi

    check_wall_profiles "$mode" "$budget" "$local_lead" "$local_w1" "$local_w2"

    # 1. Pre-dispatch git checkpoint tag
    ckpt="$("$WORKTREE_HELPER" checkpoint "$repo" "$task_id")"
    echo "[CHECKPOINT] $ckpt"

    # 2. Real git worktrees for worker1 and worker2
    if [[ -n "$fresh_flag" ]]; then
      wt1="$("$WORKTREE_HELPER" create --fresh "$repo" "${task_id}-worker1")"
      wt2="$("$WORKTREE_HELPER" create --fresh "$repo" "${task_id}-worker2")"
    else
      wt1="$("$WORKTREE_HELPER" create "$repo" "${task_id}-worker1")"
      wt2="$("$WORKTREE_HELPER" create "$repo" "${task_id}-worker2")"
    fi
    echo "[WORKTREE] worker1=$wt1 (pi/${task_id}-worker1)"
    echo "[WORKTREE] worker2=$wt2 (pi/${task_id}-worker2)"

    # 3. Write .swarm/<task-id>.json v2 + ACTIVE pointer
    write_state_json "$task_id" "$repo" "pi/${task_id}-worker1" "pi/${task_id}-worker2" "$wt1" "$wt2" "$ckpt" "planning" "0" "$purpose" "$mode" "$budget" "$local_lead" "$local_w1" "$local_w2"
    echo "[STATE] $SWARM_DIR/${task_id}.json"

    # 4. In-place respawn of wall panes (NO tmux kill-session! lead_strict=1 by default)
    lead_strict="1"
    if [[ "${PI_LEAD_ALLOW_EDITS:-0}" == "1" ]]; then
      lead_strict="0"
    fi
    respawn_wall_in_place "$repo" "$task_id" "$wt1" "$wt2" "$purpose" "$mode" "$budget" "$local_lead" "$local_w1" "$local_w2" "$lead_strict"
    echo "[OK] Swarm job '$task_id' initialized in-place (mode=$mode, budget=\$$budget, lead_strict=$lead_strict)."
    ;;

  dispatch)
    # Backward-compatible alias that uses safe in-place job-init (no kill-session!)
    check_deps
    repo="${2:-}"
    raw_id="${3:-}"
    purpose="${4:-Swarm task $raw_id}"
    exec "$0" job-init "$repo" "$raw_id" "hybrid" "$BUDGET_CAP" "$purpose"
    ;;

  delegate)
    check_deps
    role="${2:-}"
    msg="${3:-}"
    task_id="$(sanitize_id "${4:-$(active_task_id)}" 40)"
    if [[ -z "$role" || -z "$msg" ]]; then usage; exit 1; fi
    if [[ "$role" != "worker1" && "$role" != "worker2" && "$role" != "shell" ]]; then
      echo "[ERROR] delegate target must be worker1, worker2, or shell (got '$role')." >&2
      exit 1
    fi
    pane_id="$(find_pane_by_role "$role" || true)"
    if [[ -z "$pane_id" ]]; then
      echo "[ERROR] Role pane '$role' not found in session '$SESSION:wall'." >&2
      exit 1
    fi

    # Update .swarm/<task>.json assignment + status (atomic PID-unique temp + non-empty guard)
    if [[ -n "$task_id" && -s "$SWARM_DIR/${task_id}.json" ]]; then
      sf="$SWARM_DIR/${task_id}.json"
      tmp="${sf}.tmp.$$"
      now="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
      if [[ "$role" == "shell" ]]; then
        jq --arg cmd "$msg" --arg now "$now" \
          '.status = (if .status == "planning" then "running" else .status end) | .updated_at = $now | .workers.shell.status = "busy" | .workers.shell.last_cmd = $cmd | .workers.shell.updated_at = $now' \
          "$sf" > "$tmp" && [[ -s "$tmp" ]] && mv "$tmp" "$sf" || rm -f "$tmp"
      else
        jq --arg r "$role" --arg a "$msg" --arg now "$now" \
          '.status = (if .status == "planning" then "delegated" else "running" end) | .updated_at = $now | .workers[$r].status = "busy" | .workers[$r].assignment = $a | .workers[$r].updated_at = $now' \
          "$sf" > "$tmp" && [[ -s "$tmp" ]] && mv "$tmp" "$sf" || rm -f "$tmp"
      fi
      chmod 644 "$sf"
      repo_path="$(jq -r '.repo // empty' "$sf")"
      if [[ -n "$repo_path" && -d "$repo_path/.swarm" ]]; then
        cp "$sf" "$repo_path/.swarm/${task_id}.json" && chmod 644 "$repo_path/.swarm/${task_id}.json"
      fi
    fi

    tmux send-keys -t "$pane_id" -l "$msg"
    tmux send-keys -t "$pane_id" Enter
    echo "[DELEGATED] role=$role pane=$pane_id task=${task_id:-none}"
    ;;

  job-done)
    check_deps
    task_id="$(sanitize_id "${2:-$(active_task_id)}" 40)"
    rec="${3:-Ready for Brian to review and approve merge.}"
    if [[ -z "$task_id" || ! -f "$SWARM_DIR/${task_id}.json" ]]; then
      echo "[ERROR] Active state file not found for task '$task_id'." >&2
      exit 1
    fi
    sf="$SWARM_DIR/${task_id}.json"
    tmp="${sf}.tmp.$$"
    wt1="$(jq -r '.worktrees.worker1 // empty' "$sf")"
    wt2="$(jq -r '.worktrees.worker2 // empty' "$sf")"
    c1="$( [[ -n "$wt1" && -e "$wt1/.git" ]] && git -C "$wt1" rev-parse --short HEAD 2>/dev/null || echo "" )"
    c2="$( [[ -n "$wt2" && -e "$wt2/.git" ]] && git -C "$wt2" rev-parse --short HEAD 2>/dev/null || echo "" )"
    now="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    jq --arg rec "$rec" --arg c1 "$c1" --arg c2 "$c2" --arg now "$now" \
      '.status = "done" | .merge_approved = false | .merge_recommendation = $rec | .updated_at = $now | .workers.lead.status = "done" | .workers.worker1.commit = $c1 | .workers.worker1.status = "done" | .workers.worker2.commit = $c2 | .workers.worker2.status = "done" | .workers.shell.status = "done"' \
      "$sf" > "$tmp" && [[ -s "$tmp" ]] && mv "$tmp" "$sf" || rm -f "$tmp"
    chmod 644 "$sf"
    repo_path="$(jq -r '.repo // empty' "$sf")"
    if [[ -n "$repo_path" && -d "$repo_path/.swarm" ]]; then
      cp "$sf" "$repo_path/.swarm/${task_id}.json" && chmod 644 "$repo_path/.swarm/${task_id}.json"
    fi
    echo "[DONE] Task '$task_id' marked done (merge_approved=false; awaiting Brian's approval)."
    echo "Run '~/pi-swarm.sh approve-merge $task_id' from a human terminal when ready to review & merge."
    cat "$sf"
    ;;

  approve-merge)
    # Hard human-only gate: refuse if invoked by any Pi agent process
    if [[ -n "${PI_ROLE:-}" ]]; then
      echo "[ERROR] approve-merge is HUMAN-ONLY and cannot be executed by a Pi agent (PI_ROLE=$PI_ROLE)." >&2
      exit 4
    fi
    check_deps
    shift
    do_cleanup=0
    raw_id=""
    while [[ $# -gt 0 ]]; do
      case "$1" in
        --cleanup)
          do_cleanup=1
          shift
          ;;
        *)
          if [[ -z "$raw_id" ]]; then
            raw_id="$1"
          fi
          shift
          ;;
      esac
    done

    task_id="$(sanitize_id "${raw_id:-$(active_task_id)}" 40)"
    if [[ -z "$task_id" || ! -f "$SWARM_DIR/${task_id}.json" ]]; then
      echo "[ERROR] State file not found for task '${task_id:-<empty>}'." >&2
      exit 1
    fi

    sf="$SWARM_DIR/${task_id}.json"
    repo_path="$(jq -r '.repo // empty' "$sf")"
    b1="$(jq -r '.branches.worker1 // .branch // empty' "$sf")"
    b2="$(jq -r '.branches.worker2 // empty' "$sf")"
    rec="$(jq -r '.merge_recommendation // empty' "$sf")"

    if [[ -z "$repo_path" || ! -d "$repo_path/.git" ]]; then
      echo "[ERROR] Repository not found at '$repo_path'." >&2
      exit 1
    fi

    base_branch="$(git -C "$repo_path" symbolic-ref --short HEAD 2>/dev/null || echo main)"
    dirty="$(git -C "$repo_path" status --porcelain 2>/dev/null | grep -Ev '^\?\? (__pycache__/|\.pytest_cache/|\.swarm/|.*\.pyc$)' || true)"
    if [[ -n "$dirty" ]]; then
      echo "[ERROR] Main repository '$repo_path' has uncommitted changes. Clean or stash before merging." >&2
      exit 2
    fi

    echo "================================================================"
    echo "  Pi Legion Human Merge Gate — Task: $task_id"
    echo "================================================================"
    echo "Repo        : $repo_path"
    echo "Base branch : $base_branch"
    [[ -n "$rec" ]] && echo "Lead note   : $rec"
    echo ""

    branches_to_merge=()
    for br in "$b1" "$b2"; do
      [[ -n "$br" ]] || continue
      if ! git -C "$repo_path" show-ref --verify --quiet "refs/heads/$br"; then
        echo "[INFO] Branch '$br' does not exist — skipping."
        continue
      fi
      ahead="$(git -C "$repo_path" rev-list --count "${base_branch}..${br}" 2>/dev/null || echo 0)"
      if [[ "$ahead" -eq 0 ]]; then
        echo "[INFO] Branch '$br' has 0 new commits ahead of '$base_branch' — skipping."
        continue
      fi
      branches_to_merge+=("$br")
      echo "--- Branch: $br ($ahead commit(s) ahead of $base_branch) ---"
      git -C "$repo_path" log --oneline "${base_branch}..${br}"
      echo ""
      git -C "$repo_path" diff --stat "${base_branch}...${br}"
      echo ""
    done

    if [[ ${#branches_to_merge[@]} -eq 0 ]]; then
      echo "[INFO] No unmerged worker commits found for task '$task_id'."
      exit 0
    fi

    if [[ ! -r /dev/tty ]]; then
      echo "[ERROR] approve-merge requires an interactive human terminal (/dev/tty) for [y/N] confirmation." >&2
      exit 5
    fi

    printf 'Approve --no-ff merge of [%s] into %s? [y/N]: ' "${branches_to_merge[*]}" "$base_branch" > /dev/tty
    IFS= read -r answer < /dev/tty
    case "$answer" in
      y|Y|yes|YES)
        ;;
      *)
        echo "[ABORTED] Merge cancelled by human."
        exit 0
        ;;
    esac

    git -C "$repo_path" checkout "$base_branch"
    for br in "${branches_to_merge[@]}"; do
      echo "[MERGE] Merging $br -> $base_branch (--no-ff)..."
      git -C "$repo_path" merge --no-ff "$br" -m "merge(pi-swarm): approve ${task_id} (${br})"
    done

    now="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    tmp="${sf}.tmp.$$"
    jq --arg now "$now" \
      '.merge_approved = true | .status = "merged" | .merged_at = $now | .updated_at = $now' \
      "$sf" > "$tmp" && [[ -s "$tmp" ]] && mv "$tmp" "$sf" || rm -f "$tmp"
    chmod 644 "$sf"
    if [[ -d "$repo_path/.swarm" ]]; then
      cp "$sf" "$repo_path/.swarm/${task_id}.json" && chmod 644 "$repo_path/.swarm/${task_id}.json"
    fi
    echo "[MERGED] Task '$task_id' merged into '$base_branch' (merge_approved=true, status=merged)."

    if [[ "$do_cleanup" -eq 1 ]]; then
      "$WORKTREE_HELPER" remove "$repo_path" "${task_id}-worker1" || true
      "$WORKTREE_HELPER" remove "$repo_path" "${task_id}-worker2" || true
    fi
    ;;

  send)
    role="${2:-}"
    msg="${3:-}"
    if [[ -z "$role" || -z "$msg" ]]; then usage; exit 1; fi
    pane_id="$(find_pane_by_role "$role" || true)"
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
    pane_id="$(find_pane_by_role "$role" || true)"
    if [[ -z "$pane_id" ]]; then
      echo "[ERROR] Role pane '$role' not found in session '$SESSION:wall'." >&2
      exit 1
    fi
    tmux capture-pane -t "$pane_id" -p -S "-$lines"
    ;;

  state)
    task_id="$(sanitize_id "${2:-$(active_task_id)}" 40)"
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
      tmp="${sf}.tmp.$$"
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
    shift

    repo="${1:-}"
    raw_id="${2:-}"
    model="${3:-$DEFAULT_MODEL}"
    purpose="${4:-Task $raw_id}"
    if [[ -z "$repo" || -z "$raw_id" ]]; then usage; exit 1; fi
    repo="${repo/#\~/$HOME}"
    task_id="$(sanitize_id "$raw_id" 40)"
    if [[ -z "$task_id" ]]; then
      echo "[ERROR] Invalid task ID: '$raw_id'" >&2
      exit 1
    fi

    launch_mode=hybrid
    [[ "${PI_FREE_MODE:-0}" != 1 ]] || launch_mode=free
    profile="$(requested_profile "$model" "$launch_mode")"
    check_local_profile "$profile"
    if ! tmux has-session -t "$SESSION" 2>/dev/null; then
      check_wall_profiles hybrid "$BUDGET_CAP" "$LEAD_MODEL" "$WORKER1_MODEL" "$WORKER2_MODEL"
    fi
    create_wall_session "$repo" "$task_id" "$repo" "$repo" "$purpose"

    active_agents="$(tmux list-windows -t "$SESSION" -F '#W' | grep -c '^agent-' || true)"
    if [[ "$active_agents" -ge "$MAX_PARALLEL" ]]; then
      echo "[WARN] Already running $active_agents extra agent(s) (PI_MAX_PARALLEL=$MAX_PARALLEL)." >&2
      exit 2
    fi

    wt_path="$("$WORKTREE_HELPER" create "$repo" "$task_id")"
    win_name="agent-$(sanitize_id "$task_id" 20)"
    log_file="$LOG_DIR/${win_name}-$(date +%Y%m%d-%H%M%S).log"

    safe_purpose="$(sanitize_inline "$purpose" 180)"
    safe_model="$(sanitize_inline "$model" 80)"
    free_env=""
    key_guard=""
    eff_budget="$BUDGET_CAP"
    if [[ "$safe_model" == "fallback/free" || "${PI_FREE_MODE:-0}" == "1" || "$eff_budget" =~ ^0+(\.0+)?$ ]]; then
      free_env="PI_FREE_MODE=1"
      key_guard="unset MOONSHOT_API_KEY MISTRAL_API_KEY;"
      eff_budget="0"
    fi

    if [[ -n "$profile" ]]; then
      spawn_prompt="$SWARM_DIR/prompt-${task_id}-agent.txt"
      printf 'Task ID: %s\nPurpose: %s\nWork only in /workspace. Never merge, push, or access secrets.\n' "$task_id" "$purpose" > "$spawn_prompt"
      launch_cmd="$(pane_launch_cmd agent "$task_id" "$model" "$spawn_prompt" "$wt_path" "$launch_mode" 0 "$purpose")"
    else
      launch_cmd="bash -lc '$key_guard export PATH=\"\$HOME/.npm-global/bin:\$PATH\" PI_TASK_ID=\"$task_id\" PI_PURPOSE=\"$safe_purpose\" PI_BUDGET_CAP_USD=\"$eff_budget\" PI_DAILY_BUDGET_CAP_USD=\"$DAILY_BUDGET_CAP\" ${free_env}; exec pi --model \"$safe_model\"'"
    fi
    tmux new-window -t "$SESSION" -n "$win_name" -c "$wt_path" "$launch_cmd"
    tmux pipe-pane -t "$SESSION:$win_name" -o "cat >> '$log_file'"
    echo "[OK] Spawned $win_name in $wt_path (branch pi/$task_id, log: $log_file)"
    ;;

  status)
    echo "=== Pi Legion Swarm Status ==="
    echo "CodeDir: $CODE_DIR"
    echo "Ollama : $(ollama_status)"
    if tmux has-session -t "$SESSION" 2>/dev/null; then
      echo "Session: $SESSION (RUNNING)"
      tmux list-panes -t "$SESSION:wall" -F "  pane #P [#{@pi_role}]: #{pane_current_path} (#{pane_current_command})" 2>/dev/null || true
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
        jq -r '"  " + .id + " | status=" + .status + " | mode=" + (.mode//"hybrid") + " | branch=" + .branch + " | model=" + .model + " | cost=$" + (.cost|tostring) + "/$" + (.budget|tostring)' "$sf"
      done
    fi
    ;;

  attach)
    exec tmux attach-session -t "$SESSION"
    ;;

  stop)
    task_id="${2:-}"
    if [[ -z "$task_id" ]]; then usage; exit 1; fi
    win_name="agent-$(sanitize_id "$task_id" 20)"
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
    task_id="$(sanitize_id "$raw_id" 31)"
    full_id="$(sanitize_id "$raw_id" 40)"
    "$WORKTREE_HELPER" remove "$repo" "${task_id}-worker1" || true
    "$WORKTREE_HELPER" remove "$repo" "${task_id}-worker2" || true
    "$WORKTREE_HELPER" remove "$repo" "$full_id" || true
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
