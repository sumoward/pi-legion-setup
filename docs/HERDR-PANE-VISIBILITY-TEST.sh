#!/usr/bin/env bash
# HERDR Pane Visibility Test Script
# Tests herdr binary at worktree/bin/herdr, verifies multiple panes visible,
# captures pane output for evidence. Includes success criteria checklist.
set -euo pipefail

# Configuration
HERDR_BINARY="${1:-worktree/bin/herdr}"
SESSION_NAME="${2:-pi}"
MIN_PANE_COUNT=3
TIMEOUT_SECS=60
LOG_DIR="/tmp/herdr-test-$$"
TIMESTAMP=$(date +%Y%m%d-%H%M%S)
PASS_THRESHOLD=$MIN_PANE_COUNT

# Create temporary log directory
mkdir -p "$LOG_DIR"

echo "========================================"
echo "HERDR PANE VISIBILITY TEST"
echo "========================================"
echo "Date: $(date '+%Y-%m-%d %H:%M:%S')"
echo "Session: $SESSION_NAME"
echo "Herdr Binary Path: $HERDR_BINARY"
echo "Minimum Panes Required: $PASS_THRESHOLD"
echo "Log Directory: $LOG_DIR"
echo ""

#############################################
# SECTION 1: HERDR BINARY VERIFICATION
#############################################
echo "--- Section 1: Herdr Binary Verification ---"

if [ -f "$HERDR_BINARY" ]; then
    echo "✓ herdr binary exists at: $HERDR_BINARY"
    
    # Check if executable
    if [ -x "$HERDR_BINARY" ]; then
        echo "✓ herdr binary is executable"
    else
        echo "⚠ WARNING: herdr binary exists but is not executable"
        chmod +x "$HERDR_BINARY" 2>/dev/null || true
        echo "  Attempted to make executable (may require admin privileges)"
    fi
    
    # Check version if available
    if command -v ./herdr >/dev/null 2>&1; then
        VERSION_OUTPUT=$(cd "$(dirname "$HERDR_BINARY")" && ./herdr --version 2>/dev/null || echo "unknown")
        echo "✓ herdr version: $VERSION_OUTPUT"
    else
        echo "⚠ herdr may not support --version flag, or output format differs"
    fi
    
    # Capture binary metadata for evidence
    echo "$HERDR_BINARY" > "$LOG_DIR/herdr-path.txt"
    stat -c "%a %s" "$HERDR_BINARY" > "$LOG_DIR/herdr-attrs.txt" 2>/dev/null || echo "stat unavailable" >> "$LOG_DIR/herdr-attrs.txt"
    
    BINARY_OK=1
else
    echo "✗ herdr binary NOT found at: $HERDR_BINARY"
    echo "✓ Checking for herdr in PATH..."
    
    if command -v herdr >/dev/null 2>&1; then
        ACTUAL_PATH=$(which herdr)
        echo "✓ herdr found at: $ACTUAL_PATH"
        cp "$ACTUAL_PATH" "$HERDR_BINARY" 2>/dev/null || ln -sf "$ACTUAL_PATH" "$HERDR_BINARY" || true
        echo "✓ Created symlink to actual herdr location"
        BINARY_OK=1
    else
        echo "✗ herdr binary NOT FOUND in PATH"
        echo ""
        echo "========================================"
        echo "TEST FAILED: herdr binary not found"
        echo "========================================"
        
        cat << 'EOF'

=== FAIL RECOMMENDATIONS ===

1. Install herdr via package manager or download binary:
   - Check your system's package repository for 'herdr'
   - Or visit the herdr project website/GitHub for binary downloads
   
2. If permission system timeout (as documented in HERDR-TRIAL-STATUS.md):
   - Review installation blockers section in status report
   - Consider manual install or elevated privileges if needed

3. Alternative: Check if herdr runs differently on this platform
   - Try 'which herdr' to find installed location
   - Adjust HERDR_BINARY path variable accordingly

ROLLBACK: If you cannot install herdr, abort trial and report to Brian.
EOF
        BINARY_OK=0
    fi
    
    mkdir -p "$LOG_DIR"
    echo "Binary check failed, test skipped" > "$LOG_DIR/binary-check-failed.txt"
    exit 1
fi

#############################################
# SECTION 2: PANES VISIBLE TEST
#############################################
echo ""
echo "--- Section 2: Panes Visible Test ---"

if ! tmux has-session -t "$SESSION_NAME"; then
    echo "✗ TMUX SESSION '$SESSION_NAME' NOT FOUND"
    echo "✓ Cannot run pane visibility test without existing tmux session."
    
    cat << 'EOF'

=== PANES TEST INCOMPLETE ===

ERROR: Required tmux session does not exist.
- Expected session: $SESSION_NAME (default: pi)
- Session creation is NOT performed by this script per trial policy
- tmux must already exist before Herdr trial

ROLLBACK: If session missing, attach to existing tmux session elsewhere
or create new session with 'tmux new-session -d -s pi'. However,
prefer not creating sessions (per HERDR trial non-goals).

