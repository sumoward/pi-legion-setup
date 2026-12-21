# Ghost Bus — supervised factory runbook

Finish the Ghost Bus work as one supervised factory run: free local
lanes only, evidence at every gate, and a hard stop before merge.
See `FACTORY-MODE.md`, `QUEUE-GATES.md`, `BUILD-LEDGER.md`.

## 0. Preconditions — Legion SSH + Basalt health (fail → stop, no dispatch)

- [ ] `ssh` to the Legion returns a prompt; queue/Monitor reports
      dispatchable (`shouldDispatch=true`). Do not dispatch otherwise.
- [ ] Basalt `qwen4` answers a probe call; all 4 slots free so
      lead + 3 workers fit. No KV pressure.
- [ ] Paste the command + output for both checks. No output, no dispatch.

## 1. Deploy — preserve the dirty socat fixes

- [ ] The Legion main checkout holds uncommitted socat fixes
      (`FACTORY-MODE.md` § "Not yet"). Never `checkout`/`reset`/`clean`/
      `stash` in the main checkout.
- [ ] Deploy Ghost Bus only to its feature worktree: branch
      `factory/ghost-bus`, dir `.worktrees/ghost-bus`.
- [ ] `git status --porcelain` in the main checkout is byte-identical
      before and after deploy (same socat entries, nothing new).
- [ ] Cross-lab: another pane reads the diff and quotes pass/fail
      evidence before anything proceeds.

## 2. Plan — lead + 3 free local workers

- [ ] `features.json` lists the Ghost Bus slices, each with declared
      file ownership.
- [ ] All lanes local:

      python3 swarm-history/factory.py plan --features features.json \
        --worker-count 3 \
        --lead-json '{"provider":"basalt","model":"qwen4","classification":"local"}' \
        --worker-json '{"provider":"basalt","model":"qwen4","classification":"local"}'

- [ ] No paid lane, so no cost cap is consumed; record caps as 0 if the
      CLI requires them. Unknown spend is never planned.

## 3. Disjoint ownership

- [ ] Every feature owns a disjoint set of file paths; overlapping
      ownership must refuse the plan — fix the split, do not run through
      a collision.
- [ ] Workers edit only inside their declared ownership; one worktree +
      branch per feature.

## 4. Dispatch — explicit basalt/qwen4, stdin closed

- [ ] Dispatch through the existing queue/Herdr panes (factory is the
      policy layer, not an orchestrator).
- [ ] Every lane names its model explicitly: provider `basalt`, model
      `qwen4`. Never rely on defaults or fallback routing.
- [ ] Dispatch stdin closed (non-interactive); no worker may block
      waiting on input.
- [ ] Free Mode is local only — no silent cloud escalation. Any cloud
      need stops the run and asks Brian.

## 5. Tests — real evidence, not claims

- [ ] Per feature, run the real test command; exit code 0 required.
      Paste command + output into the commit/PR (test gate).
- [ ] Record eval evidence before queue entry:

      python3 swarm-history/factory.py eval <feature> \
        --passed <N> --total <N> --critical-failures 0 \
        --false-completion-rate 0

- [ ] Suite fully passing, zero critical failures, false-completion at
      threshold (default 0). Anything else stays out of the queue.

## 6. Ledger — $0 proof

- [ ] Record the explicit build entry (cost must be explicitly 0;
      `null` does not count as $0):

      python3 swarm-history/build_ledger.py record \
        --title "Ghost Bus" --provider basalt --model qwen4 \
        --classification local --cost-usd 0 --outcome <outcome>

- [ ] Verify with `python3 swarm-history/build_ledger.py report` that
      the entry shows provider `basalt`, model `qwen4`, cost 0.

## 7. Stop at the merge queue

- [ ] `factory.py complete <feature> --pr-url ...` moves the feature to
      the merge queue with eval evidence attached.
- [ ] Then STOP. `approve-merge` is a human action; do not run it, do
      not merge, do not push beyond the queue.

## 8. Human gate — no merge, no spend, no post without Brian

- [ ] Merge, spend, and publish require Brian's explicit OK
      (`AGENTS.md`, `QUEUE-GATES.md` § Human Gate). Prepare the
      evidence package; never execute the gate yourself.
- [ ] If caps trip or anything looks wrong: kill the run, report to
      Brian with the ledger and test output.

Every claim above needs command + output pasted before it is reported.