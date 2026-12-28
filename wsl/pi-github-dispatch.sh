#!/usr/bin/env bash
# pi-github-dispatch.sh — Headless GitHub Actions -> WSL2 Pi Swarm task runner
# Invoked by the WSL2 self-hosted runner (.github/workflows/pi-swarm-dispatch.yml).
# Clones/updates the target repo on WSL ext4 (~/code/<owner>/<repo>),
# creates an isolated git worktree (branch pi/<task-id>), executes Pi, commits changes
# on the feature branch, opens a DRAFT PR, and reports back.
# NEVER pushes to main/master, NEVER merges PRs, NEVER writes secrets to disk or logs.

set -euo pipefail

export PATH="$HOME/.npm-global/bin:$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin:$PATH"

TARGET_REPO="${PI_TARGET_REPO:-${GITHUB_REPOSITORY:-}}"
RAW_TASK_ID="${PI_TASK_ID:-dispatch-$(date +%Y%m%d-%H%M%S)}"
PROFILE="${PI_LOCAL_PROFILE:-basalt}"
SCRIPT_DIR="$(dirname "$(realpath "${BASH_SOURCE[0]:-$0}")")"
LOCAL_RUNNER="${PI_LOCAL_RUNNER:-$SCRIPT_DIR/pi_local.py}"
WORKTREE_HELPER="${PI_WORKTREE_HELPER:-$SCRIPT_DIR/pi-worktree.sh}"
GIT_GUARD="$SCRIPT_DIR/pi_git_guard.py"
if [[ ! -f "$WORKTREE_HELPER" && -z "${PI_WORKTREE_HELPER:-}" ]]; then
  WORKTREE_HELPER="$HOME/pi-worktree.sh"
fi
if [[ ! -f "$LOCAL_RUNNER" && -z "${PI_LOCAL_RUNNER:-}" ]]; then
  LOCAL_RUNNER="$HOME/.local/share/pi-swarm/wsl/pi_local.py"
fi
PROMPT="${PI_PROMPT:-}"
OPEN_DRAFT_PR="${PI_OPEN_DRAFT_PR:-true}"
ISSUE_NUMBER="${PI_ISSUE_NUMBER:-}"
DISPATCH_REPO="${GITHUB_REPOSITORY:-$TARGET_REPO}"
CODE_DIR="${PI_CODE_DIR:-$HOME/code}"
case "${PI_MODEL:-}" in
  ""|fallback/free) ;;
  basalt/qwen4|ollama/qwen3.5:9b) PROFILE="${PI_MODEL%%/*}" ;;
  *) echo "Held: use PI_LOCAL_PROFILE=basalt or ollama; no model fallback." >&2; exit 69 ;;
esac
MODEL="local/$PROFILE"
unset MOONSHOT_API_KEY MISTRAL_API_KEY

if [[ -z "$TARGET_REPO" || ! "$TARGET_REPO" =~ ^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$ ]]; then
  echo "[ERROR] Invalid or missing PI_TARGET_REPO: '$TARGET_REPO' (expected owner/repo)." >&2
  exit 1
