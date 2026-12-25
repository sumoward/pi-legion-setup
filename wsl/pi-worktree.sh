#!/usr/bin/env bash
# pi-worktree.sh — Safe git worktree & checkpoint manager for Pi Legion swarm (WSL2 ext4 ~/code)
# One real branch + one real git worktree per worker/task. Never deletes repos or forces branch deletion.

set -euo pipefail

CODE_BASE="${PI_CODE_DIR:-$HOME/code}"
WT_BASE="${PI_WT_BASE:-$CODE_BASE/.worktrees}"

usage() {
  cat <<'EOF'
Usage:
  pi-worktree.sh create [--fresh] [--github-repo owner/repo] <repo-path> <task-id> [base-branch]
  pi-worktree.sh checkpoint <repo-path> <task-id>
  pi-worktree.sh list <repo-path>
  pi-worktree.sh remove [--github-repo owner/repo] <repo-path> <task-id>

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

worktree_dir() {
  local repo="$1" task_id="$2" github_repo="${3,,}"
  if ! git check-ref-format "refs/heads/pi/$task_id"; then
    echo "[ERROR] Invalid task ID: '$task_id'" >&2
    return 1
  fi
  if [[ -n "$github_repo" ]]; then
    if [[ ! "$github_repo" =~ ^[a-z0-9._-]+/[a-z0-9._-]+$ || "/$github_repo/" == */./* || "/$github_repo/" == */../* ]]; then
      echo "[ERROR] Invalid GitHub repository: expected owner/repo." >&2
      return 1
    fi
    printf '%s/.github/%s/%s\n' "$WT_BASE" "$github_repo" "$task_id"
  else
    printf '%s/%s/%s\n' "$WT_BASE" "$(basename "$repo")" "$task_id"
  fi
}

verify_worktree() {
  local repo_git wt_git
  if [[ -f "$2/.git" ]] &&
     repo_git="$(git -C "$1" rev-parse --path-format=absolute --git-common-dir)" &&
     wt_git="$(git -C "$2" rev-parse --path-format=absolute --git-common-dir)" &&
     [[ "$repo_git" == "$wt_git" ]]; then
    return 0
  fi
  echo "[ERROR] Worktree does not belong to $1: $2" >&2
  return 1
}

cmd="${1:-}"
case "$cmd" in
  create)
    shift
    fresh=0
    github_repo=""
    positional=()
    while [[ $# -gt 0 ]]; do
      case "$1" in
        --fresh)
          fresh=1
          shift
          ;;
        --github-repo)
          if [[ -z "${2:-}" ]]; then usage; exit 1; fi
          github_repo="$2"
          shift 2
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
    wt_dir="$(worktree_dir "$repo" "$task_id" "$github_repo")"
    branch="pi/$task_id"

    mkdir -p "$(dirname "$wt_dir")"

    if [[ -z "$base_branch" ]]; then
      base_branch="$(git -C "$repo" symbolic-ref --short HEAD 2>/dev/null || echo main)"
    fi

    if [[ -e "$wt_dir" || -L "$wt_dir" ]]; then
      verify_worktree "$repo" "$wt_dir"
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

    verify_worktree "$repo" "$wt_dir"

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
    shift
    github_repo=""
    if [[ "${1:-}" == --github-repo ]]; then
      if [[ -z "${2:-}" ]]; then usage; exit 1; fi
      github_repo="$2"
      shift 2
    fi
    repo="${1:-}"
    raw_id="${2:-}"
    if [[ -z "$repo" || -z "$raw_id" ]]; then usage; exit 1; fi
    repo="${repo/#\~/$HOME}"
    repo="$(realpath "$repo")"
    task_id="$(sanitize_id "$raw_id")"
    wt_dir="$(worktree_dir "$repo" "$task_id" "$github_repo")"

    if [[ ! -e "$wt_dir" && ! -L "$wt_dir" ]]; then
      echo "[INFO] Worktree does not exist: $wt_dir"
      exit 0
    fi
    verify_worktree "$repo" "$wt_dir"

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
