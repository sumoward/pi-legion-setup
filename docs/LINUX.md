# Native Linux Setup

I run the same swarm natively on Linux — no Windows or WSL needed. The
orchestrator (`pi-swarm.sh`) is plain bash + tmux, and Ollama runs locally.

## One command

```bash
git clone https://github.com/sumoward/pi-legion-setup.git
cd pi-legion-setup
./linux/setup.sh --check   # report only, changes nothing
./linux/setup.sh           # install deps (apt/dnf/pacman), Pi, swarm scripts, Ollama
~/pi-swarm.sh start
```

Options: `--yes` (no prompt), `--skip-ollama` (use a remote/cloud model only),
`PI_VERSION=x.y.z ./linux/setup.sh` to pin a different Pi version.

## What it does

1. Checks for `git`, `tmux`, `curl`, `node`, `npm`; installs missing ones via
   apt, dnf or pacman (asks first unless `--yes`).
2. Installs Pi (`@earendil-works/pi-coding-agent`) into `~/.npm-global`, so no
   sudo is needed for npm.
3. Copies `pi-swarm.sh` and `pi-worktree.sh` to `~/`, and the model/fallback
   config to `~/.pi/agent/`.
4. Installs Ollama via its official installer if nothing answers on
   `localhost:11434` (skip with `--skip-ollama`).

Then pull a local model, for example `ollama pull qwen3.5:9b`, set
`MOONSHOT_API_KEY` in your shell if you want the Kimi-first route, or use
`/free` inside Pi for local-only mode. Everything else — job-init, delegate,
job-done, approve-merge — works exactly as in the main README.
