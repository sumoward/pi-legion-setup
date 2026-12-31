# CLI proxy integration (queue item 6)

One localhost routing endpoint in front of the swarm's model lanes,
free/local first, with per-agent rules, budgets, free→paid fallback and
a cost log — and a terms gate that keeps subscription logins out of the
proxy where vendors prohibit it.

## Design

```
Pi / swarm dispatch
        │
        ▼
swarm-history/cli_proxy.py   policy: rules, budgets, terms gate, cost log
        │
        ├── proxy lanes ──► CLIProxyAPI on 127.0.0.1:8317 ──► Basalt (local)
        │                                                  └─► API-key lanes
        └── direct lanes ─► Basalt direct · agy -p · Devin handoff · claude CLI
```

- **CLIProxyAPI** (MIT, `router-for-me/CLIProxyAPI`) is the optional
  data plane: one OpenAI/Claude/Gemini-compatible endpoint on
  loopback. It is never bound publicly; config validation rejects any
  non-loopback host, and the rendered config disables the management
  panel (`remote-management.allow-remote: false`, empty secret).
- **`cli_proxy.py` is the policy plane** and works with or without the
  proxy running. `plan_route()` turns a role/task into an ordered
  fallback chain; `execute_chain()` walks it, and a proxy-down failure
  skips every remaining proxy lane and lands on direct lanes. The
  proxy is an optimisation, never a single point of failure.
  Kill switch: `PI_SWARM_PROXY_DISABLED=1`.
- **Config** is `config/cli-proxy.json`: lanes (cost class, auth type,
  transport, terms status, optional verified prices), rules per
  role/task (`worker`, `worker:docs`, `lead`, `architect`, `reviewer`,
  `local-only`, `default`), and budget caps. No secrets: API-key lanes
  name an environment variable, never a value.

## Routing rules (free/local first)

| Role | Chain | Notes |
| --- | --- | --- |
| default | basalt-local → basalt-direct → opencode-free → kimi-api | paid last, explicit only |
| worker | basalt-local → basalt-direct → opencode-free → copilot-free → antigravity → grok-build → claude-direct → kimi-api | free, then plans already paid for, then paid |
| worker:hard | basalt-local → basalt-direct → claude-direct → antigravity → devin → grok-build → kimi-api | large or risky jobs |
| worker:docs | basalt-local → basalt-direct | docs never escalate to paid |
| lead | basalt-local → basalt-direct → antigravity → claude-direct → grok-build → kimi-api | included lanes need explicit selection |
| architect | basalt-local → claude-direct → antigravity → kimi-api → anthropic-api | strongest reasoning, paid explicit |
| reviewer | opencode-free → antigravity → grok-build → claude-direct → devin → basalt-local → basalt-direct | a different maker from the builder first |
| local-only | basalt-direct | private/offline, no proxy, no cloud |

