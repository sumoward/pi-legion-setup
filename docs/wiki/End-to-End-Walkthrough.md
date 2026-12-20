# End-to-End Walkthrough ($0.00 Free Mode)

This walkthrough describes the tmux **Free Mode (`$0.00`)** job path on GitHub main. It uses the isolated WSL runner for a resident local profile. The newer routing and operator workflow are mock-tested only; this is not a record of a Legion run.

---

## Prerequisites

1. The approved Basalt profile is already running, or Ollama 9B is already resident for rollback. Follow the [backend runbook](https://github.com/sumoward/pi-legion-setup/blob/main/docs/BACKEND-PROFILE-RUNBOOK.md) to verify prerequisites and readiness; this walkthrough does not switch engines.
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

This defaults to Basalt. For an already-resident Ollama rollback profile, prefix the command with `PI_LOCAL_PROFILE=ollama` (PowerShell: `-LocalProfile ollama`). Unavailable profiles hold the launch.

The job initializer:
- Creates `~/code/wordcount-demo` as a git repo on branch `main` (if new).
- Creates pre-dispatch tag `checkpoint/wordcount-demo-<timestamp>`.
- Creates real git worktrees:
  - `worker1`: `~/code/.worktrees/wordcount-demo/wordcount-demo-worker1` (`pi/wordcount-demo-worker1`)
  - `worker2`: `~/code/.worktrees/wordcount-demo/wordcount-demo-worker2` (`pi/wordcount-demo-worker2`)
- Writes `~/code/.swarm/wordcount-demo.json` (v2) + `~/code/.swarm/ACTIVE`.
- Respawns the wall panes in place without killing tmux. Local agent panes use the isolated runner at zero budget, with lead limited to planning and review.

---

## Step 2: Plan and Delegate From the Host

### Ask Lead for a Plan
```bash
~/pi-swarm.sh send lead "Propose assignments for worker1, worker2 and shell. Do not control other panes."
```
Read the lead's plan and send the assignments as the operator. Alternatively, the Monitor can fan out explicit role clauses.

### Send the Assignments
```bash
~/pi-swarm.sh delegate worker1 "Build wordcount.py and test_wordcount.py in /workspace, run python3 -m unittest -v, and report changes and test results." wordcount-demo

~/pi-swarm.sh delegate worker2 "Review worker1's implementation after the operator commits it, write README.md usage examples in /workspace, and report your findings." wordcount-demo
```

---

## Step 3: Monitor Live Progress

Watch the 4-pane wall directly (`~/pi-swarm.sh attach`) or peek without attaching:

```bash
~/pi-swarm.sh peek worker1 40
~/pi-swarm.sh peek worker2 40
~/pi-swarm.sh state wordcount-demo
```

Once the builder reports back, inspect and commit its changes from the host worktree. Run the test suite in `shell` and inspect and commit any reviewer changes from the host as well:

```bash
~/pi-swarm.sh delegate shell "python3 -m unittest discover -v" wordcount-demo
~/pi-swarm.sh peek shell 30
```

---

## Step 4: Mark Task Done (`job-done`)

The lead recommends what to merge from the receipts; the operator runs `job-done` (records worker commits; **never merges**):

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
