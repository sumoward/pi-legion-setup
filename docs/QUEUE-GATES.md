# Swarm Queue Gates (DHH Push Item 3)

## 1. Gate List (Order Required)

### (a) Simplicity Gate
Every artifact must pass "could this be simpler?" with 10-line AGENTS.md style rules: simple, delete over add.

### (b) Independent Review Gate
In a structured job, `delegate worker2` reviews the frozen base-to-candidate
diff read-only. Worker2 must supply nonempty `EVIDENCE:`, `BLAST-RADIUS:` and
`ROLLBACK:` lines and finish with `REVIEW: PASS`. A separate read-only,
lead-budget invocation independently interrogates those claims against the
same diff. Only a successful invocation ending with `VERDICT: ACCEPT` mints
the review receipt; rejection, an incomplete response, or no verdict stops
the stage. These are separate invocations of the same local model by default, so they
can share its blind spots.
The judge does not run candidate code or substitute for the test receipt.

### (c) Test Gate
Shell pane runs real test command; exit code 0 required; output must be pasted in commit message or PR.

### (d) Human Gate
Brian approves merge/spend/post. Workers never merge, never push, never spend funds without explicit OK.

## 2. How to Enter/Exit Each Gate

| Gate     | Writes                          | Verifies                      | Evidence to Unblock          |
|----------|---------------------------------|-------------------------------|------------------------------|
| Simplicity   | Author writes artifact          | Self-check + AGENTS.md rules  | Diff shows minimal changes   |
| Review       | Worker2 reviews diff and impact | Judge interrogates claims     | Accept for the frozen SHA    |
| Test         | Shell runs test command         | Exit code 0, output captured  | Terminal paste in PR body    |
| Human        | Workers prepare merge request   | Brian signs off               | Approval note in thread      |

## 3. Current Queue Status

