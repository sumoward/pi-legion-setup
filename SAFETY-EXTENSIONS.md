# Safety & Extensions — Audit-First Policy

> **Rule #1**: Pi runs with full local filesystem & shell access by default ("YOLO mode").
> **Never run Pi unattended without Damage Control + git worktree isolation + human approval gates.**
> **Rule #2**: **NEVER install unreviewed third-party Pi extensions.** Extensions execute arbitrary TypeScript/Node code inside Pi with full access to your user account.

---

## 1. Active Self-Authored Safety Extensions (`extensions/local-templates/`)

All four core guardrails are self-authored, zero-dependency TypeScript extensions deployed to both Windows (`%USERPROFILE%\.pi\agent\extensions\`) and WSL (`~/.pi/agent/extensions/`) by `scripts/03-wsl-pi-tmux-ssh.ps1` and `scripts/04-tmux-launcher.ps1`:

1. **Damage Control (`damage-control.ts` + `config/damage-control-rules.yaml`)**
   - Dynamically loads custom rules from `~/.pi/damage-control-rules.yaml` (with built-in baseline fallback).
   - Intercepts `bash`, `powershell`, `read`, `write`, and `edit` tool calls before execution.
   - Blocks destructive shell commands including split-flag `rm -r -f` / `rm --force --recursive`, `mkfs`, `dd if=`, `diskpart`, `Remove-Item -Recurse -Force`, `git push --force`, direct push to `main`/`master`, `git reset --hard`, `git clean -fd`, `curl | bash`, `wsl --unregister`, `git merge`, `gh pr merge`, and package publishes.
   - Blocks secret-path access on **both** file tools **and** `bash`/`powershell` commands (`.env`, `.env.*`, `auth.json`, `~/.ssh/*`, `*.pem`, `*.key`, `credentials*.json`), blocks protected write paths (`/etc/**`, `.git/config`, `/mnt/c/Windows/**`), and enforces active workspace boundaries.
   - Enforces read/delegate-only mode on `lead` (`PI_ROLE=lead` + `PI_LEAD_STRICT=1`), blocking file-mutating shell commands while permitting `~/pi-swarm.sh delegate|peek|job-done|status|state` and read-only git/test checks. Paired with Pi `1.10.0`'s native `--exclude-tools write,edit` CLI flag in Swarm Task Mode (`PI_LEAD_ALLOW_EDITS=1` escape hatch).
   - Enforces per-task budget caps (`PI_BUDGET_CAP_USD=0.50` default; `$0.00` blocks paid cloud calls while allowing `$0` local Ollama), logs every turn to `~/pi-logs/cost-ledger.jsonl`, and atomically syncs shared spend to `.swarm/<task-id>.json` so `lead` and `worker2` share one cap.
2. **Free Mode (`free-mode.ts`)**
   - `/free` (or `/free on|off|status` / `PI_FREE_MODE=1`) forces local-only Ollama execution (`fallback/free` -> `ollama/qwen3.8:27b` -> `ollama/qwen3.5:9b`).
   - Selects the local-only fallback, displays a `FREE $0` badge, and logs `$0` turns to `~/.pi/agent/free-mode-cost.jsonl`. The hooks are guardrails, not a network boundary: Pi 1.10.0 catches request-hook exceptions, so a throw cannot be relied on to cancel a cloud call. Keep paid providers out of local-only configurations.
3. **Purpose Gate (`purpose-gate.ts`)**
   - Reads `PI_PURPOSE` from `~/pi-swarm.sh` or `/purpose <goal>` and pins the declared purpose to the system prompt (`PI_PURPOSE_GATE=1` enables strict tool gating).
4. **Tilldone (`tilldone.ts`)**
   - `/todo [add|done|list|clear --confirm]` tracks deterministic checklists (`PI_TILLDONE_ENFORCE=1` requires a task list before mutating tools; clearing requires human confirmation).

---

## 2. Audited Third-Party Extensions & Shortlist

| Package | Category | What it offers | Status | Notes |
|---|---|---|---|---|
| `@gotgenes/pi-permission-system` | Safety | Config-driven permission rules (`~/.pi/agent/extensions/pi-permission-system/config.json`) | **AUDITED & INSTALLED** | Installed idempotently by `03-wsl-pi-tmux-ssh.ps1` (skip with `-SkipNpmExtensions`) |
| `@erikenz/pi-model-fallback` | Routing | Virtual failover chains (`fallback/builder`, `fallback/free`) with 30m cooldown | **AUDITED & INSTALLED** | Configured via `config/model-fallback.json` |
| `pi-advisor-flow` | Hybrid Cost | Qwen 9B executor + Kimi K3.1 Pro plan/failure/completion gates | **AUDITED & INSTALLED** | Secret redaction enabled |
| `pi-antigravity-acp-provider` | Provider | Antigravity ACP provider bridge | **AUDITED & INSTALLED** | Optional interactive provider |
| `disler/pi-vs-claude-code` | Reference | Reference patterns for Purpose Gate, Tilldone, Damage Control | **NOT INSTALLED** | Replaced by our zero-dependency self-authored templates |
| `@aliou/pi-guardrails` / `@oisin-ee/pi-guardrails` | Safety | Alternate tool/bash guardrails | **NOT INSTALLED** | Superseded by `damage-control.ts` + YAML rules |
| `aldoborrero/pi-agent-kit` / `alexoberneyer/pi-extensions` | Swarm / Voice | Third-party swarm/voice toolkits | **NOT INSTALLED** | Superseded by `wsl/pi-swarm.sh` + `plugins/pi-swarm-voice/` |
| `privateer-speak` | Voice | Local `/talk` & `/speak` | **NOT INSTALLED** | Superseded by `Win+H` + Pi Swarm Voice |

---

## 3. Mandatory Audit Protocol (Before Enabling Any New Third-Party Extension)

Use `scripts\audit-extension.ps1` to inspect any candidate repo safely in gitignored `quarantine/` without executing it:

```powershell
.\scripts\audit-extension.ps1 -RepoUrl "https://github.com/<owner>/<repo>"
```

Manual checklist before installing:
1. **No `postinstall` scripts** in `package.json` executing shell commands or downloading binaries.
2. **Zero unexpected network calls** (`fetch`, `http`, `https`, `axios`, `curl`, `wget`, WebSockets).
3. **Zero secret harvesting** (no reading `~/.ssh`, `~/.aws`, `~/.pi/agent/auth.json`, `.env`, or dumping `process.env`).
4. **Zero `eval` / `new Function` / obfuscated/minified code**.
5. **Pin exact version or commit SHA** and verify in a disposable git worktree first.

---

## 4. Human Approval Gates (Non-Negotiable)

Pi agents **propose** on isolated `pi/<task-id>-*` worktree branches; humans approve and execute merges via the **human-only** merge gate:

```bash
~/pi-swarm.sh approve-merge <task-id> [--cleanup]
```

- `approve-merge` **hard-refuses** (`exit 4`) if `PI_ROLE` is set in the environment (no Pi agent can ever invoke it) and requires an interactive `[y/N]` confirmation directly from `/dev/tty`.
- Human approval is always required before:
  - `git merge` / `gh pr merge`
  - `npm publish` / package releases / deployments
  - Sending emails, messages, or external API mutations
  - Financial spend beyond the per-task cap
  - Deleting repositories, branches, or WSL distributions
