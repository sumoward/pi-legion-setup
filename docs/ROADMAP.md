# Pi Swarm roadmap

> **Motto: Pi Swarm enhancing Pi Swarm.** Mostly free LLMs, building
> itself in the open, testing how far self-building goes without much
> token cost. Muse/Devin review and an Antigravity pass are allowed,
> human fixes are allowed, but default execution is the swarm itself
> where feasible — and the build ledger proves which model built what,
> at what cost.

## Identity

Pi Swarm is a **free + local, open-source swarm** that uses the gaming
laptop — or whatever hardware the user already has — as much as
possible. Free models first; paid is optional escalation only, never
the default and never required. The destination is local and cheap,
but the whole gamut stays available: best paid models down to free
models that are still useful. Paid integration is not limited; it is
simply not where execution starts.

Pi Swarm is a **thin policy / routing / eval / cost-ledger layer** over
existing components (Pi, Herdr, T3, OpenHands-style sandboxes, provider
CLIs). It does not rebuild T3, Devin, or a general orchestrator.

## Execution rules

1. Default executor is the free local swarm (Basalt Qwen4 on the
   Legion, or the best free tier the hardware supports).
2. Escalate only on a defined failure/quality gate: eval failure,
   false completion, repeated tool errors, or a review rejection.
   Record why, to which model, and the cost in the build ledger.
3. Muse/Devin review and Antigravity passes are review lanes, not
   default builders. Human fixes are allowed and recorded as such.
4. Every step lands as branch + PR + tests; merging is Brian's gate.
   No payment or login without Brian.
5. A step is done only when its acceptance test passes and the ledger
   entry exists.

## Roadmap

Status key: done / current / next / planned. Cost class: $0 = free
local, sub = subscription review lane, paid = optional escalation.
Self-build: high = swarm builds it, med = swarm + review, low = human
or paid lead expected.

| # | Step | Status | Depends on | Acceptance test | Model tier | Cost | Self-build |
|---|------|--------|------------|-----------------|------------|------|------------|
| 1 | Eval/reliability harness v1 (PR #24) | done, PR open | — | 24/24 baseline, lying control flagged | local Basalt | $0 | high |
| 2 | Eval v2 harder suite + sandbox dispatch (PR #25) | done, PR open | 1 | eval tests 23/23; live Legion baseline UNVERIFIED | local Basalt | $0 | high |
| 3 | Dashboard / swarm history (PR #23) | done, merged | — | dashboard tests, live :8790 | sub review | sub | med |
| 4 | Provider registry free-first (PR #22) | done, PR open | — | registry tests, free lane default | local | $0 | high |
| 5 | Docs Herdr/Basalt defaults (PR #21) | done, PR open | — | docs match live defaults | local | $0 | high |
| 6 | T3 status API (PR #26) | current, PR open, CI green | 3 | status tests 10/10, read-only, Host guard | sub builder, local next | sub | med |
| 7 | Build/model ledger (PR #27) | current, PR open | 6 | ledger tests, $0/paid summary, in-app page | sub builder, local next | sub | med |
| 8 | Roadmap + positioning + hardware tiers (this PR) | current | 7 | hardware tests, tier table sourced | sub builder | sub | med |
| 9 | Hardware auto-detect → recommend/install/benchmark | next | 8, 2 | detect Legion + Dell, eval-gate the pick, ledger entry | local | $0 | high |
| 10 | T3 provider exposure: roles/model/lane per thread, approvals surface, worktree-per-thread | next | 6 | T3 thread shows lane; Supervised default | local + sub review | $0/sub | med |
| 11 | Dell Pi → Legion Basalt over Tailscale; link environments | next | 10 | Dell dispatch runs on Legion $0, ledger proves it | local | $0 | high |
| 12 | Sandbox/security hardening (Factory/OpenHands patterns, scaled down) | planned | 2 | deny-read secrets, egress allowlist, secret scan on push, autonomy levels | local | $0 | med |
| 13 | Factory multi-feature mode (paid lead optional, free workers, merge queue + eval gate, cost caps/kill switch) | planned | 2, 7, 12 | supervised 2–3 features, caps enforced, ledger per feature | free workers, paid lead optional | $0–paid | med |
| 14 | CLI proxy integration (CLIProxyAPI, localhost, budgets, free→paid fallback, terms check) | planned | 4, 7 | routing rules + cost log; direct fallback works | free first | $0–paid | med |
| 15 | Omarchy surface (bar widget/panel, hotkey/menu/CLI parity, notifications, FT theme, marketplace plugin) | planned | 6 | glanceable status on Dell, read-only | local | $0 | high |
| 16 | Install/onboarding (one-command setup per tier, model pull, first eval, doctor) | planned | 9 | fresh machine to first $0 build, timed | local | $0 | high |
| 17 | Housekeeping (merge gates #21/#22/#24–#27, Legion socat branch, repo About, Tailscale) | planned | Brian merges | no stale PRs, clean Legion tree | local | $0 | high |
| 18 | Docs/blog/showcase (self-building story with ledger numbers, wiki, Pages, screenshots) | planned | 7, 13 | published post, numbers from ledger only | local draft, human edit | $0 | med |
| 19 | Release/community (versioned release, changelog, contribution guide, model registry updates) | planned | 16, 18 | tagged release installable by a stranger | local | $0 | med |

## Borrow / reject

**Factory.ai (Droid)** — borrow, scaled down: deterministic controls
over model trust (command allow/ask/block rules), lifecycle hooks,
filesystem+network sandbox with deny-read for secrets, egress
allowlists, secret scanning on commit/push, autonomy levels, audit
telemetry. Reject: paid/cloud-first plans, closed runtime, enterprise
SSO/SCIM/VPC machinery, session mirroring to vendor cloud.
Sources: https://docs.factory.com/enterprise/llm-safety-and-agent-controls
https://docs.factory.com/enterprise https://docs.factory.com/enterprise/security

**OpenHands** — borrow: MIT core, Docker sandbox per conversation,
model-agnostic via LiteLLM-style routing, local model support
(Ollama/vLLM), ACP agent interop, event-stream audit. Reject: building
another Agent Canvas/orchestrator, enterprise/cloud edition
(PolyForm/commercial), hosted always-on agents as the default.
Source: https://github.com/OpenHands/OpenHands

## Hardware/model tiers

See `docs/HARDWARE-MODEL-TIERS.md`. Summary: CPU-only/light laptop =
control plane + tiny model or remote tailnet worker; 4–8GB VRAM =
3–7B coders, one worker; 12GB (Legion class) = 14B / MoE offload,
3 workers; 16–24GB = 24B dense or 30B-A3B MoE, 3–4 workers. Every
tier is $0 local; bigger hardware and better models slot in through
the registry + eval gate without redesign.

## Self-building loop

Each roadmap step is itself a ledger entry: builder model, provider,
classification, cost, outcome, tests. The headline metric is builds
and features shipped at $0 versus paid, with unknowns explicit. If
the free swarm stalls on a step, the escalation and its cost are part
of the story, not hidden from it.