fi
REPO_KEY="${TARGET_REPO,,}"
case "/$REPO_KEY/" in
  */./*|*/../*)
    echo "[ERROR] Invalid PI_TARGET_REPO: expected owner/repo, not a path." >&2
    exit 1 ;;
esac

if [[ -z "$PROMPT" ]]; then
  echo "[ERROR] PI_PROMPT is empty." >&2
  exit 1
fi

if [[ "$PROFILE" != basalt && "$PROFILE" != ollama ]] || [[ ! -f "$LOCAL_RUNNER" ]]; then
  echo "Held: an explicit basalt or ollama profile and installed local runner are required." >&2
  exit 69
fi

# Cross-repo PAT check: default GITHUB_TOKEN only has write access to DISPATCH_REPO
if [[ "$TARGET_REPO" != "$DISPATCH_REPO" && "$OPEN_DRAFT_PR" == "true" && "${PI_HAS_CROSS_REPO_PAT:-0}" != "1" ]]; then
  echo "[ERROR] Cross-repo dispatch to '$TARGET_REPO' (runner repo: '$DISPATCH_REPO') requires a PI_GH_PAT repository secret because github.token is scoped only to '$DISPATCH_REPO'." >&2
  exit 1
fi

sanitize_id() {
  local cleaned base
  cleaned="$(printf '%s' "$1" | tr '[:upper:]' '[:lower:]' | sed -E 's/[^a-z0-9._-]+/-/g; s/^-+//; s/-+$//')"
  if [[ "$cleaned" =~ ^(.+)-(worker[123])$ ]]; then
    base="$(printf '%s' "${BASH_REMATCH[1]}" | cut -c1-31 | sed -E 's/-+$//')"
    printf '%s-%s\n' "${base:-task}" "${BASH_REMATCH[2]}"
  else
    printf '%s' "$cleaned" | cut -c1-40 | sed -E 's/-+$//'
  fi
}

python3 "$LOCAL_RUNNER" "$PROFILE" --check

TASK_ID="$(sanitize_id "$RAW_TASK_ID")"
if [[ -z "$TASK_ID" ]]; then
  TASK_ID="dispatch-$(date +%Y%m%d-%H%M%S)"
fi
REPO_DIR="$CODE_DIR/$REPO_KEY"
LOG_DIR="${PI_LOG_DIR:-$HOME/pi-logs}"
mkdir -p "$(dirname "$REPO_DIR")" "$LOG_DIR"

LOG_FILE="$LOG_DIR/gh-${TASK_ID}-$(date +%Y%m%d-%H%M%S).log"

# Temporary cleanup targets (askpass helper + comment file)
ASKPASS_FILE=""
COMMENT_FILE=""
cleanup_temp_files() {
  if [[ -n "$ASKPASS_FILE" ]]; then rm -f "$ASKPASS_FILE"; fi
  if [[ -n "$COMMENT_FILE" ]]; then rm -f "$COMMENT_FILE"; fi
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

# Git in the job's worktree never needs a token, a hook or a file-system monitor.
job_git() {
  env -u GH_TOKEN -u PI_DISPATCH_GH_TOKEN -u GIT_ASKPASS \
    git -C "$WT_DIR" -c core.fsmonitor=false -c core.hooksPath=/dev/null "$@"
}

echo "=== Pi Legion GitHub Runner Dispatch ==="
echo "Target Repo : $TARGET_REPO"
echo "Task ID     : $TASK_ID"
echo "Model       : $MODEL"
echo "Work Dir    : $REPO_DIR"
echo "Log File    : $LOG_FILE"

# Clone or refresh repository on WSL ext4 (clean HTTPS origin URL — never embeds tokens)
verify_origin() {
  local origin
  origin="$(git -C "$REPO_DIR" config --local --get-all remote.origin.url 2>/dev/null)" || origin=""
  origin="${origin,,}"
  case "${origin%.git}" in
    "https://github.com/$REPO_KEY"|"git@github.com:$REPO_KEY"|"ssh://git@github.com/$REPO_KEY") return 0 ;;
  esac
  echo "[ERROR] Checkout origin does not match $TARGET_REPO: $REPO_DIR" >&2
  return 1
}

if [[ ! -e "$REPO_DIR" && ! -L "$REPO_DIR" ]]; then
  echo "[DISPATCH] Cloning $TARGET_REPO into $REPO_DIR..."
  if command -v gh >/dev/null 2>&1 && [[ -n "${GH_TOKEN:-}" ]]; then
    gh repo clone "$TARGET_REPO" "$REPO_DIR"
  else
    git clone "https://github.com/${TARGET_REPO}.git" "$REPO_DIR"
  fi
  verify_origin
else
  if [[ ! -d "$REPO_DIR/.git" ]]; then
    echo "[ERROR] Dispatch path is not a repository checkout: $REPO_DIR" >&2
    exit 1
  fi
  verify_origin
  echo "[DISPATCH] Fetching latest origin for $REPO_DIR..."
  git -C "$REPO_DIR" fetch origin --prune
fi

# Determine default base branch
BASE_BRANCH="$(git -C "$REPO_DIR" symbolic-ref --short refs/remotes/origin/HEAD 2>/dev/null | sed 's|^origin/||' || true)"
if [[ -z "$BASE_BRANCH" ]]; then
  BASE_BRANCH="$(git -C "$REPO_DIR" symbolic-ref --short HEAD 2>/dev/null || echo main)"
fi

BRANCH="pi/$TASK_ID"
REMOTE_TASK="refs/remotes/origin/$BRANCH"
START_REF="origin/$BASE_BRANCH"
if git -C "$REPO_DIR" show-ref --verify --quiet "$REMOTE_TASK"; then
  START_REF="$REMOTE_TASK"
fi

# Create isolated git worktree + branch pi/<task-id>
WT_DIR="$(bash "$WORKTREE_HELPER" create --github-repo "$REPO_KEY" "$REPO_DIR" "$TASK_ID" "$START_REF")"
if [[ "$START_REF" == "$REMOTE_TASK" ]]; then
  if [[ "$(git -C "$WT_DIR" symbolic-ref --quiet HEAD)" != "refs/heads/$BRANCH" ]]; then
    echo "[ERROR] Task worktree is not on $BRANCH: $WT_DIR" >&2
    exit 1
  fi
  if ! git -C "$WT_DIR" merge-base --is-ancestor "$REMOTE_TASK" HEAD; then
    if [[ -n "$(git -C "$WT_DIR" status --porcelain)" ]] ||
       ! git -C "$WT_DIR" merge --ff-only "$REMOTE_TASK"; then
      echo "[ERROR] Cannot fast-forward $BRANCH to origin; local task work was preserved." >&2
      exit 1
    fi
  fi
fi
echo "[DISPATCH] Worktree ready: $WT_DIR (branch: $BRANCH, base: $BASE_BRANCH)"

# Host Git operations are separate from the isolated Pi process.
echo "[DISPATCH] Running Pi ($MODEL)..."
PI_EXIT=0
(
  cd "$WT_DIR"
  unset GH_TOKEN PI_DISPATCH_GH_TOKEN GIT_ASKPASS
  printf '%s\n' "$PROMPT" | python3 "$LOCAL_RUNNER" "$PROFILE" --headless
) > "$LOG_FILE" 2>&1 || PI_EXIT=$?

scrub_secrets_in_file "$LOG_FILE"
echo "[DISPATCH] Pi finished with exit code $PI_EXIT."
# This repository's Actions logs, summaries and issues are public: never copy model output there.
echo "[DISPATCH] Full output stays on this machine: $(basename "$LOG_FILE")"

PR_URL=""
DIFF_STAT=""
COMMIT_MSG="pi(${TASK_ID}): automated task via Legion WSL2 Pi Swarm"

# Check for file changes in the isolated worktree
# Pi could write anywhere in it, so prove its Git metadata before any host git call.
CHANGES=""
if [[ "$PI_EXIT" == 0 ]] && ! python3 "$GIT_GUARD" "$WT_DIR"; then
  PI_EXIT=1
fi
if [[ "$PI_EXIT" == 0 ]]; then
  CHANGES="$(job_git status --porcelain)"
fi
if [[ "$PI_EXIT" != 0 ]]; then
  echo "[DISPATCH] Held or failed; preserving $WT_DIR and $LOG_FILE without committing or publishing."
elif [[ -n "$CHANGES" ]]; then
  echo "[DISPATCH] Changes detected in worktree; committing to branch $BRANCH..."
  job_git add -A
  job_git commit -m "$COMMIT_MSG"
  DIFF_STAT="$(job_git show --no-ext-diff --no-textconv --stat --oneline HEAD)"

  if [[ "$OPEN_DRAFT_PR" == "true" ]]; then
    echo "[DISPATCH] Pushing feature branch $BRANCH and opening Draft PR..."
    git -C "$WT_DIR" -c core.fsmonitor=false -c core.hooksPath=/dev/null push -u "https://github.com/${TARGET_REPO}.git" "$BRANCH"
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
    echo "- **Log (on the Legion only)**: \`$(basename "$LOG_FILE")\`"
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
    echo "Log (on the Legion only): \`$(basename "$LOG_FILE")\`"
  } > "$COMMENT_FILE"
  GH_TOKEN="${PI_DISPATCH_GH_TOKEN:-${GH_TOKEN:-}}" gh issue comment "$ISSUE_NUMBER" --repo "$DISPATCH_REPO" --body-file "$COMMENT_FILE" || true
fi

exit "$PI_EXIT"
