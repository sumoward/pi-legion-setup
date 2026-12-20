#!/usr/bin/env bash
# pi-github-dispatch.sh — Headless GitHub Actions -> WSL2 Pi Swarm task runner
# Invoked by the WSL2 self-hosted runner (.github/workflows/pi-swarm-dispatch.yml).
# Clones/updates target repo on WSL ext4 (~/code/, backward-compatible with ~/repos/),
# creates an isolated git worktree (branch pi/<task-id>), executes Pi, commits changes
# on the feature branch, opens a DRAFT PR, and reports back.
# NEVER pushes to main/master, NEVER merges PRs, NEVER writes secrets to disk or logs.

set -euo pipefail

export PATH="$HOME/.npm-global/bin:$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin:$PATH"

TARGET_REPO="${PI_TARGET_REPO:-${GITHUB_REPOSITORY:-}}"
RAW_TASK_ID="${PI_TASK_ID:-dispatch-$(date +%Y%m%d-%H%M%S)}"
MODEL="${PI_MODEL:-fallback/builder}"
PROMPT="${PI_PROMPT:-}"
OPEN_DRAFT_PR="${PI_OPEN_DRAFT_PR:-true}"
ISSUE_NUMBER="${PI_ISSUE_NUMBER:-}"
DISPATCH_REPO="${GITHUB_REPOSITORY:-$TARGET_REPO}"
CODE_DIR="${PI_CODE_DIR:-$HOME/code}"
FREE_MODE="${PI_FREE_MODE:-0}"

if [[ "$MODEL" == "fallback/free" ]]; then
  FREE_MODE="1"
fi
if [[ "$FREE_MODE" == "1" || "${PI_BUDGET_CAP_USD:-}" =~ ^0+(\.0+)?$ ]]; then
  unset MOONSHOT_API_KEY MISTRAL_API_KEY
  FREE_MODE=1
fi

if [[ -z "$TARGET_REPO" || ! "$TARGET_REPO" =~ ^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$ ]]; then
  echo "[ERROR] Invalid or missing PI_TARGET_REPO: '$TARGET_REPO' (expected owner/repo)." >&2
  exit 1
fi

if [[ -z "$PROMPT" ]]; then
  echo "[ERROR] PI_PROMPT is empty." >&2
  exit 1
fi

# Cross-repo PAT check: default GITHUB_TOKEN only has write access to DISPATCH_REPO
if [[ "$TARGET_REPO" != "$DISPATCH_REPO" && "$OPEN_DRAFT_PR" == "true" && "${PI_HAS_CROSS_REPO_PAT:-0}" != "1" ]]; then
  echo "[ERROR] Cross-repo dispatch to '$TARGET_REPO' (runner repo: '$DISPATCH_REPO') requires a PI_GH_PAT repository secret because github.token is scoped only to '$DISPATCH_REPO'." >&2
  exit 1
fi

# Discover active WSL interop socket when running under systemd or SSH where WSL_INTEROP is unset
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

sanitize_id() {
  echo "$1" | tr '[:upper:]' '[:lower:]' | sed -E 's/[^a-z0-9._-]+/-/g; s/^-+//; s/-+$//' | cut -c1-40 | sed -E 's/-+$//'
}

# Pull MOONSHOT_API_KEY dynamically from Windows User env into memory (never stored on disk in WSL)
if [[ "$FREE_MODE" != "1" && "$MODEL" != ollama/* ]] && [[ -z "${MOONSHOT_API_KEY:-}" ]] && [[ -x /mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe ]]; then
  ensure_wsl_interop || true
  WIN_KEY="$(/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe -NoProfile -Command "[Environment]::GetEnvironmentVariable('MOONSHOT_API_KEY','User')" 2>/dev/null | tr -d '\r\n' || true)"
  if [[ -n "$WIN_KEY" ]]; then
    export MOONSHOT_API_KEY="$WIN_KEY"
    if [[ -n "${GITHUB_ACTIONS:-}" ]]; then
      echo "::add-mask::$MOONSHOT_API_KEY"
    fi
  fi
  unset WIN_KEY
fi

TASK_ID="$(sanitize_id "$RAW_TASK_ID")"
if [[ -z "$TASK_ID" ]]; then
  TASK_ID="dispatch-$(date +%Y%m%d-%H%M%S)"
fi
REPO_NAME="${TARGET_REPO##*/}"
LOG_DIR="${PI_LOG_DIR:-$HOME/pi-logs}"
mkdir -p "$CODE_DIR" "$LOG_DIR"

# Canonical workspace is ~/code/<repo>, with backward-compatible fallback to existing ~/repos/<repo>
if [[ -d "$CODE_DIR/$REPO_NAME/.git" ]]; then
  REPO_DIR="$CODE_DIR/$REPO_NAME"
elif [[ -d "$HOME/repos/$REPO_NAME/.git" ]]; then
  REPO_DIR="$HOME/repos/$REPO_NAME"
else
  REPO_DIR="$CODE_DIR/$REPO_NAME"
fi

LOG_FILE="$LOG_DIR/gh-${TASK_ID}-$(date +%Y%m%d-%H%M%S).log"

# Temporary cleanup targets (askpass helper + comment file)
ASKPASS_FILE=""
COMMENT_FILE=""
cleanup_temp_files() {
  [[ -n "$ASKPASS_FILE" ]] && rm -f "$ASKPASS_FILE"
  [[ -n "$COMMENT_FILE" ]] && rm -f "$COMMENT_FILE"
}
trap cleanup_temp_files EXIT

# Configure transient GIT_ASKPASS so GH_TOKEN never appears in git remote URLs, argv, or logs
setup_transient_git_auth() {
  if [[ -z "${GH_TOKEN:-}" ]]; then
    return 0
  fi
  ASKPASS_FILE="$(mktemp)"
  chmod 700 "$ASKPASS_FILE"
  cat > "$ASKPASS_FILE" <<'EOF'
#!/usr/bin/env bash
case "$1" in
  *Username*) printf '%s\n' "x-access-token" ;;
  *Password*) printf '%s\n' "${GH_TOKEN:-}" ;;
  *) printf '\n' ;;
