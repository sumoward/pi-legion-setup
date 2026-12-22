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
is already pulled and registered with Pi, and that the checkout is
complete. Every gap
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
5. **Prove the tier.** Run the benchmark/eval gate on this machine,
   against the exact Ollama model tag the installer pulled for your
   tier (step 4) — not Basalt, which a stock install does not
   provision. The doctor's `eval-gate` check reports where you
   stand: the task suite (`eval/tasks-v2.json`) is a required input
   checked independently of the historical baseline report
   (`eval/BASELINE-V2-2026-12-21.md`); if the suite is missing it
   tells you to restore it from a full checkout first, and a
   baseline on its own never counts as a pass. When no baseline is
   found yet it warns with the exact commands, generated for your
   tier's tag (the doctor only looks — it never runs the gate
   itself). Substitute your tier's tag below (workstation-24:
   `qwen3-coder:30b`; gaming-16/12: `qwen2.5-coder:14b`; gaming-8:
   `qwen2.5-coder:7b`; gaming-6/4: `qwen3:4b`; cpu-only:
   `qwen2.5-coder:1.5b`):

   **Register the tag with Pi first.** Pulling a model into Ollama
   does not make it selectable by Pi: Pi uses its own registry
   (`$PI_CODING_AGENT_DIR/models.json` when that variable is set,
   else `~/.pi/agent/models.json`), and the bundled registry only lists
   the 9B/27B rollback models under `ollama` — not your tier tag.
   Without this step the eval warms the model in Ollama, then Pi
   cannot select it and the gate never runs. The doctor's
   `pi-model` / `eval-gate` fixes print a ready-to-run registration
   command for your exact tag (idempotent; it preserves everything
   already registered, replaces the registry atomically so a
   failed write cannot corrupt it, and writes nothing if the
   registry is unreadable or its `ollama` provider points away
   from local Ollama — a loopback `baseUrl` spelled
   `http://localhost:11434/v1` or `http://[::1]:11434/v1` is
   fine and is preserved). Or add the entry by hand under
   `providers.ollama.models` in that same `models.json`,
   creating the provider block if it
   is absent (use your tier's context for `contextWindow`; the
   doctor fills it in for you):

   ```json
   {
     "providers": {
       "ollama": {
         "baseUrl": "http://127.0.0.1:11434/v1",
         "api": "openai-completions",
         "apiKey": "ollama",
         "compat": {
           "supportsDeveloperRole": false,
           "supportsReasoningEffort": false
         },
         "models": [
           {
             "id": "<tier-model-tag>",
             "name": "<tier-model-tag> (Ollama tier model)",
             "reasoning": false,
             "input": ["text"],
             "contextWindow": 32768,
             "maxTokens": 8192,
             "cost": {"input": 0, "output": 0,
                      "cacheRead": 0, "cacheWrite": 0}
           }
         ]
       }
     }
   }
   ```

   Then verify Pi can select the tag, and stop if it is not listed.
   Use the executable the eval gate will launch — `$PI_BIN`, else
   `~/.npm-global/bin/pi`, not whatever `pi` happens to be on
   `PATH`. If your Pi lives elsewhere, `export PI_BIN=/path/to/pi`
   first and use it for both commands. The pin lines below export
   `PI_BIN` (a bare name resolved via `PATH`) and a non-empty
   `PI_CODING_AGENT_DIR` as absolute paths resolved from the
   checkout: the eval launches Pi from a fresh task directory per
   trial, where a relative override such as `PI_BIN=./pi` or
   `PI_CODING_AGENT_DIR=./profile` — fine in the checkout — would
   point into the trial directory and miss both the executable
   and the registry you just verified. Run the whole block, pin
   lines included, in the shell you run the gate from:

   ```bash
   # Pin Pi paths absolute first: eval trials run Pi from a fresh
   # directory, where a relative PI_BIN/PI_CODING_AGENT_DIR would
   # point somewhere else.
   export PI_BIN="$(python3 -c 'import os, shutil; p = os.path.expanduser(os.environ.get("PI_BIN") or "~/.npm-global/bin/pi"); print(os.path.abspath(p) if "/" in p else os.path.abspath(shutil.which(p)) if shutil.which(p) else p)')"
   [ -z "${PI_CODING_AGENT_DIR:-}" ] || export PI_CODING_AGENT_DIR="$(python3 -c 'import os; print(os.path.abspath(os.path.expanduser(os.environ["PI_CODING_AGENT_DIR"])))')"
   "$PI_BIN" --list-models ollama   # must list <tier-model-tag>
   ```

   Only then run the gate and the benchmark (the gate command
   repeats the pin lines, so it is safe to run on its own from
   the checkout):

   ```bash
   # Pin Pi paths absolute first: eval trials run Pi from a fresh
   # directory, where a relative PI_BIN/PI_CODING_AGENT_DIR would
   # point somewhere else.
   export PI_BIN="$(python3 -c 'import os, shutil; p = os.path.expanduser(os.environ.get("PI_BIN") or "~/.npm-global/bin/pi"); print(os.path.abspath(p) if "/" in p else os.path.abspath(shutil.which(p)) if shutil.which(p) else p)')"
   [ -z "${PI_CODING_AGENT_DIR:-}" ] || export PI_CODING_AGENT_DIR="$(python3 -c 'import os; print(os.path.abspath(os.path.expanduser(os.environ["PI_CODING_AGENT_DIR"])))')"
   python3 -m eval.harness run --suite eval/tasks-v2.json --agent pi:ollama:<tier-model-tag> --trials 2 --out ~/eval-results/gate-$(date +%Y%m%d%H%M%S)-$$
   python3 swarm-history/worker_benchmark.py --base-url http://127.0.0.1:11434 --model <tier-model-tag> --concurrency 2,3,4 --rounds 2
   ```

   Each eval invocation writes to its own timestamped `--out`
   directory, so a rerun — including one blocked at backend
   warmup — never overwrites a prior run's results or trace.
   Only if you have explicitly provisioned Basalt (the Legion
   profile, separately from the stock Ollama install) use the
   Basalt recipe instead: `--agent pi:basalt:qwen4` for the eval
   and `--base-url http://127.0.0.1:8080 --model qwen4` for the
   benchmark, with the same per-run `--out` directory.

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
- **Pi cannot select the tier model / `--list-models ollama`
  does not list it:** the tag is pulled into Ollama but not
  registered with Pi (check you registered it in the active
  profile: `$PI_CODING_AGENT_DIR/models.json` when set, else
  `~/.pi/agent/models.json`). Run the registration command from
  the doctor's `pi-model` fix (or add the entry by hand, step 5),
  then re-check with the pinned verify block in step 5
  (`"$PI_BIN" --list-models ollama`, pin lines included) before
  running the gate — that is the executable the gate launches,
  which may not be the `pi` on your `PATH`. If verification
  lists the tag but the gate's trials cannot find Pi or the
  registry, a relative `PI_BIN`/`PI_CODING_AGENT_DIR` was not
  pinned absolute before the gate: trials run from fresh
  directories, so re-run the whole gate block from the checkout.
- **Doctor says the eval suite is missing:** restore
  `eval/tasks-v2.json` from a full checkout (`git restore --
  eval/tasks-v2.json`) before running the gate; a historical
  baseline report cannot substitute for the suite.
- **Eval gate fails:** that is the system working. Demote, shrink
  context/workers, re-gate, and let the ledger record what actually
  happened.
