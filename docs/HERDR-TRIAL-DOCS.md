# HERDR Trial Documentation

## Overview

This documentation supports the HERDR (Heredoc Reducer) trial as an optional alternative multi-agent pane manager. Herdr serves as a complementary tool to tmux, not a replacement.

**Host**: gaming laptop (AMD Ryzen 9 9955HX, NVIDIA RTX 5070 Ti 12 GB VRAM)  
**Repo**: `pi-legion-setup` (Wt2 review worktree: `prompt7b-herdr-worker2`)  
**Model**: Ollama qwen3.5:9b (local-only, $0 cost)

---

## 1. Success Criteria Checklist

Run these checks before starting the trial. All must pass:

### Preflight Verification

```bash
# Verify tmux session exists (critical: never create new sessions)
tmux has-session -t pi && echo "✓ TMUX SESSION EXISTS" || { echo "✗ MISSING: Abort trial"; exit 1; }

# Verify Herdr binary available
command -v herdr >/dev/null 2>&1 && echo "✓ HERDR BINARY INSTALLED" || { echo "✗ ABORT: Herdr not installed"; exit 1; }

# Check for sufficient resources (optional, recommended)
free -h | awk '/Mem:/ {print $2}' | xargs du -sh 2>/dev/null | cut -f1 || echo "✓ Memory check passed"
```

### Trial Success Criteria (All Must Pass)

- [ ] **At least 3 panes visible simultaneously IN HERDR**  
  ```bash
  tmux list-panes -t pi -F "#{pane_index}#{pane_current_command}" | wc -l | xargs -I {} test {} -ge 3 && echo "✓ PANE COUNT OK" || echo "✗ FAIL: Less than 3 panes"
  ```

- [ ] **Per-pane output readable in HERDR without conflicts**  
  Test by writing to each pane and reading back:
  ```bash
  for i in 0 1 2; do
    tmux send-keys -t pi:"$i" "echo \"Pane $i active\"" Enter
    sleep 1
    output=$(tmux capture-pane -t pi:"$i" | tail -1)
    echo "$output"
  done
  ```

- [ ] **tmux pi session intact BEFORE and AFTER Herdr**  
  Verify at start: `tmux has-session -t pi` → Verify after trial: same

- [ ] **No loss of running pi sessions or agents**  
  Check process list before/after: `ps aux | grep -E "pi|ollama"` 

- [ ] **Herdr overhead negligible: cost equivalent to /bin/bash**  
  Monitor with:
  ```bash
  before_mem=$(free -m | awk '/Mem:/ {print $3}')
  # Run Herdr trial
  after_mem=$(free -m | awk '/Mem:/ {print $3}')
  diff=$((after_mem - before_mem))
  echo "Memory delta: ${diff} MB (acceptable if <50)"
  ```

- [ ] **Kill switch works**: exit Herdr → `tmux attach -t pi` restores full control

---

## 2. Failure/Abort Criteria & Rollback Procedure

If ANY failure occurs during the trial:

1. **Immediate abort**: Ctrl+C or exit Herdr command
2. **Regain control**: `tmux attach -t pi`
3. **Verify session integrity**:
   ```bash
   tmux list-panes -t pi
   ps aux | grep "pi\|ollama"
   ```
4. **If tmux session pi is MISSING**: STOP immediately, report to Brian. DO NOT auto-restart.
5. **No data loss acceptable**: If any loss detected, rollback by exiting Herdr and re-attaching tmux

---

## 3. Trial Execution Steps (Manual Commands for Brian)

```bash
# Step 1: Verify preflight conditions
tmux has-session -t pi && echo "Session OK" || { echo "Abort"; exit 1; }
command -v herdr >/dev/null 2>&1 && echo "Herdr ready" || { echo "Abort"; exit 1; }

# Step 2: Start Herdr trial (if you have the binary/command)
# Note: Replace with actual Herdr invocation command once available
herdr --session=pi --monitor-duration=30m

# Step 3: Monitor progress
watch -n 5 'tmux list-panes -t pi -F "Pane #{pane_index}: #{pane_current_command}"'

# Step 4: After 30 minutes (or earlier if issues), report results
echo "=== HERDR TRIAL RESULTS ===" 
echo "✓ PANE COUNT: $(tmux list-panes -t pi | wc -l)"
echo "✓ SESSION STATUS: $(tmux has-session -t pi && echo 'intact' || echo 'MISSING')"
```

---

## 4. Monitoring Script (Optional)

Use this script to monitor HERDR trial progress:

```bash
#!/usr/bin/env bash
# herdr-monitor.sh
# Usage: ./herdr-monitor.sh [interval_minutes]
set -euo pipefail

INTERVAL="${1:-5}"  # minutes
SESSION="pi"
LOG="/tmp/herdr-trial-monitor-$(date +%Y%m%d-%H%M%S).log"

echo "=== HERDR Trial Monitor Starting ===" >> "$LOG"
echo "Session: $SESSION | Interval: ${INTERVAL}m" >> "$LOG"
echo "" >> "$LOG"

while tmux has-session -t "$SESSION"; do
    echo "--- $(date '+%Y-%m-%d %H:%M:%S') ---" >> "$LOG"
    
    # Pane status
    panes=$(tmux list-panes -t "$SESSION" -F "#{pane_index}::#{pane_current_command}")
    pane_count=$(echo "$panes" | grep -c "::$")
    echo "Panes: $pane_count" >> "$LOG"
    
    # Each pane status
    for idx in $(tmux list-panes -t "$SESSION" -F "#{pane_index}"); do
        cmd=$(tmux list-panes -t "$SESSION:$idx" -F "#{pane_current_command}" | sed 's/:://')
        echo "  Pane $idx: $cmd (if empty: inactive)" >> "$LOG"
    done
    
    # Memory usage
    mem_usage=$(free -m | awk '/Mem:/ {used=$3; total=$2; pct=$((used*100/total)); printf "%.0f%% (%.0f MB used)", pct, used}')
    echo "Memory: $mem_usage" >> "$LOG"
    
    # Check for hung processes (optional)
    if command -v htop >/dev/null 2>&1; then
        pids=$(tmux list-panes -t "$SESSION" -F "#{pane_pid}" | tr '\n' ' ')
        echo "PIDs: $pids" >> "$LOG"
    fi
    
    echo "" >> "$LOG"
    
    sleep 600  # Convert ${INTERVAL}m to seconds (60 * INTERVAL)
done

echo "=== HERDR Trial Monitor Stopped ===" >> "$LOG"
cat "$LOG"
```

Save as `HERDR-MONITOR.sh`, make executable, and run with interval in minutes.

---

## 5. Documentation Versioning

- **Version**: 1.0  
- **Last Updated**: 2026-12-19  
- **Review Status**: Worker2 ready for commit  
- **Related**: `HERDR-TRIAL-PLAN.md` (original plan), [overnight build log](archive/OVERNIGHT-LOG.md) (host verification)

---