This order is a starting judgement, not a measured result. `grok-build` and
`copilot-free` are off until a person checks their terms and login. The queue
does not send work by these rules yet. It reads the `failover` settings only
to write down advice; see [Failover settings](#failover-settings).

Blocked lanes are reported with reasons (`plan` prints `skipped`), not
silently dropped.

## Lane choice

Brian can pick which AI is tried first for a role, without editing the
routing file:

```
python3 swarm-history/cli_proxy.py choose claude-direct --role worker
python3 swarm-history/cli_proxy.py choices
python3 swarm-history/cli_proxy.py unchoose --role worker
```

- Choices live in `~/.config/pi-swarm/lane-choice.json` (override with
  `PI_LANE_CHOICE`), an object of role → lane id, written atomically
  with mode 600. A missing file changes nothing; a damaged file is
  ignored with a warning on stderr.
- `choose` refuses an unknown role or lane (exit 2) and prints whether
  the lane would be used now, or why not. `choices` prints each role's
  chosen lane and the lane that would be tried first.
- The choice only reorders the plan: the chosen lane moves to the
  front of that role's list (added if the rule does not name it), then
  every existing check runs unchanged. A choice never enables a
  disabled lane, never allows paid use, and never sends private work
  to the cloud. A blocked choice is reported in `skipped` with its
  reason, and the rest of the list behaves as today.

**This sets the plan only:** the queue still runs jobs on local models
until a runner for the other AI exists.

## Failover settings

The top-level `failover` block in `config/cli-proxy.json` holds six fields:

| Field | Rule |
| --- | --- |
| `mode` | `off`, `advise` or `on`. A missing block means `off`. Any other value is refused. |
| `defaultPrivacy` | `private` or `public` (the privacy gate default; unchanged). |
| `moveAfterFailures` | Integer 1–5. |
| `rateLimitCooldownMinutes` | Integer 1–1440. |
| `moveOn` | Non-empty list drawn from `verification_failed`, `judge_rejected`, `out_of_credit`, `rate_limited`, `unavailable`. |
| `finishLane` | A known lane that is `costClass: "local"` and `enabled: true`. |

Validation is strict: an unknown field, an unknown mode or `moveOn`
reason, an out-of-range number, a disabled lane, or a non-local
`finishLane` each raise a `ConfigError` naming the field and the bad
value — a typo never silently switches failover on. Inspect the current
settings and every rule's chain (off/blocked lanes marked with their
reason, read-only) with:

```
python3 swarm-history/cli_proxy.py failover
```

In mode `advise` or `on`, the queue adds a `failover` record to every failed
attempt: the lane that would be next (or null), the reason, and `ready`, which
is true once the job has failed `moveAfterFailures` times. It sends nothing
anywhere: both modes only write advice today.

`supervisor/failover.py` can mark a lane out of credit or rate limited in
`~/pi-logs/lane-state.json`, and the advice skips marked lanes. Nothing sets
these marks automatically yet. If the file is damaged, only local lanes are
named and the file is left alone for a person to repair.

## Budgets and cost log

- Caps in config: per-run and per-day USD, per-run and per-day tokens.
  Defaults are a backstop ($1/run, $5/day), **not** permission: paid
  lanes also need `--allow-paid` on the run, subscription/included
  lanes need explicit selection.
- **Fail closed:** a paid lane with unknown prices is blocked while a
  USD cap is set. Fill in verified per-MTok prices before enabling
  spend; costs are never invented. Local/free lanes cost an explicit
  $0. Subscription quota is opaque and logged as unknown cost.
- Every attempt appends one JSONL row (timestamp, agent, role, task,
  lane, provider, model, classification, transport, tokens,
  `costUsd`/`costKnown`, outcome) — the same field shape the build
  ledger uses, so proxy spend folds into "what was built, with which
  model, paid vs free" reporting. `budget --log <file>` summarises
  today's spend against the caps; unknown-cost calls are counted and
  flagged, and the USD total is then a lower bound.

## Terms check (2026-12-21) — read before enabling any lane

Proxying a paid subscription login is **not** generally permitted.
This is the finding that shapes the whole design:

| Lane | Verdict | Why |
| --- | --- | --- |
| Basalt / Ollama (local) | ✅ proxy | Own hardware, own models. |
| Kimi (Moonshot) API key | ✅ proxy | Official pay-as-you-go API; separate product from Kimi membership / Kimi Code quota. |
| Anthropic API key | ✅ proxy, disabled | Console API key is the sanctioned metered route. |
| Claude subscription OAuth | ⛔ never proxy | Anthropic: OAuth is for Claude Code / native Anthropic apps; routing Free/Pro/Max credentials through third-party tools is not permitted. Use the genuine `claude` CLI direct. |
| Antigravity / Gemini subscription OAuth | ⛔ never proxy | Google terms: using Antigravity credentials in third-party software, or the harness as a raw model proxy, is prohibited. Running unmodified `agy -p` / ACP as a subagent is permitted — direct lane only. |
| Gemini API key | ✅ proxy, disabled | AI Studio / Gemini API key is Google's sanctioned route into third-party tools. |
| Devin | ⛔ direct only | Cognition: Devin is a compound AI system; no third-party LLM API keys, no custom endpoint. Nothing exists to proxy. |
| ChatGPT/Codex subscription OAuth | ⚠️ unverified, blocked | No official mechanism found for third-party apps to bill a ChatGPT subscription; Codex OAuth reuse is undocumented. Blocked until terms are verified by a human; prefer an OpenAI API key lane. |
| OpenAI API key | ✅ proxy, disabled | Metered API key lane. |

