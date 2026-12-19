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

| Item | Artifact                      | Branch                                                                                   | Status   | Notes                                                                                        |
|------|-------------------------------|------------------------------------------------------------------------------------------|----------|------------------------------------------------------------------------------------------------|
| 2    | AGENTS.md                     | pi/dhh-push-agents                                                                       | DONE     | Commit ec73005                                                                                |
| 3    | docs/QUEUE-GATES.md           | pi/dhh-push-gates                                                                        | DONE     | Commit 1c22648                                                                                 |
| 4    | collectors                    | pi/dhh-push-collectors                                                                   | DONE     | Commit 4a3a4df                                                                                 |
| 5    | herdr plan                    | pi/dhh-push-herdr                                                                        | DONE     | Commit 25a5c24                                                                                 |
| 6    | Prompt                         | pi/prompt6-omarchy-android-whisper-worker1 (0474211), pi/prompt6-omarchy-android-whisper-worker2 (36524c6) | BLOCKED | 6 type errors, 0.0.0.0 + fallback token print, fal.ai cloud refs, no device/offline/no-public-exposure evidence |

### Item 6 Blocker Details
- Typecheck FAILS: 6 errors remain
- Bind address 0.0.0.0 with fallback token print detected
- Worker2 config contains fal.ai cloud references (violates local-only rule)
- No device/offline/no-public-exposure verification evidence collected

## 4. Rules (Always Apply)

- Free/local models only: ollama qwen3.5:9b, never silent cloud calls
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