| Work | Repository status | Remaining evidence |
|------|-------------------|--------------------|
| DHH rules, queue gates, Ollama collector, Herdr trial plan | On GitHub in `bf7f7e2` | Worker-branch SHAs are not part of the GitHub snapshot. |
| Prompt 6: Omarchy and Android Whisper | Snapshot `2994367`; CI scan correction [PR #1](https://github.com/sumoward/pi-legion-setup/pull/1) merged in `87e8b35`. The abandoned worker drafts are not the implementation on main. | Omarchy paste, offline S24 dictation, phone-to-Legion, and live network exposure remain unverified. See [device steps](BRIAN-DEVICE-STEPS.txt). |
| Prompt 7: Basalt | `a2f6b29` contains sample configs and [the reported trial and default decision](BASALT-DEFAULT-2026-12-20.md). | Current Legion state and raw benchmark data are unverified; this is not the formal Prompt 8 benchmark. |
| Prompt 7B: Herdr | Same snapshot contains the launcher and [trial artifacts](archive/herdr-trial-evidence.txt). The handover reports adoption on the Legion; the checked-in swarm and installer still use tmux. | Verify the actual Herdr workspace, panes and tmux fallback on the Legion. |

## 4. Rules (Always Apply)

- Prefer free local models; Free Mode is local only. Never silently escalate to cloud.
- Secrets never in files: use env vars, never commit secrets
- No merge without human gate approval
- Always show command + output before claims

## 5. Entry Flow Example

1. Author commits to feature branch with evidence
2. Simplicity: Check AGENTS.md rules exist and pass
3. Test: Run tests locally, paste exit code + output
4. Review: Worker2 reviews diff, posts review
5. Human: Brian approves in PR comments
6. Merge after all gates pass

## 6. Exit Flow Example

- Commit to branch with message referencing item number
- Queue status updated to DONE or PENDING
- Next item picked up when previous gate exits
- Blocker items remain blocked until fix approved

## Plan gate

`job-init`, `dispatch` and the queue (`submit` and dropped files) refuse work
without a plan: `why`, `how` (nonempty strings) and `successCriteria`,
`nonGoals`, `inputs`, `stopConditions`, `assumptions` (nonempty string
arrays). See [`supervisor/plan-example.json`](../supervisor/plan-example.json);
queue jobs carry the same object as `"plan"`. The plan is added to the model's
prompt. Before writing it, sharpen: what would a top professional do here, what
is the rawest material, and what outside check shows the result is right? The
gate checks that the fields are stated, not that they are good. The build gate's
arena likewise compares written approaches; it does not build them. Ad-hoc
`send`/`delegate` and the GitHub Actions dispatch are not gated.

## 7. Muse: verify structured handoffs on the Legion

To update the Legion, run this in Ubuntu. It does the update steps below and stops at the first problem:

```bash
cd ~/code/pi-legion-setup && git fetch github main && git show github/main:wsl/update-legion.sh > /tmp/u.sh && bash /tmp/u.sh
```

Repo tests use local fixtures; the Legion and installed Pi remain unverified here.
In Legion Ubuntu WSL as `sumow`, stop the queue timer and let any current
supervisor job and structured stages finish. Do not start another poller by
hand. After Paul merges, update the checkout and the bounded-stage CLI:

```bash
cd ~/code/pi-legion-setup
systemctl --user stop pi-supervisor.timer
systemctl --user is-active pi-supervisor.service  # wait for inactive before continuing
git fetch github main && git merge --ff-only github/main
git rev-parse HEAD  # confirm the approved merge is present
install -Dm 0644 wsl/pi_build_gate.py ~/.local/share/pi-swarm/wsl/pi_build_gate.py
install -Dm 0644 wsl/pi_handoff.py ~/.local/share/pi-swarm/wsl/pi_handoff.py
if [[ ! -L ~/pi-swarm.sh ]]; then
  install -m 0755 wsl/pi-swarm.sh ~/pi-swarm.sh
else
  test "$(realpath ~/pi-swarm.sh)" = "$PWD/wsl/pi-swarm.sh"
fi
systemctl --user try-restart pi-status-api.service pi-swarm-dashboard.service
systemctl --user list-units 'herdr*.service'
~/.local/bin/herdr pane list
```

Stop if the supervisor does not quiesce, the checkout cannot fast-forward, or
an installed path differs from the one your service or CLI uses. No unit
files or queue settings change. Then use a disposable repo and the approved
resident profile (`basalt` below; use `ollama` only if already selected).

```bash
export PATH="$PATH:/usr/lib/wsl/lib"
python3 ~/.local/share/pi-swarm/wsl/pi_local.py basalt --check
repo="$(mktemp -d "$HOME/code/handoff-check.XXXXXX")"
git -C "$repo" init -b main
printf '# Handoff fixture\n' > "$repo/README.md"
git -C "$repo" add README.md
git -C "$repo" commit -m 'Fixture base'
task="handoff-$(date +%s)"
PI_LOCAL_PROFILE=basalt ~/pi-swarm.sh job-init --plan ~/code/pi-legion-setup/supervisor/plan-example.json "$repo" "$task" free 0 'Add marker.txt containing legion-ok'
~/pi-swarm.sh delegate lead 'Plan the marker change and its test' "$task"
~/pi-swarm.sh delegate worker1 'Create marker.txt containing only legion-ok and a newline' "$task"
wt="$(~/pi-swarm.sh state "$task" | jq -r .worktrees.worker1)"
git -C "$wt" add marker.txt
git -C "$wt" commit -m 'Add verification marker'
~/pi-swarm.sh job-freeze "$task"
~/pi-swarm.sh job-done "$task" 'Must refuse: no receipts'
~/pi-swarm.sh delegate worker2 'Check that only the requested marker changed' "$task"
~/pi-swarm.sh state "$task" | jq -e '.handoffs["1"].review.receipt.gate.verdict == "ACCEPT"'
~/pi-swarm.sh delegate worker2 'Must refuse: duplicate review' "$task"
~/pi-swarm.sh delegate shell '["python3","-c","assert open(\"marker.txt\").read() == \"legion-ok\\n\""]' "$task"
~/pi-swarm.sh job-done "$task" 'Both receipts point to the frozen candidate'
~/pi-swarm.sh state "$task" | jq '{id,revision,candidate,handoffs,merge_approved}'
git -C "$wt" commit --allow-empty -m 'Simulate candidate drift'
~/pi-swarm.sh approve-merge "$task" # must refuse before prompting
~/pi-swarm.sh state "$task" | jq '{status,candidate,handoffs,merge_approved}'
```

Leave the timer stopped during the disposable smoke test so a real queue
job cannot compete for Basalt. After the smoke test, restore the timer if it
was running before the upgrade:

```bash
systemctl --user start pi-supervisor.timer
systemctl --user list-timers pi-supervisor.timer
```

Structured jobs run headlessly without changing the interactive wall. Worker1 is
the sole writer; the operator commits its changes. Worker2 and shell receive
separate detached snapshots of the same full SHA. Review is read-only; tests may
write temporary output in their disposable checkout but cannot change the
candidate or the build tree. Select the real test command as a JSON argv before
dispatch; test-only runs use the same isolation without a model connection.
Only Brian uses `approve-merge` at a human terminal for real work; the demo should
not be merged.

| Role | Model turns (requests) | Tool calls | Runtime |
|---|---:|---:|---:|
| lead | 6 | 12 | 4 min |
| worker1 | 16 | 40 | 15 min |
| worker2 | 8 | 20 | 8 min |
| shell | 0 | 1 test command | 10 min |

Role ceilings, two consecutive tool failures, or a third identical tool call
stop the stage and retain its acknowledged handoff. Inspect the log and working
tree before `~/pi-swarm.sh job-revise "$task"`; this opens a new revision without
reusing prior receipts. This is also required for an unmerged v3 job with a
review receipt from before the judge was introduced. An interrupted stage is
not replayed. Queue `done` is a build handoff only, not evidence that the
candidate is ready for Brian; queue builds in Herdr and headless fallback do
not invoke the structured review gate.

To resume an existing, unapproved v2 task after an upgrade, stop its old agents
and shells first, then run `~/pi-swarm.sh job-revise "$task" migrate-legacy` in WSL.
It preserves the task ID and worktrees, starts fresh handoffs, and carries no old
approval forward. Any legacy worker2 edits remain on their old branch; incorporate
needed changes into worker1's candidate before freezing it.

Put redacted commands/outcomes, checkout SHA, profile, task/revision, full
candidate SHA and receipt status in the Muse handoff. State lives in
`~/code/.swarm/<task>.json` (mirrored under the repository's `.swarm/`), with
stage logs under `~/pi-logs/<task>-<stage>-r<revision>.log`. The judge has a
separate `<task>-review-r<revision>-judge.log`; reviewer and judge diagnostics
are in their corresponding `.stderr.log` files. The private
`improvement-backlog.jsonl` beside the task state records verdicts, whether
the judge dissented, and the judge log path for inspection. No review receipt
is issued if the private backlog cannot be written. Queue build handoffs are
in `attempts[].handoff` in the supervisor result JSON. Do not attach raw
prompts, transcripts, credentials or network addresses.
