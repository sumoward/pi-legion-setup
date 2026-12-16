# Devin & Cloud AI -> Legion WSL2 Pi Swarm Integration (GitHub Actions Self-Hosted Runner)

Cloud AIs (or manual triggers from any browser/phone) can dispatch tasks to Brian's Legion WSL2 Pi Swarm **with zero open inbound ports** via the self-hosted GitHub Actions runner (`legion-wsl`) attached to the **public** repository `sumoward/pi-legion-setup`.

---

## 1. Public-Repo Security Hardening (Non-Negotiable)

Because `sumoward/pi-legion-setup` is **public** and runs jobs on a self-hosted laptop runner (`[self-hosted, linux, legion-wsl]`), `.github/workflows/pi-swarm-dispatch.yml` enforces strict authorization and injection defenses:

1. **Dual Owner Gate**: Jobs only run when **`github.actor == 'sumoward'`** **AND** either:
   - `github.event_name == 'workflow_dispatch'`, **OR**
   - `github.event_name == 'issues'`, `github.event.label.name == 'run-pi-swarm'`, **AND `github.event.issue.user.login == 'sumoward'`**.
   - Third-party issues can **never** execute on `legion-wsl`, even if accidentally labeled.
2. **Cryptographic `$GITHUB_OUTPUT` Delimiter**: Prompt payloads use a randomized `EOF_$(openssl rand -hex 16)` delimiter and single-line outputs strip CR/LF so untrusted text cannot overwrite `target_repo` or `model`.
3. **Zero Token Leaks in Git Remotes or Logs**: `wsl/pi-github-dispatch.sh` uses a transient `chmod 700` `GIT_ASKPASS` script (removed on `EXIT`) instead of embedding `x-access-token:${GH_TOKEN}` in git URLs, and scrubs any accidental token occurrences from `~/pi-logs/gh-*.log`.
4. **Cross-Repo PAT Verification**: Default `${{ github.token }}` is scoped strictly to `sumoward/pi-legion-setup`. Targeting a different `owner/repo` with `open_draft_pr=true` requires configuring a repository secret `PI_GH_PAT`; otherwise the script fails fast with a clear error instead of a cryptic HTTP 403.

---

## 2. How to Trigger the Swarm

### Method A: Open & Label Your Own GitHub Issue (`run-pi-swarm`)
As `sumoward`, open an Issue on **`sumoward/pi-legion-setup`** and apply the **`run-pi-swarm`** label.

Optional metadata lines at the top of the issue body:
```markdown
repo: sumoward/pi-legion-setup
model: fallback/free

Describe the task, acceptance criteria, and tests to run here.
```

- If `repo:` is omitted, it defaults to `sumoward/pi-legion-setup`.
- If `model:` is omitted, it defaults to `fallback/builder` (`moonshot/kimi-k3.1-pro` -> `ollama/qwen3.8:27b` -> `ollama/qwen3.5:9b`, 30m cooldown).
- For guaranteed `$0.00` local-only runs, set `model: fallback/free` (automatically sets `PI_FREE_MODE=1` and `PI_BUDGET_CAP_USD=0`), `ollama/qwen3.8:27b`, or `ollama/qwen3.5:9b`.

### Method B: Trigger via `workflow_dispatch` (CLI or GitHub UI)
```bash
gh workflow run pi-swarm-dispatch.yml \
  --repo sumoward/pi-legion-setup \
  -f repo="sumoward/pi-legion-setup" \
  -f task_id="feat-example" \
  -f model="fallback/free" \
  -f prompt="Summarize the repository scripts and verify no stale references remain." \
  -f open_draft_pr=true
```

Available `model` dropdown choices: `fallback/builder`, `fallback/free`, `ollama/qwen3.8:27b`, `ollama/qwen3.5:9b`, `moonshot/kimi-k3.1-pro`.

---

## 3. What Happens Automatically on Brian's Legion

1. GitHub dispatches the job to the WSL2 systemd self-hosted runner (`[self-hosted, linux, legion-wsl]`) running as user `sumow`.
2. `~/pi-github-dispatch.sh` discovers an active `/run/WSL/*_interop` socket if `WSL_INTEROP` is unset, pulls `MOONSHOT_API_KEY` into memory (unless `PI_FREE_MODE=1` or Ollama-only, masked with `::add-mask::`, never stored on disk), clones/refreshes the target repo on fast WSL ext4 (`~/code/<repo>`, with fallback for existing `~/repos/<repo>`), and creates an isolated git worktree & branch `pi/<task-id>`.
3. Headless WSL Pi (`1.10.0`) runs the task with `damage-control.ts` and `free-mode.ts` active.
4. If files changed, the runner commits to `pi/<task-id>`, pushes only that feature branch via transient `GIT_ASKPASS`, opens a **Draft PR**, and posts the PR link, diff stat, and scrubbed Pi summary to the triggering Issue and Actions Job Summary.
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
