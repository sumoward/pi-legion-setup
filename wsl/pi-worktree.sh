#!/usr/bin/env bash
# pi-worktree.sh — Safe git worktree & checkpoint manager for Pi Legion swarm (WSL2 ext4 ~/code)
# One real branch + one real git worktree per worker/task. Never deletes repos or forces branch deletion.

set -euo pipefail

CODE_BASE="${PI_CODE_DIR:-$HOME/code}"
WT_BASE="${PI_WT_BASE:-$CODE_BASE/.worktrees}"

usage() {
  cat <<'EOF'
Usage:
  pi-worktree.sh create <repo-path> <task-id> [base-branch]
  pi-worktree.sh checkpoint <repo-path> <task-id>
  pi-worktree.sh list <repo-path>
  pi-worktree.sh remove <repo-path> <task-id>

Notes:
  - Repos MUST live on WSL ext4 (e.g. ~/code/...), not /mnt/c (slow NTFS bridge).
  - Branches are created as pi/<task-id> and are NEVER force-deleted by this script.
EOF
}

sanitize_id() {
  echo "$1" | tr '[:upper:]' '[:lower:]' | sed -E 's/[^a-z0-9._-]+/-/g; s/^-+//; s/-+$//'
}

check_ext4() {
  local p="$1"
  if [[ "$p" == /mnt/[a-zA-Z]/* ]]; then
    echo "[ERROR] Refusing /mnt/c path ($p). Clone repo into ~/code/ (WSL ext4) for speed and file-locking safety." >&2
    exit 1
  fi
}

cmd="${1:-}"
case "$cmd" in
  create)
    repo="${2:-}"
    raw_id="${3:-}"
    base_branch="${4:-}"
    if [[ -z "$repo" || -z "$raw_id" ]]; then
      usage; exit 1
    fi
    repo="${repo/#\~/$HOME}"
    repo="$(realpath "$repo")"
    check_ext4 "$repo"
    if [[ ! -d "$repo/.git" && ! -f "$repo/.git" ]]; then
      echo "[ERROR] Not a git repository: $repo" >&2
      exit 1
    fi
    task_id="$(sanitize_id "$raw_id")"
    repo_name="$(basename "$repo")"
    wt_dir="$WT_BASE/$repo_name/$task_id"
    branch="pi/$task_id"

    mkdir -p "$WT_BASE/$repo_name"

    if [[ -d "$wt_dir" && -f "$wt_dir/.git" ]]; then
      echo "$wt_dir"
      exit 0
    fi

    if [[ -z "$base_branch" ]]; then
      base_branch="$(git -C "$repo" symbolic-ref --short HEAD 2>/dev/null || echo main)"
    fi

    if git -C "$repo" show-ref --verify --quiet "refs/heads/$branch"; then
      git -C "$repo" worktree add "$wt_dir" "$branch" >/dev/null
    else
      git -C "$repo" worktree add -b "$branch" "$wt_dir" "$base_branch" >/dev/null
    fi

    if [[ ! -f "$wt_dir/.git" ]]; then
      echo "[ERROR] Real git worktree verification failed at $wt_dir" >&2
      exit 1
    fi

    echo "$wt_dir"
    ;;

  checkpoint)
    repo="${2:-}"
    raw_id="${3:-}"
    if [[ -z "$repo" || -z "$raw_id" ]]; then usage; exit 1; fi
    repo="${repo/#\~/$HOME}"
    repo="$(realpath "$repo")"
    check_ext4 "$repo"
    task_id="$(sanitize_id "$raw_id")"
    tag="checkpoint/${task_id}-$(date +%Y%m%d-%H%M%S)"
    git -C "$repo" tag -a "$tag" -m "Pre-dispatch swarm checkpoint for ${task_id}"
    echo "$tag"
    ;;

  list)
    repo="${2:-}"
    if [[ -z "$repo" ]]; then usage; exit 1; fi
    repo="${repo/#\~/$HOME}"
    git -C "$repo" worktree list
    ;;

  remove)
    repo="${2:-}"
    raw_id="${3:-}"
    if [[ -z "$repo" || -z "$raw_id" ]]; then usage; exit 1; fi
    repo="${repo/#\~/$HOME}"
    repo="$(realpath "$repo")"
    task_id="$(sanitize_id "$raw_id")"
    repo_name="$(basename "$repo")"
    wt_dir="$WT_BASE/$repo_name/$task_id"

    if [[ ! -d "$wt_dir" ]]; then
      echo "[INFO] Worktree does not exist: $wt_dir"
      exit 0
    fi

    # Safety: refuse removal if there are uncommitted changes
    if [[ -n "$(git -C "$wt_dir" status --porcelain)" ]]; then
      echo "[ERROR] Worktree has uncommitted changes: $wt_dir" >&2
      echo "Commit, stash, or inspect before removing. Branch pi/$task_id was NOT touched." >&2
      exit 2
    fi

    git -C "$repo" worktree remove "$wt_dir"
    echo "[OK] Removed clean worktree $wt_dir (branch pi/$task_id preserved)."
    ;;

  *)
    usage
    exit 1
    ;;
esac
