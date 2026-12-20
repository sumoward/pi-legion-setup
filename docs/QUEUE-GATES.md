# Swarm Queue Gates (DHH Push Item 3)

## 1. Gate List (Order Required)

### (a) Simplicity Gate
Every artifact must pass "could this be simpler?" with 10-line AGENTS.md style rules: simple, delete over add.

### (b) Cross-Lab Gate
Worker2 (independent pane) reviews the diff, quotes evidence, reports pass/fail before merging.

### (c) Test Gate
Shell pane runs real test command; exit code 0 required; output must be pasted in commit message or PR.

### (d) Human Gate
Brian approves merge/spend/post. Workers never merge, never push, never spend funds without explicit OK.

## 2. How to Enter/Exit Each Gate

| Gate     | Writes                          | Verifies                      | Evidence to Unblock          |
|----------|---------------------------------|-------------------------------|------------------------------|
| Simplicity   | Author writes artifact          | Self-check + AGENTS.md rules  | Diff shows minimal changes   |
| Cross-lab    | Worker2 reviews diff            | Quotes evidence, pass/fail    | Review comment with quote    |
| Test         | Shell runs test command         | Exit code 0, output captured  | Terminal paste in PR body    |
| Human        | Workers prepare merge request   | Brian signs off               | Approval note in thread      |

## 3. Current Queue Status

| Work | Repository status | Remaining evidence |
|------|-------------------|--------------------|
| DHH rules, queue gates, Ollama collector, Herdr trial plan | On GitHub in `bf7f7e2` | Worker-branch SHAs are not part of the GitHub snapshot. |
| Prompt 6: Omarchy and Android Whisper | Snapshot `2994367`; CI scan correction [PR #1](https://github.com/sumoward/pi-legion-setup/pull/1) merged in `87e8b35`. The abandoned worker drafts are not the implementation on main. | Omarchy paste, offline S24 dictation, phone-to-Legion, and live network exposure remain unverified. See [device steps](BRIAN-DEVICE-STEPS.txt). |
| Prompt 7: Basalt | `a2f6b29` contains sample configs and [the reported trial and default decision](BASALT-DEFAULT-2026-12-20.md). | Current Legion state and raw benchmark data are unverified; this is not the formal Prompt 8 benchmark. |
| Prompt 7B: Herdr | Same snapshot contains the launcher and [trial artifacts](../herdr-trial-evidence.txt). The handover reports adoption on the Legion; the checked-in swarm and installer still use tmux. | Verify the actual Herdr workspace, panes and tmux fallback on the Legion. |

## 4. Rules (Always Apply)

- Prefer free local models; Free Mode is local only. Never silently escalate to cloud.
- Secrets never in files: use env vars, never commit secrets
- No merge without human gate approval
- Always show command + output before claims

## 5. Entry Flow Example

1. Author commits to feature branch with evidence
2. Simplicity: Check AGENTS.md rules exist and pass
3. Test: Run tests locally, paste exit code + output
4. Cross-lab: Worker2 reviews diff, posts review
5. Human: Brian approves in PR comments
6. Merge after all gates pass

## 6. Exit Flow Example

- Commit to branch with message referencing item number
- Queue status updated to DONE or PENDING
- Next item picked up when previous gate exits
- Blocker items remain blocked until fix approved
