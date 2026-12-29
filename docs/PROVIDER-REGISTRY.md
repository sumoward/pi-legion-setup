# Provider Registry — free-first routing for all Brian's AI accounts

Canonical config: `config/provider-registry.json`. CLI: `scripts/provider_registry.py`,
also exposed as `swarm providers list|check|route`.

## Principle

Free is the default and the most important lane. Paid and included-account
capacity are never used silently: paid requires `--allow-paid`, included
accounts (Devin, Muse) require `--allow-included` or explicit selection.

Two kinds of option are distinguished honestly:

- **Pi models** (`pi-model`): Basalt Qwen4, Ollama Qwen, Kimi, planned Mistral.
  These can sit in Pi fallback chains.
- **External agents** (`external-agent`): OpenCode Free, GitHub Copilot Free,
  Antigravity `agy`, Devin/Paul, Muse. These are dispatch/handoff options,
  not Pi providers; the registry does not pretend Pi can call them as models.

## Order

1. `basalt` — local free default, `basalt/qwen4`, GPU Whisper off while serving.
2. `ollama` — local free rollback, `ollama/qwen3.5:9b` (27B heavy alternative).
3. `opencode-free` — DeepSeek V4.1 Flash Free default; Hy4 Flash Free
   alternative; Big Pickle may train, avoid private code.
4. `copilot-free` — GitHub Copilot Free; paid sandbox stays disabled.
5. `antigravity` — free `agy`, Dell default/system-work lane, opaque quota.
6. `devin` — included account, explicit selection, PR handoff.
7. `muse` — included account, orchestrator/reviewer via chat/Drive handoff.
8. `kimi` — paid builder/architect, `--allow-paid` only.
9. `mistral-planned` — disabled, plan-only, no signup/key/spend approved.

## Commands

```bash
python3 scripts/provider_registry.py list
python3 scripts/provider_registry.py check --probe
python3 scripts/provider_registry.py route --policy free --json
python3 scripts/provider_registry.py route --policy builder          # Kimi blocked
python3 scripts/provider_registry.py route --policy builder --allow-paid
python3 scripts/provider_registry.py route --policy review --allow-included
swarm providers route --policy free
```

Policies: `free`, `local-only`, `builder`, `review`, `all`.

## Auth detection (no secrets)

`check` is metadata-only: command presence on PATH, config-path existence,
env-var presence (never values), and optional loopback HTTP probes for
Basalt/Ollama. Account logins for Copilot/Antigravity/Devin are reported as
`installed-auth-unverified` rather than probed with credentials. OpenCode free
models need no account; the Console account is optional.

## Fallback behaviour

`route` returns an ordered chain plus a `blocked` list with reasons
(paid/included/disabled/excluded), so a dispatcher can fall through free
options first and stop before spend. Existing Pi fallback chains in
`config/model-fallback.json` remain the in-Pi mechanism; this registry is the
cross-agent selection layer above them.

Nothing dispatches from this list yet. See the [agent failover plan](AGENT-FAILOVER-PLAN.md).
