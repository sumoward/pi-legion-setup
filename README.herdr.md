# Herdr v0.9.5 Installation

The checked-in swarm and installer use tmux and do not install Herdr.
To use the optional Herdr launcher, place a verified executable at
`bin/herdr` before launching. The [trial report](docs/README.herdr.md)
records the 2026-12-19 installation in a dedicated worktree, not in every
checkout. The [deployment record](docs/BASALT-DEFAULT-2026-12-20.md) reports
that the Legion later adopted Herdr with tmux retained for rollback.
Current Legion state is unverified.

## Trial Files

| File | Path |
|------|------|
| herdr binary | `bin/herdr` |
| Launcher script | `bin/herdr-launch.sh` |
| Documentation | [Archived soak test](docs/archive/SOAK_TEST.md) |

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

Use an interactive terminal for the view wall. The December trial completed
its soak test; see the [archived results](docs/archive/SOAK_TEST.md).

---