esac
EOF
  export GIT_ASKPASS="$ASKPASS_FILE"
  export GIT_TERMINAL_PROMPT=0
}

scrub_secrets_in_file() {
  local target_file="$1"
  [[ -f "$target_file" ]] || return 0
  python3 - "$target_file" <<'PY' 2>/dev/null || true
import os, sys
path = sys.argv[1]
secrets = [
    os.environ.get("GH_TOKEN", ""),
    os.environ.get("PI_DISPATCH_GH_TOKEN", ""),
    os.environ.get("MOONSHOT_API_KEY", ""),
    os.environ.get("MISTRAL_API_KEY", ""),
]
secrets = [s for s in secrets if s and len(s) >= 8]
if not secrets:
    sys.exit(0)
with open(path, "r", encoding="utf-8", errors="replace") as f:
    text = f.read()
changed = False
for s in secrets:
    if s in text:
        text = text.replace(s, "[REDACTED]")
        changed = True
if changed:
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
PY
}

setup_transient_git_auth

echo "=== Pi Legion GitHub Runner Dispatch ==="
echo "Target Repo : $TARGET_REPO"
echo "Task ID     : $TASK_ID"
echo "Model       : $MODEL (free_mode=$FREE_MODE)"
echo "Work Dir    : $REPO_DIR"
echo "Log File    : $LOG_FILE"

# Clone or refresh repository on WSL ext4 (clean HTTPS origin URL — never embeds tokens)
if [[ ! -d "$REPO_DIR/.git" ]]; then
  echo "[DISPATCH] Cloning $TARGET_REPO into $REPO_DIR..."
  if command -v gh >/dev/null 2>&1 && [[ -n "${GH_TOKEN:-}" ]]; then
    gh repo clone "$TARGET_REPO" "$REPO_DIR"
  else
    git clone "https://github.com/${TARGET_REPO}.git" "$REPO_DIR"
  fi
else
  echo "[DISPATCH] Fetching latest origin for $REPO_DIR..."
  git -C "$REPO_DIR" remote set-url origin "https://github.com/${TARGET_REPO}.git" 2>/dev/null || true
  git -C "$REPO_DIR" fetch origin --prune
fi

# Determine default base branch
BASE_BRANCH="$(git -C "$REPO_DIR" symbolic-ref --short refs/remotes/origin/HEAD 2>/dev/null | sed 's|^origin/||' || true)"
if [[ -z "$BASE_BRANCH" ]]; then
  BASE_BRANCH="$(git -C "$REPO_DIR" symbolic-ref --short HEAD 2>/dev/null || echo main)"
fi

# Create isolated git worktree + branch pi/<task-id>
WT_DIR="$("$HOME/pi-worktree.sh" create "$REPO_DIR" "$TASK_ID" "origin/$BASE_BRANCH")"
BRANCH="pi/$TASK_ID"
echo "[DISPATCH] Worktree ready: $WT_DIR (branch: $BRANCH, base: $BASE_BRANCH)"