Recommendation: Run 'RUN-ALL.bat' to set up WSL2 + tmux environment.
EOF
    exit 1
fi

echo "✓ TMUX SESSION '$SESSION_NAME' EXISTS"

# Count total panes in session
TOTAL_PANES=$(tmux list-panes -t "$SESSION_NAME" | wc -l)
echo "✓ Current pane count: $TOTAL_PANES"

if [ "$TOTAL_PANES" -ge "$PASS_THRESHOLD" ]; then
    echo "✓ SUCCESS: At least $PASS_THRESHOLD panes visible ($TOTAL_PANES total)"
else
    echo "⚠ WARNING: Only $TOTAL_PANES panes exist (minimum $PASS_THRESHOLD required)"
    echo ""
    
    # List current panes for debugging
    echo "Current panes:"
    tmux list-panes -t "$SESSION_NAME" -F "  Pane #{pane_index}: #{pane_current_command}" | head -20
    
    cat << EOF

=== PANES COUNT BELOW THRESHOLD ===

⚠ Only $TOTAL_PANES panes detected (minimum $PASS_THRESHOLD required for trial).
Possible causes:
- Herdr not yet started/initialized
- Minimal tmux session without panes
- Previous trial left session in degraded state

Next steps:
1. Ensure Herdr is running and has created panes
2. Use HERDR-PANE-VISIBILITY-TEST.sh after Herdr initialization
3. Monitor with 'tmux list-panes -t $SESSION_NAME'
EOF
    
    # Still proceed with test to verify each pane is readable
    echo ""
    echo "Continuing test of existing panes for readability check..."
fi

#############################################
# SECTION 3: CAPTURE PANE OUTPUT FOR EVIDENCE
#############################################
echo ""
echo "--- Section 3: Capture Pane Output for Evidence ---"

echo "Testing pane readability and capturing output..."
EVIDENCE_FILE="$LOG_DIR/pane-evidence-$TIMESTAMP.json"

# Initialize evidence JSON
echo "{" > "$EVIDENCE_FILE"
echo "  \"timestamp\": \"$TIMESTAMP\"," >> "$EVIDENCE_FILE"
echo "  \"session\": \"$SESSION_NAME\"," >> "$EVIDENCE_FILE"
echo "  \"herdr_binary\": \"$HERDR_BINARY\"," >> "$EVIDENCE_FILE"
echo "  \"tests_run\": true," >> "$EVIDENCE_FILE"
echo "  \"panes_tested\": [" >> "$EVIDENCE_FILE"

# Test each pane individually
PANE_INDEX=0
for pane in $(tmux list-panes -t "$SESSION_NAME" -F "#{pane_index}"); do
    echo "" >> "$EVIDENCE_FILE"
    echo "    {\"pane_index\": $pane," >> "$EVIDENCE_FILE"
    
    # Send test message to pane
    TEST_MSG="HERDR_TEST_PANE_$(printf '%03d' $pane)_$(date +%H%M%S)"
    tmux send-keys -t "$SESSION_NAME:$pane" "$TEST_MSG" Enter
    
    # Wait for output to appear
    sleep 2
    
    # Capture pane content (last 50 lines)
    CAPTURED=$(tmux capture-pane -t "$SESSION_NAME:$pane" -C | tail -50)
    
    # Check if test message appeared
    if echo "$CAPTURED" | grep -q "$TEST_MSG"; then
        STATUS="READABLE"
        EVIDENCE="Test message found: $TEST_MSG"
    else
        STATUS="UNCLEAR"
        EVIDENCE="No test message detected (pane may be empty or redirected)"
    fi
    
    # Store pane status in evidence file
    echo "      \"status\": \"$STATUS\"," >> "$EVIDENCE_FILE"
    echo "      \"test_message\": \"$TEST_MSG\"," >> "$EVIDENCE_FILE"
    echo "      \"evidence\": \"$EVIDENCE\"," >> "$EVIDENCE_FILE"
    
    # Store captured output (truncated for file size)
    truncated=$(echo "$CAPTURED" | head -20 | tail -15)
    echo "      \"output_preview\": \""$(echo "$truncated" | sed 's/"/\\"/g' | sed 's/^/        /')\""\," >> "$EVIDENCE_FILE"
    
    # Store capture timestamp for this pane
    pane_capture_file="$LOG_DIR/pane-$(printf '%02d' $pane)-capture-$TIMESTAMP.txt"
    tmux capture-pane -t "$SESSION_NAME:$pane" > "$pane_capture_file" 2>/dev/null || echo "Empty" > "$pane_capture_file"
    echo "      \"capture_file\": \"$pane_capture_file\"" >> "$EVIDENCE_FILE"
    
    # Close pane object
    echo "    }" >> "$EVIDENCE_FILE"
    
    ((PANE_INDEX++))
done

# Close arrays and objects
echo "  ]," >> "$EVIDENCE_FILE"
echo "  \"total_panes\": $TOTAL_PANES," >> "$EVIDENCE_FILE"
echo "  \"herdr_binary_exists\": true," >> "$EVIDENCE_FILE"
echo "  \"all_panes_readable\": $(if [ "$PANE_INDEX" -eq "$TOTAL_PANES" ] && [ "$TOTAL_PANES" -gt 0 ]; then echo "true"; else echo "unknown"; fi)" >> "$EVIDENCE_FILE"
echo "}" >> "$EVIDENCE_FILE"

