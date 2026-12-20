# HERDR Notification Templates

## Overview

Templates for monitoring and reporting HERDR trial progress. These are used when monitoring `herdr-v0.9.5` installation/trial from cross-pane or automated monitors.

---

## 1. Preflight Verification Template

Use before starting the Herdr trial:

```text
================================================================================
HERDR TRIAL PREFLIGHT CHECKLIST
Session: <SESSION_NAME> (default: pi)
Date: <DATE_TIMESTAMP>
Host: <HOSTNAME>
================================================================================

✓ [ ] TMUX SESSION EXISTS
  Command: tmux has-session -t <SESSION_NAME>
  Expected: ✓ Session 'pi' is attached or detached

✓ [ ] HERDR BINARY INSTALLED  
  Command: command -v herdr && echo "Herdr: $PATH"
  Expected: /usr/local/bin/herdr (or equivalent)

✓ [ ] SUFFICIENT MEMORY
  Command: free -h | grep Mem
  Expected: >2GB available for trial

✓ [ ] NO PENDING UPGRADES/UPDATES
  Verify apt/dnf/yum are up to date before trial

✓ [ ] BACKUP PLAN READY
  Rollback command documented: tmux attach -t <SESSION_NAME>

================================================================================
RESULT: READY TO START TRIAL | NOT READY TO START TRIAL
================================================================================
```

---

## 2. During-Trial Progress Template (30-Minute Time Box)

Use every 5-10 minutes during the trial:

```text
================================================================================
HERDR TRIAL PROGRESS UPDATE
Session: <SESSION_NAME>
Time in Trial: <MM:SS format, e.g., "07:23"> / 30m time box
Timestamp: <DATE_TIME_ISO8601>
================================================================================

📊 PANEL STATUS:
   Total panes visible: <COUNT>
   Pane 0: <command or output preview>
   Pane 1: <command or output preview>  
   Pane 2: <command or output preview>
   ...

📈 RESOURCE USAGE:
   Memory: <USED>/TOTAL (e.g., 4.2/16 GB)
   CPU: <USAGE>%
   
🔄 LATEST ACTIVITY (last 30s):
   - <recent pane output or process change>
   - <or "No new activity">

✅ SUCCESS INDICATORS:
   [ ] All panes showing distinct content
   [ ] No overlapping/redirection issues
   [ ] Memory stable (no rapid growth)
   [ ] Processes responsive

⚠️  WARNING SIGNALS:
   [ ] Any pane output red/overlapping? → STOP IMMEDIATELY
   [ ] Memory >80% usage for >2min? → MONITOR CLOSELY
   [ ] Process hangs/unresponsive? → ROLLBACK PLAN READY

================================================================================
STATUS: CONTINUE TRIAL | PAUSE TRIAL | ABORT TRIAL (ROLLBACK)
================================================================================
```

---

## 3. Post-Trial Summary Template

Use at end of trial (30 minutes or early abort):

```text
================================================================================
HERDR TRIAL SUMMARY REPORT
Session: <SESSION_NAME>
Trial Duration: <ACTUAL_DURATION> minutes
Started: <START_TIME_ISO8601> | Ended: <END_TIME_ISO8601>
================================================================================

📋 SUCCESS CRITERIA EVALUATION:

[ ] At least 3 panes visible simultaneously IN HERDR
    Status: <MET|FAILED>
    Evidence: <pane count or explanation>

[ ] Per-pane output readable in HERDR without conflicts
    Status: <MET|FAILED>  
    Evidence: <sample output or conflict description>

[ ] tmux session intact before AND after Herdr
    Pre-trial: <status> | Post-trial: <status>
    Evidence: Session persistence check results

[ ] No loss of running pi sessions or agents
    Status: <MET|FAILED>
    Lost processes: <none or list what was lost>

[ ] Herdr overhead negligible (cost ~ /bin/bash)
    Memory delta: <MB used during trial>
    Status: <ACCEPTABLE|EXCESSIVE>

[ ] Kill switch works: exit → tmux attach restores control
    Status: <TESTED_NOT_READY>
    Rollback verified: <yes/no>

================================================================================

📝 ISSUES ENCOUNTERED (if any):
- <list any problems or edge cases>

🔧 RECOMMENDATIONS:
- <continue, modify approach, or abort permanently>

✅ DECISION GATE - Report to Brian:
   Herdr trial results are below. No adoption without Brian's explicit OK.
   tmux remains production fallback; Herdr is optional alternative.

================================================================================
```