Enforcement is in code, not just docs: config validation rejects any
`subscription-oauth` lane on proxy transport and any `direct-only`
lane on proxy transport, and `unverified` lanes are never routed.

### Privacy gate (default-deny for private/unclassified work)

`config/cli-proxy.json` sets `"failover": { "defaultPrivacy": "private" }`
and marks every local lane (`basalt-local`, `basalt-direct`, `ollama-local`)
with `"privateOk": true` and every external/cloud lane (including
`opencode-free`, subscription lanes, and paid API lanes) with
`"privateOk": false`. Any lane omitting `privateOk` defaults to
`costClass == "local"`.

In `cli_proxy.plan_route()`, private or unclassified work cannot route
to `opencode-free` or any other cloud lane unless the caller explicitly
opts in with `--allow-cloud` (`allow_cloud=True`) or `--privacy public`
(`privacy="public"`). The `architect` rule includes `basalt-direct`
immediately after `basalt-local` so design work stays local even when
the loopback proxy is down.

Sources checked 2026-12-21:

- Anthropic, Claude Code legal and compliance:
  https://code.claude.com/docs/en/legal-and-compliance
- Google Antigravity terms change (30 Nov 2026) reporting:
  https://enjoy.dev/blog/antigravity-google-account-ban/ and
  https://dev.to/hassann/antigravity-third-party-tools-what-googles-new-terms-allow-1ho5
- Devin custom-endpoint position:
  https://continuumcode.ai/guides/continuum-in-devin/
- Kimi subscription vs API separation:
  https://www.su8.codes/blog/kimi-subscription-vs-api-quota
- CLIProxyAPI (MIT, default port 8317, `config.yaml`):
  https://cliproxyapi.org/

## Operator setup (Brian gates: install, keys, spend)

1. Install CLIProxyAPI from its releases; pin a version and verify the
   checksum. (Login/payment gate: none for the binary itself.)
2. `python3 swarm-history/cli_proxy.py render-config > config.yaml`,
   then diff it against that release's `config.example.yaml` — the
   schema changes between releases. Set a long random
   `PI_SWARM_PROXY_KEY`; fill API-key sections from your environment
   locally. Never commit key values. Do **not** run any
   `--claude-login` / `--gemini-cli-login` / `--codex-login` flow.
3. Start it bound to `127.0.0.1:8317`; check with
   `python3 swarm-history/cli_proxy.py plan --role worker --probe`.
4. Before any paid lane: approve the spend, fill verified prices in
   `config/cli-proxy.json`, and pass `--allow-paid` per run.

## UNVERIFIED

- CLIProxyAPI binary not installed or run here; rendered config is a
  template to diff against the pinned release (schema versions differ).
- Basalt's OpenAI-compatible upstream shape (`127.0.0.1:8080/v1`)
  assumed from the provider registry health probe; confirm on Legion.
- No paid lane enabled, no prices filled in, no login performed.
- Dispatch/supervisor wiring (calling `execute_chain` from the queue)
  is a follow-up; this PR is the policy layer, config, docs and tests.
  Provider-registry PR #22 and factory PR #29 are not on `main` yet,
  so this branches from `main` and keeps lane ids compatible with both.
