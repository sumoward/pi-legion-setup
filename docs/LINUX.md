# Native Linux Setup

I run the same swarm natively on Linux — no Windows or WSL needed. The
stock Linux orchestrator (`pi-swarm.sh`) uses Bash and tmux and defaults to
Basalt. This quickstart selects Ollama explicitly. For Basalt, provision it
separately and see the [backend profile runbook](BACKEND-PROFILE-RUNBOOK.md).

## Quickstart

Install Bash and Python 3 before setup. Provision Ollama as described below
and start it before running the readiness check.

```bash
git clone https://github.com/sumoward/pi-legion-setup.git
cd pi-legion-setup
bash linux/setup.sh --check   # report only, changes nothing
bash linux/setup.sh           # install Pi and deploy swarm files; Ollama must be running
PI_LOCAL_PROFILE=ollama ~/pi-swarm.sh start
```

Options: `--yes` (no prompt for OS packages), `--skip-ollama` (stage the
files without an Ollama health check; does not select a different backend), or
`PI_VERSION=x.y.z bash linux/setup.sh` to use a different reviewed Pi release.

## What it does

1. Requires `python3` for the pre-setup backup. Checks for `git`, `tmux`,
   `curl`, `node`, `npm`, Bubblewrap (`bwrap`), `socat`, and `jq`; installs
   missing packages via apt, dnf, or pacman (asks first unless `--yes`).
   Provision a supported native Node release first; Pi 1.10.0 requires
   Node 22.19.0 or newer.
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
with the Ollama profile (Linux prerequisites apply). The local-profile Pi
panes use the isolated runner; the raw shell pane and a direct `pi` launch
do not.
