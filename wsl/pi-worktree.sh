#!/usr/bin/env bash
# pi-worktree.sh — Safe git worktree & checkpoint manager for Pi Legion swarm (WSL2 ext4 ~/code)
# One real branch + one real git worktree per worker/task. Never deletes repos or forces branch deletion.

set -euo pipefail

CODE_BASE="${PI_CODE_DIR:-$HOME/code}"
WT_BASE="${PI_WT_BASE:-$CODE_BASE/.worktrees}"

usage() {
  cat <<'EOF'
Usage:
  pi-worktree.sh create [--fresh] <repo-path> <task-id> [base-branch]
  pi-worktree.sh checkpoint <repo-path> <task-id>
  pi-worktree.sh list <repo-path>
  pi-worktree.sh remove <repo-path> <task-id>

Notes:
  - Repos MUST live on WSL ext4 (e.g. ~/code/...), not /mnt/c (slow NTFS bridge).
  - Branches are created as pi/<task-id> and are NEVER force-deleted by this script.
  - Pass --fresh to reset an existing clean, fully-merged task worktree/branch to base-branch.
EOF
}

# Unified 40-char ID sanitizer (preserves -worker1 / -worker2 suffixes without collision)
sanitize_id() {
  local raw="$1"
  local cleaned
  cleaned="$(printf '%s' "$raw" | tr '[:upper:]' '[:lower:]' | sed -E 's/[^a-z0-9._-]+/-/g; s/^-+//; s/-+$//')"
  if [[ "$cleaned" =~ ^(.+)-(worker[123])$ ]]; then
    local base="${BASH_REMATCH[1]}"
    local suffix="${BASH_REMATCH[2]}"
    base="$(printf '%s' "$base" | cut -c1-31 | sed -E 's/-+$//')"
    printf '%s-%s\n' "${base:-task}" "$suffix"
  else
    printf '%s' "$cleaned" | cut -c1-40 | sed -E 's/-+$//'
  fi
}

check_ext4() {
  local p="$1"
  if [[ "$p" == /mnt/[a-zA-Z]/* ]]; then
    echo "[ERROR] Refusing /mnt/c path ($p). Clone repo into ~/code/ (WSL ext4) for speed and file-locking safety." >&2
    exit 1
  fi
}

is_worktree_dirty() {
  local dir="$1"
  local dirty
  dirty="$(git -C "$dir" status --porcelain 2>/dev/null | grep -Ev '^\?\? (__pycache__/|\.pytest_cache/|\.swarm/|.*\.pyc$)' || true)"
  [[ -n "$dirty" ]]
}

cmd="${1:-}"
case "$cmd" in
  create)
    shift
    fresh=0
    positional=()
    while [[ $# -gt 0 ]]; do
      case "$1" in
        --fresh)
          fresh=1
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
    base_branch="${positional[2]:-}"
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
    if [[ -z "$task_id" ]]; then
      echo "[ERROR] Invalid task ID: '$raw_id'" >&2
      exit 1
    fi
    repo_name="$(basename "$repo")"
    wt_dir="$WT_BASE/$repo_name/$task_id"
    branch="pi/$task_id"

    mkdir -p "$WT_BASE/$repo_name"

    if [[ -z "$base_branch" ]]; then
      base_branch="$(git -C "$repo" symbolic-ref --short HEAD 2>/dev/null || echo main)"
    fi

    if [[ -d "$wt_dir" && -f "$wt_dir/.git" ]]; then
      if [[ "$fresh" -eq 1 ]]; then
        if is_worktree_dirty "$wt_dir"; then
          echo "[ERROR] Refusing --fresh on dirty worktree $wt_dir (uncommitted changes would be lost)." >&2
          exit 2
        fi
        unmerged="$(git -C "$wt_dir" rev-list --count "${base_branch}..HEAD" 2>/dev/null || echo 0)"
        if [[ "$unmerged" -gt 0 ]]; then
          echo "[ERROR] Refusing --fresh on $wt_dir: branch '$branch' has $unmerged unmerged commit(s) ahead of '$base_branch'." >&2
          exit 2
        fi
        git -C "$wt_dir" checkout -B "$branch" "$base_branch" >/dev/null 2>&1
      else
        behind="$(git -C "$wt_dir" rev-list --count "HEAD..${base_branch}" 2>/dev/null || echo 0)"
        if [[ "$behind" -gt 0 ]]; then
          echo "[WARN] Reusing existing worktree $wt_dir (branch '$branch' is $behind commit(s) behind '$base_branch'; pass --fresh to reset if clean)." >&2
        fi
      fi
      echo "$wt_dir"
      exit 0
    fi

    if git -C "$repo" show-ref --verify --quiet "refs/heads/$branch"; then
      unmerged="$(git -C "$repo" rev-list --count "${base_branch}..refs/heads/${branch}" 2>/dev/null || echo 0)"
      behind="$(git -C "$repo" rev-list --count "refs/heads/${branch}..${base_branch}" 2>/dev/null || echo 0)"
      if [[ "$fresh" -eq 1 ]]; then
        if [[ "$unmerged" -gt 0 ]]; then
          echo "[ERROR] Refusing --fresh: existing branch '$branch' has $unmerged unmerged commit(s) ahead of '$base_branch'." >&2
          exit 2
        fi
        git -C "$repo" worktree add -B "$branch" "$wt_dir" "$base_branch" >/dev/null
      else
        if [[ "$behind" -gt 0 ]]; then
          echo "[WARN] Reusing existing branch '$branch' ($behind commit(s) behind '$base_branch', $unmerged unmerged ahead; pass --fresh to reset if merged)." >&2
        fi
        git -C "$repo" worktree add "$wt_dir" "$branch" >/dev/null
      fi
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
    if is_worktree_dirty "$wt_dir"; then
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
