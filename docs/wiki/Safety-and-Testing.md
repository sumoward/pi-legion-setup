# Safety & Testing

## 1. Audit-First Extension Policy

Third-party Pi extensions execute with user permissions. Every candidate package is audited via `scripts/audit-extension.ps1` before installation, and core guardrails are self-authored with zero dependencies in `extensions/local-templates/`.

| Guardrail | Location | Purpose |
|---|---|---|
| **`damage-control.ts`** | `extensions/local-templates/damage-control.ts` + `config/damage-control-rules.yaml` | Loads rules dynamically from `~/.pi/damage-control-rules.yaml`; blocks destructive commands (including split-flag `rm -r -f`, `mkfs`, `dd`, `git clean -fd`), blocks secret reads in **both** file tools **and** `bash`/`powershell`, blocks file-mutating bash commands in `lead` (`PI_LEAD_STRICT=1`), enforces shared per-task budget caps (`$0.50` hybrid / `$0.00` free), and writes `~/pi-logs/cost-ledger.jsonl` + `.swarm/<task>.json`. |
| **Structured role limits** | `wsl/pi_local.py` + `wsl/pi_role_limits.mjs` | Lead plans and worker2 reviews in read-only workspaces; worker1 is the sole candidate writer. Requests, tool calls, and runtime are bounded per stage. |
| **Human-Only Merge Gate** | `~/pi-swarm.sh approve-merge` | Requires separate passing review and test receipts for the same frozen SHA and revision. Refuses candidate or base drift; a human must confirm the exact candidate in a terminal. |
| **Whisper launcher preflight** | `config/services/run-all.sh` | Requires `WHISPER_AUTH_TOKEN` in the environment (at least 32 characters) and a permitted `WHISPER_PROXY_HOST`. Refuses invalid configuration with exit 2 before starting the proxy. |
| **`free-mode.ts`** | `extensions/local-templates/free-mode.ts` | Selects and checks the local-only route; not a network boundary. See [Model Routing & Free Mode](https://github.com/sumoward/pi-legion-setup/wiki/Model-Routing-and-Free-Mode). |
| **`purpose-gate.ts`** | `extensions/local-templates/purpose-gate.ts` | `/purpose` session intent banner and optional strict scope gate (`PI_PURPOSE_GATE=1`). |
| **`tilldone.ts`** | `extensions/local-templates/tilldone.ts` | `/todo` hook-enforced task checklist for smaller local models (`PI_TILLDONE_ENFORCE=1`). |
| **`@gotgenes/pi-permission-system@58.1.0`** | `~/.pi/agent/extensions/pi-permission-system/config.json` | Secondary permission policy. Protected edits require a human and deny without one; Bash checks the effective path after `cd ~`, and skill denies also cover direct Pi reads. Use `/permission-system:settings` and `/permission-system:rules`. The latter can suspend a config rule in memory; the remaining policy decides. See [[Permission System Upgrade and Rollback\|Autostart-and-Rollback#permission-system-upgrade-and-rollback]] before changing an existing Legion profile. |

Full policy details: [SAFETY-EXTENSIONS.md](https://github.com/sumoward/pi-legion-setup/blob/main/SAFETY-EXTENSIONS.md).

## 2. Automated Verification

Run the full verification suite before pushing changes:

```powershell
# PowerShell 5.1 AST syntax, JSON validity, LF/no-BOM (.sh & .ts), bash -n (via WSL),
# YAML hygiene, secret + Tailscale CGNAT IP scan, and Bun unit tests
powershell -NoProfile -ExecutionPolicy Bypass -File .\tests\Verify-Repo.ps1

# Include live read-only host diagnostics (01-check + 05-verify)
powershell -NoProfile -ExecutionPolicy Bypass -File .\tests\Verify-Repo.ps1 -IncludeHostChecks
```

Run the CI test matrix locally (Linux or WSL):

```bash
npm ci
npm run typecheck
npm test
npm run test:meeting
npm run test:python
(cd plugins/pi-swarm-voice && bun install --frozen-lockfile && bun test && bun run build)
```

## 3. Continuous Integration (`.github/workflows/ci.yml`)

Pushes and pull requests targeting `main` run `ubuntu-latest` CI verifying:
- `bash -n` on tracked shell scripts
- LF-only and UTF-8 no-BOM for tracked `.sh` and `.ts` files
- JSON and YAML parsing and UTF-8 no-BOM validation
- Secret and Tailscale CGNAT IP (`100.x.y.z`) leak scan across all tracked files
- Root TypeScript checks and Vitest, meeting recorder tests with stubbed Whisper, Python proxy/launcher tests, and full Bun plugin tests and bundle build

The review fixes expanded coverage for the Prompt 4–6 code paths. The suites include fake engines, test credentials, and temporary homes; passing them does not verify an engine switch, device dictation or restore on the Legion. The structured handoff and Whisper launcher tests likewise cover fixtures, not a live deployment. See [[Legion Runbooks & Verification|Legion-Runbooks-and-Verification]] for the dated live evidence and run [the hardening checklist](https://github.com/sumoward/pi-legion-setup/blob/main/docs/LEGION-HARDENING-RUNBOOK.md) for host acceptance.

## 4. No-Secrets Policy

- Never commit API keys, tokens, passwords, private keys, or Tailscale `100.x.y.z` IPs.
- Only the SSH **public** key (`hatch`, overridable via `PI_SSH_PUBKEY`) is configured by `scripts/03-wsl-pi-tmux-ssh.ps1`.
- `MOONSHOT_API_KEY` stays strictly in Windows User environment variables and forwards dynamically via `WSLENV=MOONSHOT_API_KEY` (with `/run/WSL/*_interop` auto-discovery over SSH/systemd).