---

## 4. Failure/Rollback Notification Template

Use immediately if any failure detected:

```text
================================================================================
⚠️  HERDR TRIAL FAILURE - ROLLBACK REQUIRED
Session: <SESSION_NAME>
Failure Time: <TIMESTAMP>
================================================================================

❌ FAILURE DETECTED:
   Type: <panes_missing|output_conflict|process_hang|memory_spike|other>
   Details: <what went wrong>
   
🚨 IMMEDIATE ACTIONS REQUIRED:

1. ABORT HERDR PROCESS (if still running)
   Command: [appropriate stop command] OR Ctrl+C
   
2. REGAIN CONTROL OF TMUX SESSION
   Command: tmux attach -t <SESSION_NAME>
   
3. VERIFY SESSION INTEGRITY
   Commands:
     - tmux list-panes -t <SESSION_NAME>
     - ps aux | grep -E "pi|ollama"
     
4. IF SESSION 'pi' IS MISSING: 
    ⛔ STOP immediately and report to Brian
    DO NOT attempt auto-restart of tmux session
    
5. NO DATA LOSS ACCEPTABLE
   If any files/processes lost, initiate incident response

================================================================================

ROLLBACK STATUS: <IN PROGRESS|COMPLETED|FAILED>
NEXT ACTION: <report_to_brian|retrial_after_fix|permanent_abort>
================================================================================
```

---

## 5. Success Celebration Template (All Criteria Met)

Use if all success criteria pass at trial end:

```text
================================================================================
🎉 HERDR TRIAL SUCCESSFUL - READY FOR REVIEW
Session: <SESSION_NAME>
Duration: <TOTAL_TIME> minutes
Completed: <TIMESTAMP>
================================================================================

✅ ALL SUCCESS CRITERIA MET:

   ✓ 3+ panes visible simultaneously IN HERDR
   ✓ Per-pane output readable without conflicts  
   ✓ tmux session intact (before & after)
   ✓ No loss of running pi sessions or agents
   ✓ Herdr overhead negligible (~/bin/bash cost)
   ✓ Kill switch functional

📊 FINAL METRICS:
   - Panes visible: <COUNT>
   - Memory impact: <MB delta>
   - CPU overhead: <usage % average>
   - Issues encountered: 0

================================================================================

📝 NEXT STEPS:
   [ ] Review complete logs at /tmp/herdr-trial-*.log
   [ ] Summarize for Brian in recommended format
   [ ] Prepare HERDR-NOTIFICATION-TEMPLATES.md update with lessons learned
   [ ] Document any configuration needed for production use

🚫 NO AUTO-ADOPTION:
   Herdr remains OPTIONAL. Adoption requires Brian's explicit OK after review.
   tmux remains PRODUCTION FALLBACK, never replaced.

================================================================================
```

---

## 6. Monitoring Script Output Format

The `HERDR-MONITOR.sh` script produces output compatible with these templates. Configure to inject current values via environment variables:

```bash
# Example injection at test start
export SESSION="pi"
export TRIAL_START="$(date +%s)"

# Script will auto-fill templates with:
#   - Current timestamp
#   - Running duration  
#   - Live pane statistics
#   - Memory/CPU metrics
```

---

## Template Usage Notes

- Replace `<VARIABLE>` placeholders with actual values before sending to Brian/Muse
- Include all command outputs used for verification in full (no truncation for audit)
- Attach any relevant logs when reporting via email/Muse chat
- Never modify templates - they may be audited by safety team

---

**Version**: 1.0  
**Last Updated**: 2026-12-19  
**Author**: Worker2 (pi-legion-setup)  
**Review Status**: Ready for commit to worktree
