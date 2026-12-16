# Devin -> Legion WSL2 Pi Swarm Integration (GitHub Actions Self-Hosted Runner)

Devin (or any cloud AI with GitHub access) can dispatch tasks directly to Brian's Legion WSL2 Pi Swarm **with zero open inbound ports** via the self-hosted GitHub Actions runner (`legion-wsl`) attached to the private control-plane repository `sumoward/pi-legion-setup`.

---

## How Devin Triggers the Swarm

### Method A: Open or Label a GitHub Issue (`run-pi-swarm`)
Open an Issue on **`sumoward/pi-legion-setup`** and apply the **`run-pi-swarm`** label.

Optional metadata lines at the top of the issue body:
```markdown
repo: sumoward/pi-legion-setup
model: fallback/builder

Describe the task, acceptance criteria, and tests to run here.
```

- If `repo:` is omitted, it defaults to `sumoward/pi-legion-setup`.
- If `model:` is omitted, it defaults to `fallback/builder` (`moonshot/kimi-k3.1-pro` -> `ollama/qwen3.8:27b` -> `ollama/qwen3.5:9b`, 30-minute cooldown).
- For zero-cost local-only runs, set `model: ollama/qwen3.8:27b` or `model: ollama/qwen3.5:9b`.

### Method B: Trigger via `workflow_dispatch` (CLI or GitHub UI)
```bash
gh workflow run pi-swarm-dispatch.yml \
  --repo sumoward/pi-legion-setup \
  -f repo="sumoward/pi-legion-setup" \
  -f task_id="feat-example" \
  -f model="fallback/builder" \
  -f prompt="Summarize the repository scripts and check for any missing docs." \
  -f open_draft_pr=true
```

---

## What Happens Automatically on Brian's Legion

1. GitHub dispatches the job to the WSL2 systemd self-hosted runner (`[self-hosted, linux, legion-wsl]`) running as user `sumow`.
2. `~/pi-github-dispatch.sh` pulls `MOONSHOT_API_KEY` into memory from Windows User env (masked in logs, never written to disk in WSL), updates the target repo on fast WSL ext4 (`~/repos/<repo>`), and creates an isolated git worktree & branch `pi/<task-id>`.
3. Headless WSL Pi (`1.10.0`) runs the task with `damage-control.ts` active (blocks `rm -rf`, force-push, direct push to `main`, PR merges, package publishing, secret reads, and out-of-workspace writes).
4. If files changed, the runner commits to `pi/<task-id>`, pushes only that branch, opens a **Draft PR**, and posts the PR link, diff stat, and Pi summary back to the triggering Issue and Actions Job Summary.
5. **Human/Devin approval gate**: Draft PRs are never auto-merged.

---

## Managing the WSL2 Self-Hosted Runner

Inside WSL Ubuntu (`wsl -d Ubuntu`):
```bash
# Check runner systemd service status
sudo systemctl status actions.runner.sumoward-pi-legion-setup.legion-wsl.service

# View runner logs
journalctl -u actions.runner.sumoward-pi-legion-setup.legion-wsl.service -n 50 --no-pager

# Stop or disable runner anytime
sudo systemctl disable --now actions.runner.sumoward-pi-legion-setup.legion-wsl.service
```
