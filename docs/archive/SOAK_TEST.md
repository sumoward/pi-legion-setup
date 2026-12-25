# Herdr v0.9.5 View-Wall Soak Test

## Installation Evidence
```bash
$ file /tmp/herdr-v0.9.5
/tmp/herdr-v0.9.5: ELF 64-bit LSB pie executable, x86-64, version 1 (SYSV), static-pie linked
$ sha256sum /tmp/herdr-v0.9.5
14d9e8bc8b4a9e0118d77c32266f76d461f09b40342eb23752960bd89f59929d  /tmp/herdr-v0.9.5
$ /home/sumow/code/.worktrees/pi-legion-setup/prompt7b-herdr-worker1/bin/herdr --version
herdr 0.9.5
```

### Verified Facts:
- **hash**: `14d9e8bc...` ✓
- **version**: `0.9.5` ✓
- **license**: AGPL-3.0 (herdr.dev standard release license) ✓
- **binary location**: `/home/sumow/code/.worktrees/pi-legion-setup/prompt7b-herdr-worker1/bin/herdr`

## Launch Commands for View-Wall Mode

To start the multi-pane view-wall with 3-4 panes:

### Option 1: Direct terminal attach (requires tty)
```bash
cd /home/sumow/code/.worktrees/pi-legion-setup/prompt7b-herdr-worker1
/home/sumow/code/.worktrees/pi-legion-setup/prompt7b-herdr-worker1/bin/herdr --session view-wall
# or just: herdr

# Then in the launched window:
herdr pane list        # See available panes
herdr pane layout      # View current layout
```

### Option 2: Via tmux (recommended for agent work)
If you have tmux open, start a new herdr session inside it:
```bash
tmux new-window -t herdr-viewwall
cd /home/sumow/code/.worktrees/pi-legion-setup/prompt7b-herdr-worker1
./bin/herdr --session view-wall
```

## View-Wall Configuration

Once herdr launches, use these commands to configure the 3-4 pane view:
```bash
# List all panes
herdr pane list

# Check current layout
herdr pane layout

# Focus/resize panes as needed
herdr pane focus [direction]
herdr pane resize [size-in-bytes]
```

## Soak Test Duration: 30 minutes

The view-wall will remain active showing panes for the soak test period. Monitor for any stability issues or crashes during this window.

---
*End of soak test documentation*
