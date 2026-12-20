# Herdr Trial Plan (DHH Push Item 5 - Local Redo)

This is the pre-adoption trial plan, not the current deployment guide. The
2026-12-20 handover reports that Herdr was adopted on the Legion with tmux
retained as fallback; current Legion state is unverified from this repo.
See [the deployment record](BASALT-DEFAULT-2026-12-20.md). The checked-in
`pi-swarm.sh` and setup scripts still use tmux.

## 1. Goal

Test Herdr as an OPTIONAL alternative multi-agent pane manager. This trial explores whether Herdr can complement existing workflows without replacing tmux.

## 2. Non-Goals (Hard Constraints)

- NO replacing tmux: tmux remains the production fallback, never touched
- NO changes to ~/pi-swarm.sh or existing bash scripts
- NO spend: no subscriptions, no payments, no cloud services
- NO signups: no accounts required
- LOCAL only: Herdr must run on this machine without external dependencies
- TMUX SESSION MUST SURVIVE: kill Herdr by exiting and running `tmux attach -t pi`

## 3. Trial Steps (Manual Commands for Brian)

1. Verify tmux session exists (preflight only, no create):
   ```bash
   tmux has-session -t pi && tmux list-panes -t pi || echo "Session missing - abort"
   ```
2. Abort if session missing: never create/restart/kill tmux
3. Check Herdr binary available (abort if absent, no install):
   ```bash
   command -v herdr >/dev/null 2>&1 && echo "Herdr ready" || echo "Herdr not installed - abort"
   ```
4. Run Herdr trial with pre-existing tmux session
5. Verify success: 3 panes visible IN HERDR, output readable
6. Monitor for 30 minutes, log periodically

## 4. Success Criteria (All Must Pass)

- [ ] At least 3 panes visible simultaneously IN HERDR session pi
- [ ] Per-pane output readable in HERDR without conflicts or overlap
- [ ] tmux pi session intact before AND after Herdr
- [ ] No loss of running pi sessions or agents
- [ ] Herdr overhead negligible: cost equivalent to /bin/bash
- [ ] Kill switch works: exit Herdr, `tmux attach -t pi` restores full control

## 5. Failure/Abort Criteria & Rollback

If any failure occurs:
- Abort Herdr immediately with Ctrl+C or exit command
- Exit Herdr process completely
- Run `tmux attach -t pi` to regain full control of session
- Verify tmux session pi still intact and all agents running
- Rollback: exit Herdr; tmux attach -t pi; if session pi is missing, STOP and report to Brian; never auto-restart a tmux session
- No data loss acceptable during trial

## 6. Decision Gate

Report results to Brian after 30-minute time box:
- Summarize success criteria met/failed
- Include any issues encountered
- NO adoption without Brian's explicit OK
- Herdr remains optional; tmux is production fallback

---

Document version: 1.0 (local-only rewrite, no cloud references)
