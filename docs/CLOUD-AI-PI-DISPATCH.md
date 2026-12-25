# Cloud AI -> Legion WSL2 Pi Swarm Integration (GitHub Actions Self-Hosted Runner)

Cloud AIs (or manual triggers from any browser/phone) can dispatch tasks to Brian's Legion WSL2 Pi Swarm **with zero open inbound ports** via the self-hosted GitHub Actions runner (`legion-wsl`) attached to the **public** repository `sumoward/pi-legion-setup`.

---

## 1. Public-Repo Security Hardening (Non-Negotiable)

Because `sumoward/pi-legion-setup` is **public** and runs jobs on a self-hosted laptop runner (`[self-hosted, linux, legion-wsl]`), `.github/workflows/pi-swarm-dispatch.yml` enforces strict authorization and injection defenses:

1. **Dual Owner Gate**: Jobs only run when **`github.actor == 'sumoward'`** **AND** either:
   - `github.event_name == 'workflow_dispatch'`, **OR**
   - `github.event_name == 'issues'`, `github.event.label.name == 'run-pi-swarm'`, **AND `github.event.issue.user.login == 'sumoward'`**.
   - Third-party issues can **never** execute on `legion-wsl`, even if accidentally labeled.
2. **Randomized `$GITHUB_OUTPUT` Delimiter**: Prompt payloads use a random delimiter and single-line outputs strip line breaks to keep prompt text separate from outputs such as `target_repo` and `local_profile`.
3. **Zero Token Leaks in Git Remotes or Logs**: `wsl/pi-github-dispatch.sh` uses a transient `chmod 700` `GIT_ASKPASS` script (removed on `EXIT`) instead of embedding `x-access-token:${GH_TOKEN}` in git URLs, and scrubs any accidental token occurrences from `~/pi-logs/gh-*.log`.
4. **Cross-Repo PAT Verification**: Default `${{ github.token }}` is scoped strictly to `sumoward/pi-legion-setup`. Targeting a different `owner/repo` with `open_draft_pr=true` requires configuring a repository secret `PI_GH_PAT`; otherwise the script fails fast with a clear error instead of a cryptic HTTP 403.

---

## 2. How to Trigger the Swarm

### Method A: Open & Label Your Own GitHub Issue (`run-pi-swarm`)
As `sumoward`, open an Issue on **`sumoward/pi-legion-setup`** and apply the **`run-pi-swarm`** label.

Optional metadata lines at the top of the issue body:
```markdown
repo: sumoward/pi-legion-setup
local_profile: basalt

Describe the task, acceptance criteria, and tests to run here.
```

- If `repo:` is omitted, it defaults to `sumoward/pi-legion-setup`.
- `local_profile:` takes `basalt` (default) or `ollama`. Neither profile falls back to another backend or a cloud provider.
- Issue runs use `issue-<number>` as the task ID and request a draft PR if files change.

### Method B: Trigger via `workflow_dispatch` (CLI or GitHub UI)
```bash
gh workflow run pi-swarm-dispatch.yml \
  --repo sumoward/pi-legion-setup \
  -f repo="sumoward/pi-legion-setup" \
  -f task_id="feat-example" \
  -f local_profile="basalt" \
  -f prompt="Summarize the repository scripts and verify no stale references remain." \
  -f open_draft_pr=false
```

The required input is `prompt`. If omitted, `repo` defaults to this repository,
`task_id` defaults to `dispatch-<run number>`, `local_profile` defaults to
`basalt`, and `open_draft_pr` defaults to `true`. The example opts out of
pushing a branch and opening a draft PR.

---

## 3. What Happens Automatically on Brian's Legion

1. GitHub dispatches the job to the WSL2 systemd self-hosted runner (`[self-hosted, linux, legion-wsl]`) running as user `sumow`.
2. The workflow runs the checked-out `wsl/pi-github-dispatch.sh`. It unsets Moonshot and Mistral credentials and checks that the requested local profile is ready before cloning or refreshing `~/code/<owner>/<repo>` and creating a worktree on branch `pi/<task-id>`.
3. The isolated local runner starts headless Pi on only the selected backend; it does not load user extensions such as `damage-control.ts` or `free-mode.ts`. For setup and readiness checks, see the [backend profile runbook](BACKEND-PROFILE-RUNBOOK.md).
4. On success with changes, the script commits to `pi/<task-id>`. Only when `open_draft_pr=true` does it push that branch and attempt to open a **draft PR**. It reports the result in the Actions job summary and comments on the triggering issue for issue runs.
5. **Human approval gate**: Draft PRs are never auto-merged.

---

## 4. Managing the WSL2 Self-Hosted Runner

Inside WSL Ubuntu (`wsl -d Ubuntu`):
```bash
# Check runner systemd service status
sudo systemctl status actions.runner.sumoward-pi-legion-setup.legion-wsl.service

# View runner logs
journalctl -u actions.runner.sumoward-pi-legion-setup.legion-wsl.service -n 50 --no-pager

# Stop or disable runner anytime
sudo systemctl disable --now actions.runner.sumoward-pi-legion-setup.legion-wsl.service
```
