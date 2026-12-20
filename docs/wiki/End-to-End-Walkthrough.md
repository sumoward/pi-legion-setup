# End-to-End Walkthrough ($0.00 Free Mode)

This walkthrough runs a Swarm Task on the stock Ollama/tmux path using the local **Free Mode (`$0.00`)** route. That route is not network isolation; for fail-closed WSL inference use the launcher in [[Model Routing & Free Mode|Model-Routing-and-Free-Mode]]. For the Legion's Basalt/Herdr deployment, see [[Legion Runbooks & Verification|Legion-Runbooks-and-Verification]].

---

## Prerequisites

1. Windows Ollama is running on `http://localhost:11434` with `qwen3.5:9b` pulled.
2. Steps `03` and `04` have been run (`.\scripts\04-tmux-launcher.ps1`).
3. Verify readiness from PowerShell or WSL:
   ```powershell
   .\scripts\swarm.ps1 status
   ```

---

## Step 1: Initialize the Swarm Task (`job-init`)

In WSL2 Ubuntu (or via `.\scripts\swarm.ps1 job-init` from PowerShell):

```bash
~/pi-swarm.sh job-init ~/code/wordcount-demo wordcount-demo free 0 "Build a Python stdlib word counter CLI with unittest and README"
```

What happens atomically (without killing `tmux`):
- Creates `~/code/wordcount-demo` as a git repo on branch `main` (if new).
- Creates pre-dispatch tag `checkpoint/wordcount-demo-<timestamp>`.
- Creates real git worktrees:
  - `worker1`: `~/code/.worktrees/wordcount-demo/wordcount-demo-worker1` (`pi/wordcount-demo-worker1`)
  - `worker2`: `~/code/.worktrees/wordcount-demo/wordcount-demo-worker2` (`pi/wordcount-demo-worker2`)
- Writes `~/code/.swarm/wordcount-demo.json` (v2) + `~/code/.swarm/ACTIVE`.
- Respawns the 4 wall panes in-place at `0%` context with `PI_FREE_MODE=1`, `PI_BUDGET_CAP_USD=0`, and `lead` locked to `--exclude-tools write,edit` + `PI_LEAD_STRICT=1`.

---

## Step 2: Kick Off Parallel Work (Option A: Lead Delegates, or Option B: Direct Fan-Out)

### Option A — Kick Off Lead (Lead Must Delegate)
```bash
~/pi-swarm.sh send lead "Read ~/code/.swarm/prompt-wordcount-demo-lead.txt. Split the word counter CLI task and delegate code+tests to worker1, diff review+README to worker2, and unittest verification to shell."
```
Because `lead` has `write` and `edit` disabled by Pi's `--exclude-tools` flag and file-writing bash commands blocked by `damage-control.ts`, `lead` delegates cleanly via `~/pi-swarm.sh delegate`.

### Option B — Direct Fan-Out (or via Pi Swarm Voice UI)
```bash
~/pi-swarm.sh delegate worker1 "Build wordcount.py (Python stdlib CLI counting lines/words/chars) and test_wordcount.py in your worktree, run python3 -m unittest -v, and commit to pi/wordcount-demo-worker1." wordcount-demo

~/pi-swarm.sh delegate worker2 "Review worker1's implementation and write concise README.md usage examples in your worktree (keep files disjoint from worker1), then commit to pi/wordcount-demo-worker2." wordcount-demo
```

---

## Step 3: Monitor Live Progress

Watch the 4-pane wall directly (`~/pi-swarm.sh attach`) or peek without attaching:

```bash
~/pi-swarm.sh peek worker1 40
~/pi-swarm.sh peek worker2 40
~/pi-swarm.sh state wordcount-demo
```

Once `worker1` commits, run the test suite in `shell`:

```bash
~/pi-swarm.sh delegate shell "python3 -m unittest discover -v" wordcount-demo
~/pi-swarm.sh peek shell 30
```

---

## Step 4: Mark Task Done (`job-done`)

Either `lead` or the operator runs `job-done` (records worker commits; **never merges**):

```bash
~/pi-swarm.sh job-done wordcount-demo "worker1 built wordcount.py + passing unittest; worker2 added README examples. Cost: $0.00."
```

Inspect `~/code/.swarm/wordcount-demo.json`: `"status": "done"`, `"cost": 0`, `"merge_approved": false`.

---

## Step 5: Human-Only Merge Gate (`approve-merge`)

From your own human terminal (never from inside a Pi pane — `approve-merge` hard-refuses if `PI_ROLE` is set):

```bash
~/pi-swarm.sh approve-merge wordcount-demo --cleanup
```

Or from Windows PowerShell:

```powershell
.\scripts\swarm.ps1 approve-merge -TaskId wordcount-demo -Cleanup
```

`approve-merge` prints the commits and `git diff --stat` for both worker branches, asks `Approve --no-ff merge of [pi/wordcount-demo-worker1 pi/wordcount-demo-worker2] into main? [y/N]:` directly on `/dev/tty`, merges cleanly on `y`, updates `.swarm/wordcount-demo.json` to `"merge_approved": true` / `"status": "merged"`, and removes the clean worktrees while preserving branches and the pre-dispatch checkpoint tag.
