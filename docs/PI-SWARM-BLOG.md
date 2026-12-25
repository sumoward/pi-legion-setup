# Pi Swarm: What we built on one Legion

This retrospective describes the December 20, 2026 deployment, not the
current default layout. See the [README](../README.md#architecture) for
current behavior.

I wanted a coding team I could watch work on the computer already on my desk. On
the Legion, that means Windows hosts the model and WSL runs Pi, with separate
Herdr panes for the lead, two workers, and a verification shell. Basalt serves
the local model; Ollama and tmux give me a way back. Whisper handles local
dictation when the GPU has room for it. The agents can build, review, and test a
change, but I decide what merges.

Across 17 merged pull requests, we made that setup easier to measure, recover,
and operate. A merge tells you what's in the repository, though, not what ran on
the Legion. Here's what changed and what we can actually vouch for.

## Make the local setup easier to trust

The first pass fixed the things that can make a working setup hard to reproduce:
invalid limits in the Basalt example config, Herdr launcher argument handling,
meeting-recorder scans that could hang on empty folders or send non-audio files,
and brittle Whisper startup. It also brought the voice plugin, recorder, and
proxy test suites into CI and clarified the difference between the Legion setup
and the stock Ollama/tmux installer
([PR #2](https://github.com/sumoward/pi-legion-setup/pull/2)).

We then built a [formal Basalt benchmark](BASALT-BENCHMARK-RUNBOOK.md) that
compares Basalt with its speculative drafter on and off against Ollama 9B and
27B. It measures more than speed: tool calls have to carry the right arguments,
patches have to pass tests, and the GPU has to sustain the load. The checker can
report adopt, reject, or incomplete; building it didn't produce a Legion
verdict ([PR #3](https://github.com/sumoward/pi-legion-setup/pull/3)).

We made Basalt and the Ollama 9B rollback explicit profiles. The switcher checks
health and available VRAM, unloads one engine before loading another, and checks
Whisper restoration on rollback. The isolated WSL launcher restricts Pi to the
selected loopback model and fails closed rather than trusting the legacy
`/free` hook to block cloud calls
([PR #4](https://github.com/sumoward/pi-legion-setup/pull/4)).
Strata became a pinned, checksum-verified, opt-in trial for one lead or
reviewer pane at a time, with a gate and cleanup path, not a new default
([PR #5](https://github.com/sumoward/pi-legion-setup/pull/5)).

On a shared GPU, dictation and model jobs can't all assume they go first. The
scheduler added resource-checked modes for Ollama 9B with Whisper, Basalt,
Ollama 27B, the Strata trial, and Whisper-only idle. Its queue puts dictation
before interactive work and interactive work before batch. Logs and dashboards
report admission failures, throughput, tool success, thermals, and estimated
savings ([PR #6](https://github.com/sumoward/pi-legion-setup/pull/6)).
We also pinned tools and dependencies, made SSH opt-in, standardized loopback
configuration, and added allowlisted Windows/WSL config backup and restore,
with [supply-chain](SUPPLY-CHAIN.md) and [rollback](ROLLBACK.md) notes
([PR #7](https://github.com/sumoward/pi-legion-setup/pull/7)).

## Keep paid models optional and their costs visible

The Mistral Nano/Flash work started as a [plan](MISTRAL-API-TIER-PLAN.md), with
no provider integration or spend
([PR #8](https://github.com/sumoward/pi-legion-setup/pull/8)). We aligned the
Kimi K3.1 Pro comparison rates across the configs and dashboard to $2 input
and $10 output per million uncached tokens, with separate cache rates. Those
rates support estimates, not billing claims
([PR #9](https://github.com/sumoward/pi-legion-setup/pull/9)).

The [implementation](MISTRAL-API-TIER-RUNBOOK.md) added explicit Nano and
Flash opt-ins, cheapest-first tier selection, paid escalation logging, per-job
and daily caps (a $1/day trial default), cached-input accounting, and separate
Pi Eval adoption gates. Local Qwen stays the default; Free Mode stays local.
Pi Eval ran against a mock API, not paid endpoints
([PR #10](https://github.com/sumoward/pi-legion-setup/pull/10)). The wiki refresh
put the runbooks, merged changes, and open acceptance questions in one place
([PR #13](https://github.com/sumoward/pi-legion-setup/pull/13)).

## Spend less time waiting and guessing

We added redacted per-attempt timing to show where a job waits: in the queue,
for the model, on a tool, or on a retry. Pi events and Basalt counters feed the
reports; unknowns stay unknown rather than becoming zeroes. A synthetic replay
exercises cold and warm starts, retries, and contention without pretending to
measure a physical GPU ([PR #11](https://github.com/sumoward/pi-legion-setup/pull/11)).
Selecting an already-healthy backend no longer restarts it. Real switches back
up config before changing it, autostart warms only the selected backend and
records when it's ready, and Basalt can use per-agent session affinity. There's
also an example compact, read-only reviewer profile
([PR #12](https://github.com/sumoward/pi-legion-setup/pull/12)).

A unified `swarm` CLI, a read-only `swarm doctor`, and a tmux/Herdr hotkey
guide made the controls easier to find. The recorder skips repeat Whisper
uploads after a successful transcription, and the Monitor refreshes lightweight
metadata automatically while fetching fresh pane output for explicit captures
and dispatch receipts ([PR #14](https://github.com/sumoward/pi-legion-setup/pull/14)).
Local dispatch now starts only with a verified Basalt or Ollama profile; if
the profile is unavailable, the job holds with a reason instead of falling back.
The supervisor reserves slots with leases, refills freed slots, gives the
operator pause, drain, cancel, and resume controls, and retries only bounded
pre-delivery transport failures on jobs marked safe to retry
([PR #15](https://github.com/sumoward/pi-legion-setup/pull/15)).
The next wiki update marked all four efficiency changes as mock-tested, not
measured speedups ([PR #16](https://github.com/sumoward/pi-legion-setup/pull/16)).

## Know exactly what we're approving

Structured handoffs now record who owns and acknowledges each stage, reject
duplicate or stale completions, and preserve the handoff when turn, tool, or
time limits stop an agent. One worker writes; the operator freezes a candidate
commit; and the reviewer and test shell work from separate snapshots of that
same commit. If the candidate changes, both receipts are invalidated. A finished
build is a handoff, not permission to merge: both receipts must pass before the
swarm asks me to approve the exact candidate
([PR #17](https://github.com/sumoward/pi-legion-setup/pull/17)).

One last change brought Whisper launcher validation back from the Legion
branch. The merged wrapper refuses to start with a missing or short auth token
or a disallowed bind host, and doesn't print the upstream URL. The branch
origin isn't evidence that the final merged wrapper has run on the Legion
([PR #18](https://github.com/sumoward/pi-legion-setup/pull/18)).

## Evidence Labels (`live`, `CI`, `mock`)

| Label | What it means here | What the evidence shows |
| --- | --- | --- |
| `live` | Only work Muse actually ran on the Legion on 2026-12-20. | A real Herdr Pi pane task used `basalt/qwen4` at $0, with Whisper off and Ollama/tmux retained for rollback. The **Prompt 7** trial measured a median **175.95 vs. 66.68 tokens/sec** on **different models**, with **20/20 valid tool calls** and a correct patch. Muse recorded **Prompt 7B** Herdr adoption. **Prompt 11** read-only scheduler status reported **11,176 MiB VRAM** in use; it did not switch modes. |
| `CI` | The GitHub Actions [quality gate](../.github/workflows/ci.yml), not Legion acceptance. | Syntax and file hygiene, JSON/YAML validation, secret and CGNAT address scans, TypeScript typechecking, unit tests, and the voice plugin build. |
| `mock` | Fixture and stub coverage, even when the suite runs on the Legion. Neither a merge nor a fixture test proves live operation. | This includes mocked Pi Eval, synthetic operational replay, and merged behavior still awaiting Legion acceptance. Nothing added in PRs #8–#18 has a recorded live acceptance run. In particular, #17's structured handoffs and receipts and #18's Whisper launcher validation are **merged and mock-tested, not yet verified live**. Plans, docs, and pricing estimates in that range are not runtime results. |

The [Legion verification page](https://github.com/sumoward/pi-legion-setup/wiki/Legion-Runbooks-and-Verification)
records Muse's results. That Legion checkout included local commits, so it was
not identical to GitHub `main`. The Prompt 7 numbers are not a verdict on the
formal Prompt 8 benchmark or a speedup attributable to these merges.

## What's next on the Legion

1. Run the [formal Prompt 8 benchmark](BASALT-BENCHMARK-RUNBOOK.md) and record
   its verdict separately from Prompt 7.
2. Rehearse the [backend switch and rollback](BACKEND-PROFILE-RUNBOOK.md) and
   [reboot recovery](REBOOT-RECOVERY-CHECKLIST.txt), including Whisper restoration.
3. Exercise [live scheduler mode changes](VRAM-SCHEDULER-RUNBOOK.md) and check
   the resulting alerts and dashboard instead of stopping at read-only status.
4. Run [the §7 checklist for PR #17](QUEUE-GATES.md#7-muse-verify-structured-handoffs-on-the-legion):
   check the handoffs, limits, frozen candidate, separate receipts, and approval
   on the Legion.
5. Verify [PR #18's Whisper launcher](https://github.com/sumoward/pi-legion-setup/pull/18)
   on the Legion: show that invalid settings fail before launch and that an
   allowed configuration starts the service, without exposing tokens or addresses.

The [README](../README.md) is the starting point if you want to try the stock
Ollama/tmux setup. If you're following the Legion build, the next thing to look
for is Muse's redacted runbook evidence, with the revision and model recorded
alongside the result.
