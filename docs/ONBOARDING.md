# Onboarding: fresh machine to first $0 build

Roadmap step 16. Pi Swarm is free + local first, on hardware you
already have. One read-only command tells you where you stand:

```bash
python3 swarm-history/doctor.py            # human report
python3 swarm-history/doctor.py --json     # machine report
python3 swarm-history/doctor.py --strict   # warnings also fail (CI)
```

The doctor never installs, downloads, writes, or phones home. It
checks Python (3.10+, stdlib only — nothing to pip-install), git,
Ollama, Pi, free disk, your hardware tier, whether the tier's model
is already pulled, and that the checkout is complete. Every gap
comes with the exact fix, and the report ends with ordered next
steps. Missing optional pieces warn rather than fail, so a CPU-only
control-plane machine still gets a useful report.

(This is the onboarding doctor. `scripts/swarm_doctor.py` is the
separate live-service health check for a running Legion/WSL setup.)

## The path

1. **Clone and check.** Clone the repo, run the doctor above.
2. **Install the two tools it cannot install for you** (by design —
   no surprise installs, no `curl | sh`):
   - Ollama, from <https://ollama.com/download>, if you will run a
     local model on this machine.
   - Pi, the coding agent the swarm drives; sign in with a
     free/local provider first. Never use cloud silently.
3. **Dry-run the install plan** for your detected tier
   ([HARDWARE-INSTALL.md](HARDWARE-INSTALL.md)):

   ```bash
   python3 swarm-history/hardware_install.py
   ```

   Read the steps: tier, model, download size, disk check. Nothing
   has been downloaded yet.
4. **Apply when ready** — both flags, deliberately:

   ```bash
   python3 swarm-history/hardware_install.py --apply --yes
   ```

   This pulls the model and smoke-tests it (`SWARM-OK`).
5. **Prove the tier.** Run the benchmark/eval gate on this machine.
   The doctor's `eval-gate` check reports where you stand: pass when
   an eval baseline is present (`eval/BASELINE-V2-2026-12-21.md` or
   `eval/tasks-v2.json`), warn with the exact commands when none is
   found yet (the doctor only looks — it never runs the gate itself).
   The two commands are:

   ```bash
   python3 -m eval.harness run --suite eval/tasks-v2.json --agent pi:basalt:qwen4 --trials 2 --out ~/eval-results/gate
   python3 swarm-history/worker_benchmark.py --concurrency 2,3,4 --rounds 2
   ```

   Until the gate passes, your tier is an estimate; a failure demotes the
   model for this hardware (smaller model, shorter context, fewer
   workers — see the degradation ladder in
   [HARDWARE-MODEL-TIERS.md](HARDWARE-MODEL-TIERS.md)).
6. **Record it in the build ledger** with the gate result: model,
   tier, local / `$0`. `$0` is only claimed where the ledger proves
   it.
7. **First build.** Dispatch a small feature to the swarm and watch
   the merge queue stop for your approval — nothing merges, spends,
   or posts without your explicit OK.

## By machine class

- **Gaming laptop (8–24GB VRAM):** the full local lane. Lead + up to
  3–4 workers, eval-proven tier, $0 builds.
- **CPU-only / light laptop:** control plane, dashboard, queue, tiny
  edits. Dispatch real coding to a gaming-laptop worker over
  Tailscale at $0 instead of forcing a big model onto small hardware.
- **No suitable hardware at all:** free cloud tiers exist, but they
  are labelled free in the ledger and chosen explicitly — never a
  silent fallback, and paid escalation only on a defined gate
  failure, recorded with reason and cost.

## Troubleshooting

- **Doctor says Ollama/Pi missing:** install manually (step 2), then
  re-run the doctor. It will not do it for you.
- **Install plan blocked on disk:** free space or pick the smaller
  model in your tier; the plan states the gigabytes needed.
- **Smoke test fails:** the model pulled but does not answer
  cleanly. Try the next tier down before blaming the swarm.
- **Eval gate fails:** that is the system working. Demote, shrink
  context/workers, re-gate, and let the ledger record what actually
  happened.