# Run Pi headlessly inside the isolated worktree (damage-control.ts + free-mode.ts active)
echo "[DISPATCH] Running Pi ($MODEL)..."
PI_EXIT=0
(
  cd "$WT_DIR"
  export PI_TASK_ID="$TASK_ID"
  export PI_PURPOSE="GitHub dispatch: $TASK_ID"
  if [[ "$FREE_MODE" == "1" ]]; then
    export PI_FREE_MODE=1
    export PI_BUDGET_CAP_USD=0
    unset MOONSHOT_API_KEY MISTRAL_API_KEY
  fi
  pi --model "$MODEL" --no-session -p "$PROMPT" < /dev/null
) > "$LOG_FILE" 2>&1 || PI_EXIT=$?

scrub_secrets_in_file "$LOG_FILE"
echo "[DISPATCH] Pi finished with exit code $PI_EXIT."
TAIL_OUT="$(tail -n 80 "$LOG_FILE" || true)"
echo "--- Pi output (last 80 lines) ---"
echo "$TAIL_OUT"

PR_URL=""
DIFF_STAT=""
COMMIT_MSG="pi(${TASK_ID}): automated task via Legion WSL2 Pi Swarm"

# Check for file changes in the isolated worktree
CHANGES="$(git -C "$WT_DIR" status --porcelain)"
if [[ -n "$CHANGES" ]]; then
  echo "[DISPATCH] Changes detected in worktree; committing to branch $BRANCH..."
  git -C "$WT_DIR" add -A
  git -C "$WT_DIR" commit -m "$COMMIT_MSG"
  DIFF_STAT="$(git -C "$WT_DIR" show --stat --oneline HEAD)"

  if [[ "$OPEN_DRAFT_PR" == "true" ]]; then
    echo "[DISPATCH] Pushing feature branch $BRANCH and opening Draft PR..."
    git -C "$WT_DIR" push -u "https://github.com/${TARGET_REPO}.git" "$BRANCH"
    if command -v gh >/dev/null 2>&1; then
      PR_BODY="Automated draft PR produced by Brian's Legion WSL2 Pi Swarm.\n\n- **Task ID**: \`${TASK_ID}\`\n- **Model**: \`${MODEL}\`\n- **Branch**: \`${BRANCH}\`\n\nHuman review required before merging."
      PR_URL="$(gh pr create --repo "$TARGET_REPO" --base "$BASE_BRANCH" --head "$BRANCH" --draft --title "pi(${TASK_ID}): draft changes" --body "$(printf '%b' "$PR_BODY")" 2>&1 || true)"
    fi
  fi
else
  echo "[DISPATCH] No file changes made in worktree."
fi

# Write GitHub Actions step summary
if [[ -n "${GITHUB_STEP_SUMMARY:-}" ]]; then
  {
    echo "### Pi Legion Swarm Result (\`$TASK_ID\`)"
    echo ""
    echo "- **Target repo**: \`$TARGET_REPO\`"
    echo "- **Model**: \`$MODEL\`"
    echo "- **Branch**: \`$BRANCH\`"
    echo "- **Pi exit code**: \`$PI_EXIT\`"
    if [[ -n "$PR_URL" ]]; then
      echo "- **Draft PR**: $PR_URL"
    fi
    if [[ -n "$DIFF_STAT" ]]; then
      echo ""
      echo "#### Diff Summary"
      echo '```text'
      echo "$DIFF_STAT"
      echo '```'
    fi
    echo ""
    echo "#### Pi Response (tail)"
    echo '```text'
    echo "$TAIL_OUT"
    echo '```'
  } >> "$GITHUB_STEP_SUMMARY"
fi

# Comment back on the triggering issue if applicable
if [[ -n "$ISSUE_NUMBER" ]] && command -v gh >/dev/null 2>&1; then
  COMMENT_FILE="$(mktemp)"
  {
    echo "### Pi Legion Swarm Completed (\`$TASK_ID\`)"
    echo ""
    echo "- **Repo**: \`$TARGET_REPO\` | **Model**: \`$MODEL\` | **Branch**: \`$BRANCH\` | **Exit**: \`$PI_EXIT\`"
    if [[ -n "$PR_URL" ]]; then
      echo "- **Draft PR**: $PR_URL"
    fi
    if [[ -n "$DIFF_STAT" ]]; then
      echo ""
      echo '```text'
      echo "$DIFF_STAT"
      echo '```'
    fi
    echo ""
    echo "<details><summary>Pi output (last 80 lines)</summary>"
    echo ""
    echo '```text'
    echo "$TAIL_OUT"
    echo '```'
    echo "</details>"
  } > "$COMMENT_FILE"
  GH_TOKEN="${PI_DISPATCH_GH_TOKEN:-${GH_TOKEN:-}}" gh issue comment "$ISSUE_NUMBER" --repo "$DISPATCH_REPO" --body-file "$COMMENT_FILE" || true
fi

exit "$PI_EXIT"
