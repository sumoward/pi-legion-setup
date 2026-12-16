#!/usr/bin/env bash
# pi-github-dispatch.sh — Headless GitHub Actions -> WSL2 Pi Swarm task runner
# Invoked by the WSL2 self-hosted runner (.github/workflows/pi-swarm-dispatch.yml).
# Clones/updates target repo on WSL ext4 (~/repos/), creates an isolated git worktree
# (branch pi/<task-id>), executes Pi (Kimi-first with automatic free Ollama fallback),
# commits changes on the feature branch, opens a DRAFT PR, and reports back.
# NEVER pushes to main/master, NEVER merges PRs, NEVER prints secrets.

set -euo pipefail

export PATH="$HOME/.npm-global/bin:/usr/local/bin:/usr/bin:/bin:$PATH"

TARGET_REPO="${PI_TARGET_REPO:-${GITHUB_REPOSITORY:-}}"
RAW_TASK_ID="${PI_TASK_ID:-dispatch-$(date +%Y%m%d-%H%M%S)}"
MODEL="${PI_MODEL:-fallback/builder}"
PROMPT="${PI_PROMPT:-}"
OPEN_DRAFT_PR="${PI_OPEN_DRAFT_PR:-true}"
ISSUE_NUMBER="${PI_ISSUE_NUMBER:-}"
DISPATCH_REPO="${GITHUB_REPOSITORY:-$TARGET_REPO}"

if [[ -z "$TARGET_REPO" || ! "$TARGET_REPO" =~ ^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$ ]]; then
  echo "[ERROR] Invalid or missing PI_TARGET_REPO: '$TARGET_REPO' (expected owner/repo)." >&2
  exit 1
fi

if [[ -z "$PROMPT" ]]; then
  echo "[ERROR] PI_PROMPT is empty." >&2
  exit 1
fi

# Pull MOONSHOT_API_KEY dynamically from Windows User env into memory (never stored on disk in WSL)
if [[ -z "${MOONSHOT_API_KEY:-}" ]] && [[ -x /mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe ]]; then
  WIN_KEY="$(/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe -NoProfile -Command "[Environment]::GetEnvironmentVariable('MOONSHOT_API_KEY','User')" 2>/dev/null | tr -d '\r\n' || true)"
  if [[ -n "$WIN_KEY" ]]; then
    export MOONSHOT_API_KEY="$WIN_KEY"
    if [[ -n "${GITHUB_ACTIONS:-}" ]]; then
      echo "::add-mask::$MOONSHOT_API_KEY"
    fi
  fi
  unset WIN_KEY
fi

TASK_ID="$(echo "$RAW_TASK_ID" | tr '[:upper:]' '[:lower:]' | sed -E 's/[^a-z0-9._-]+/-/g; s/^-+//; s/-+$//' | cut -c1-40)"
REPO_NAME="${TARGET_REPO##*/}"
REPO_DIR="$HOME/repos/$REPO_NAME"
LOG_DIR="$HOME/pi-logs"
mkdir -p "$HOME/repos" "$LOG_DIR"
LOG_FILE="$LOG_DIR/gh-${TASK_ID}-$(date +%Y%m%d-%H%M%S).log"

echo "=== Pi Legion GitHub Runner Dispatch ==="
echo "Target Repo : $TARGET_REPO"
echo "Task ID     : $TASK_ID"
echo "Model       : $MODEL"
echo "Work Dir    : $REPO_DIR"
echo "Log File    : $LOG_FILE"

# Clone or refresh repository on WSL ext4
if [[ ! -d "$REPO_DIR/.git" ]]; then
  echo "[DISPATCH] Cloning $TARGET_REPO into $REPO_DIR..."
  if command -v gh >/dev/null 2>&1 && [[ -n "${GH_TOKEN:-}" ]]; then
    gh repo clone "$TARGET_REPO" "$REPO_DIR"
  else
    git clone "https://github.com/${TARGET_REPO}.git" "$REPO_DIR"
  fi
else
  echo "[DISPATCH] Fetching latest origin for $REPO_DIR..."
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

# Run Pi headlessly inside the isolated worktree (damage-control.ts is active)
echo "[DISPATCH] Running Pi ($MODEL)..."
PI_EXIT=0
(
  cd "$WT_DIR"
  export PI_TASK_ID="$TASK_ID"
  export PI_PURPOSE="GitHub dispatch: $TASK_ID"
  pi --model "$MODEL" --no-session -p "$PROMPT" < /dev/null
) > "$LOG_FILE" 2>&1 || PI_EXIT=$?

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
    if [[ -n "${GH_TOKEN:-}" ]]; then
      git -C "$WT_DIR" push -u "https://x-access-token:${GH_TOKEN}@github.com/${TARGET_REPO}.git" "$BRANCH"
    else
      git -C "$WT_DIR" push -u origin "$BRANCH"
    fi
    if command -v gh >/dev/null 2>&1; then
      PR_BODY="Automated draft PR produced by Brian's Legion WSL2 Pi Swarm.\n\n- **Task ID**: \`${TASK_ID}\`\n- **Model**: \`${MODEL}\`\n- **Branch**: \`${BRANCH}\`\n\nHuman or Devin review required before merging."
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
  trap 'rm -f "$COMMENT_FILE"' EXIT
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
  gh issue comment "$ISSUE_NUMBER" --repo "$DISPATCH_REPO" --body-file "$COMMENT_FILE" || true
fi

exit "$PI_EXIT"