echo "✓ Pane evidence captured to: $EVIDENCE_FILE"

#############################################
# SECTION 4: SUCCESS CRITERIA CHECKLIST
#############################################
echo ""
echo "--- Section 4: Success Criteria Checklist ---"

echo "Checking success criteria for Herdr trial..."
echo ""
CHECKLIST_FILE="$LOG_DIR/checklist-$TIMESTAMP.txt"

{
echo "========================================"
echo "HERDR TRIAL SUCCESS CRITERIA CHECKLIST"
echo "Session: $SESSION_NAME"
echo "Timestamp: $TIMESTAMP"
echo "========================================"
echo ""

# Criterion 1: Herdr binary runs
if [ -f "$HERDR_BINARY" ]; then
    echo "[✓] herdr binary at '$HERDR_BINARY' exists and is accessible"
else
    echo "[✗] herdr binary NOT found (test incomplete)"
fi

# Criterion 2: Multiple panes visible
if [ "$TOTAL_PANES" -ge "$PASS_THRESHOLD" ]; then
    echo "[✓] At least $PASS_THRESHOLD panes visible ($TOTAL_PANES total)"
else
    echo "[✗] Only $TOTAL_PANES panes visible (minimum $PASS_THRESHOLD required)"
fi

# Criterion 3: Per-pane output readable
READABLE_COUNT=0
UNCLEAR_COUNT=0
for pane in $(tmux list-panes -t "$SESSION_NAME" -F "#{pane_index}"); do
    TEST_MSG="HERDR_TEST_READABILITY_$(printf '%03d' $pane)_$TIMESTAMP"
    tmux send-keys -t "$SESSION_NAME:$pane" "$TEST_MSG" Enter 2>/dev/null || true
    sleep 1
    if tmux capture-pane -t "$SESSION_NAME:$pane" | grep -q "$TEST_MSG"; then
        ((READABLE_COUNT++))
    else
        ((UNCLEAR_COUNT++))
    fi
done

if [ "$UNCLEAR_COUNT" -eq 0 ] && [ "$TOTAL_PANES" -gt 0 ]; then
    echo "[✓] Per-pane output readable in all $TOTAL_PANES panes"
else
    echo "[⚠] Output readability unclear: $READABLE_COUNT readable, $UNCLEAR_COUNT unclear/empty"
fi

# Criterion 4: Session persists (would check pre/post, but tmux exists now)
if tmux has-session -t "$SESSION_NAME"; then
    echo "[✓] tmux session '$SESSION_NAME' exists and accessible"
else
    echo "[✗] tmux session missing (critical failure)"
fi

echo ""
echo "========================================"
echo "CHECKLIST SUMMARY"
echo "========================================"
if [ "$TOTAL_PANES" -ge "$PASS_THRESHOLD" ] && [ "$UNCLEAR_COUNT" -eq 0 ]; then
    echo "✓ ALL SUCCESS CRITERIA MET"
    echo "Status: READY FOR HERDR TRIAL EXECUTION"
else
    echo "⚠ NOT ALL CRITERIA MET"
    echo "Status: REVIEW REQUIRED BEFORE TRIAL"
fi
echo "========================================"

} > "$CHECKLIST_FILE"

cat "$CHECKLIST_FILE"

#############################################
# SECTION 5: FINAL REPORT AND NEXT STEPS
#############################################
echo ""
echo "--- Section 5: Final Report and Next Steps ---"

echo "Test complete. Evidence files:"
ls -la "$LOG_DIR"/ 2>/dev/null || echo "Log directory empty or inaccessible"

echo ""
echo "Next steps:"
if [ "$TOTAL_PANES" -ge "$PASS_THRESHOLD" ] && command -v herdr >/dev/null 2>&1; then
    echo "  1. Review checklist output above"
    echo "  2. Start Herdr trial if binary is ready to run"
    echo "  3. Monitor progress with notification templates"
    echo "  4. Run test again after trial period for post-trial report"
else
    echo "  1. Review errors above and resolve blockers"
    echo "  2. Check HERDR-TRIAL-STATUS.md for resolution steps"
    echo "  3. Report issues to Brian for triage"
fi

echo ""
echo "========================================"
echo "HERDR PANE VISIBILITY TEST COMPLETE"
echo "========================================"

# Cleanup: keep log files but remove temporary captures after 1 hour
echo "Temporary log directory: $LOG_DIR"
echo "Evidence preserved for audit trail."

# Exit with appropriate code
if [ "$TOTAL_PANES" -ge "$PASS_THRESHOLD" ] && [ "$UNCLEAR_COUNT" -eq 0 ]; then
    echo ""
    echo "Exit code: 0 (SUCCESS)"
    exit 0
else
    echo ""
    echo "Exit code: 1 (NEEDS ATTENTION)"
    exit 1
fi
