# Swarm Operations & Architecture

The commands below operate the stock tmux swarm. On 2026-12-20 Muse recorded Herdr as the Legion default with tmux retained for rollback; see [[Legion Runbooks & Verification|Legion-Runbooks-and-Verification]] and the [Herdr launcher guide](https://github.com/sumoward/pi-legion-setup/blob/main/README.herdr.md).

## 1. Interactive `tmux` Wall (`pi:wall`) & Structured Jobs

By default the wall has a lead and three focused workers — `worker1` architect/builder, `worker2` tester/verifier, `worker3` judge/interrogator — plus a plain shell; `ops` is a separate window. Start a new wall with `PI_WORKER_COUNT=2` for the legacy four-pane layout. Scaling beyond 3 workers is only allowed with a sharpened-plan justification (`PI_SCALE_JUSTIFICATION="<reason>"` on the tmux wall, `--justify`/`PI_SCALE_JUSTIFICATION` on Herdr); each justification is recorded in `scale-justifications.log` for operator review. Every pane is tagged with a stable tmux user option `@pi_role` (`lead`, `worker1`, `worker2`, `worker3`, `shell`, `ops`) so title rewrites or swapped pane indices do not break routing.

### Structured Swarm Jobs

`dispatch <repo> <task-id> "<purpose>"` is shorthand for `job-init <repo> <task-id> free 0 "<purpose>"`.
Jobs write v3 state, run in bounded local stages, and do not respawn the interactive wall. Worker1 is the
only writer; the operator commits its changes and freezes the SHA with `job-freeze`.
Worker2 and shell review and test detached snapshots of that SHA. `job-done` requires both
passing receipts; `approve-merge` requires a human at a terminal and merges only the
reviewed/tested SHA. An invalidated or stopped job needs a new revision via `job-revise`.

| Stage owner | Model requests | Tool calls | Runtime |
|---|---:|---:|---:|
| Lead (plan) | 6 | 12 | 4 min |
| Worker1 (build) | 16 | 40 | 15 min |
| Worker2 (review) | 8 | 20 | 8 min |
| Shell (test) | 0 | 1 test command | 10 min |

A limit, two consecutive tool errors, or a third identical tool call stops the stage
and preserves its handoff. The operator supplies shell's test command as a JSON
argument array; it runs without a model connection. This workflow is mock-tested
only. The interactive wall is separate.

See the [Muse runbook](https://github.com/sumoward/pi-legion-setup/blob/main/docs/QUEUE-GATES.md#7-muse-verify-structured-handoffs-on-the-legion)
for exact commands and evidence locations.

## 2. Failover & Model Options (Windows + WSL2)

- **Local wall jobs**: Use `PI_LOCAL_PROFILE=basalt` (default) or `ollama` for the already-running backend. The wall checks readiness before launching sandboxed local panes; a failed check holds the launch instead of switching engines or falling back. Free or zero-budget jobs use the resident local profile, not a paid route. See [[Model Routing & Free Mode|Model-Routing-and-Free-Mode]] for the distinction from legacy interactive failover.
- **CLI and hotkeys**: Use `swarm --check` or `swarm --json` to discover commands, then `swarm wall status`, `swarm job queue`, `swarm herdr status`, or `swarm hotkeys`. In PowerShell use `scripts/swarm-cli.ps1`. Follow the [hotkey cheat sheet](https://github.com/sumoward/pi-legion-setup/blob/main/docs/HOTKEY-CHEAT-SHEET.md); tmux and Herdr both default to Ctrl+B but use different bindings.

The resident-profile and CLI changes are mock-tested only. For live acceptance and redacted timing capture, see [[Legion Runbooks & Verification|Legion-Runbooks-and-Verification]].

## 3. Quick Rollback

```bash
# Inside WSL: revert repo to pre-dispatch checkpoint tag
git -C ~/code/<repo> reset --hard checkpoint/<task-id>-<timestamp>

# Stop tmux swarm & remove clean worktrees (branches preserved)
~/pi-swarm.sh kill-all
~/pi-swarm.sh cleanup ~/code/<repo> <task-id>
```
