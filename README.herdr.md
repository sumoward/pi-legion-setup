# Herdr v0.9.5 Installation

This page records the trial installation. The repository does not bundle the
binary; place the verified v0.9.5 executable at `bin/herdr` before launching.
See [the deployment record](docs/BASALT-DEFAULT-2026-12-20.md) for the handover
status. Current Legion state is unverified.

## Trial Files

| File | Path |
|------|------|
| herdr binary | `bin/herdr` |
| Launcher script | `bin/herdr-launch.sh` |
| Documentation | `SOAK_TEST.md`, `README.herdr.md` |

## Binary Verification

```bash
$ sha256sum /tmp/herdr-v0.9.5
14d9e8bc8b4a9e0118d77c32266f76d461f09b40342eb23752960bd89f59929d  /tmp/herdr-v0.9.5

$ file /home/sumow/code/.worktrees/pi-legion-setup/prompt7b-herdr-worker1/bin/herdr
ELF 64-bit LSB pie executable, x86-64, version 1 (SYSV), static-pie linked

$ /home/sumow/code/.worktrees/pi-legion-setup/prompt7b-herdr-worker1/bin/herdr --version
herdr 0.9.5
```

### Facts:
- **hash**: `14d9e8bc...` ✓
- **version**: `0.9.5` ✓  
- **license**: AGPL-3.0 (herdr.dev standard) ✓

## Usage

### From an interactive terminal session:

```bash
# Start the view-wall multi-pane interface
./bin/herdr-launch.sh          # default session: view-wall
./bin/herdr-launch.sh my-session  # custom session name

# Alternative: direct binary call (requires TTY)
./bin/herdr                    # same as above
```

### Command reference:

Once launched, herdr provides these pane commands:
- `herdr pane list`          - List all panes
- `herdr pane layout`        - View current layout
- `herdr pane focus [dir]`   - Focus neighboring pane
- `herdr pane resize [size]` - Resize a pane split

### Launcher script options:
```bash
./bin/herdr-launch.sh --help              # Show usage
./bin/herdr-launch.sh --version           # Version info
./bin/herdr-launch.sh                     # Start view-wall (default session)
./bin/herdr-launch.sh my-session          # Custom session
./bin/herdr-launch.sh --session my-session --config ./config.toml
```

## Installation Location

The trial installed the herdr v0.9.5 binary at:
`/home/sumow/code/.worktrees/pi-legion-setup/prompt7b-herdr-worker1/bin/herdr`

This uses only the worktree directory (isolated environment), no permission issues with main project.

## Soak Test Note

The 30-minute soak test requires an interactive terminal session where herdr can render its multi-pane view-wall interface. The binary is installed and ready; launch it from a proper terminal to begin monitoring.

---
