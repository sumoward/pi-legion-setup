# Native Linux Setup

I run the same swarm natively on Linux — no Windows or WSL needed. The
stock Linux orchestrator (`pi-swarm.sh`) is plain bash + tmux with Ollama locally; Brian's Legion deployment uses Herdr by default (tmux fallback) and Basalt Qwen by default (Ollama rollback).

## One command

```bash
git clone https://github.com/sumoward/pi-legion-setup.git
cd pi-legion-setup
bash linux/setup.sh --check   # report only, changes nothing
bash linux/setup.sh           # install Pi and deploy swarm files; Ollama must be running
~/pi-swarm.sh start
```

Options: `--yes` (no prompt for OS packages), `--skip-ollama` (stage the
files without an Ollama health check; does not select cloud), or
`PI_VERSION=x.y.z bash linux/setup.sh` to use a different reviewed Pi release.

## What it does

1. Checks for `git`, `tmux`, `curl`, `node`, `npm`; installs missing ones via
   apt, dnf or pacman (asks first unless `--yes`). Provision a supported
   native Node release first; Pi 1.10.0 requires Node 22.19.0 or newer.
2. Installs Pi (`@earendil-works/pi-coding-agent`) into `~/.npm-global`, so no
   sudo is needed for npm.
3. Copies `pi-swarm.sh` and `pi-worktree.sh` to `~/`, and the model/fallback
   config and bundled safety extensions to `~/.pi/agent/`.
4. Never installs Ollama. Provision a reviewed release and model digest,
   and start it on `127.0.0.1:11434` before setup, or use `--skip-ollama` to
   defer that step.

The stock config expects `qwen3.5:9b` and `qwen3.8:27b` aliases; record and
verify their full digests before dispatch. For fail-closed local-only
inference, use the [Free Mode launch procedure](BACKEND-PROFILE-RUNBOOK.md#2-exercise-the-active-profile-in-wsl)
with the Ollama profile (Linux prerequisites apply). The tmux swarm and
native Pi are not implicitly isolated.
