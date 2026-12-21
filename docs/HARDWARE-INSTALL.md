# Hardware auto-detect → install / benchmark

Roadmap step 9. `swarm-history/hardware.py` detects the machine and
recommends a free/local tier (see
[HARDWARE-MODEL-TIERS.md](HARDWARE-MODEL-TIERS.md));
`swarm-history/hardware_install.py` turns that recommendation into an
install/benchmark plan — **dry-run by default, no surprise installs**.

## The flow

```bash
python3 swarm-history/hardware.py            # detect + recommend a tier
python3 swarm-history/hardware_install.py    # dry-run plan (default)
python3 swarm-history/hardware_install.py --json
python3 swarm-history/hardware_install.py --vram-gb 12 --ram-gb 64
```

The plan is a step list: detect → Ollama present? → free disk? →
pull the tier's model → smoke test → benchmark/eval gate → ledger
entry. Each step is `done`, `ready`, `warn`, `blocked`, `skipped`,
or `manual`, with the exact argv command where one exists.

To actually pull the model and run the smoke test, both flags are
required — one without the other refuses and runs nothing:

```bash
python3 swarm-history/hardware_install.py --apply --yes
```

## Safety contract

- **Nothing mutates by default.** The pull is the only mutating step,
  and it needs `--apply --yes` together.
- **This tool never installs software.** If Ollama is missing, the
  plan is `blocked` and points at <https://ollama.com/download> for a
  manual install. There is no `curl | sh`, no package manager, no
  sudo, no silent cloud fallback.
- **Disk is checked before any download** (model size × 1.2
  headroom). Too little free disk blocks the pull; unknown free disk
  warns instead of guessing.
- **Already-pulled models are skipped**, so re-running is cheap and
  idempotent.
- Commands are argv lists, never shell strings, and the model tag
  must pass a strict allowlist before it can reach a command.

## Tier → model pull

One concrete, Apache-2.0 Ollama tag per tier (sizes are Q4_K_M
download estimates; the tier table has the capability notes):

| Tier | Pull | ~Size |
|------|------|-------|
| workstation-24 | `qwen3-coder:30b` | 19GB |
| gaming-16 / gaming-12 | `qwen2.5-coder:14b` | 9GB |
| gaming-8 | `qwen2.5-coder:7b` | 4.7GB |
| gaming-6 / gaming-4 | `qwen3:4b` | 2.5GB |
| cpu-only | `qwen2.5-coder:1.5b` | 1GB |

The Legion's Basalt profile is provisioned separately and is
deliberately **not** auto-installed: gaming-12 pulls the stock 14B,
and adopting Basalt stays an operator decision.

## Proof, not promises (ledger honesty)

A plan, a pull, and even a passing smoke test (`SWARM-OK`) only prove
the model loads. The tier stays `estimate: true, proven: false`
until the benchmark/eval gate runs on that machine
(`swarm-history/worker_benchmark.py` against the serving endpoint,
plus the eval harness). Only then is the tier recorded in the build
ledger as local / `$0` with the gate result — and a gate failure
demotes the model for that hardware, whatever the plan said. `$0` is
the local cost class, never a proven build cost on its own.

## CPU-only machines

A Dell-class laptop gets the tiny model for small edits, but its real
lane is control plane + dispatch to a gaming-laptop worker over
Tailscale at $0. The plan says so instead of pretending otherwise.
