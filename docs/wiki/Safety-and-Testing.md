# Safety & Testing

## 1. Audit-First Extension Policy

Third-party Pi extensions execute with user permissions. Every candidate package is audited via `scripts/audit-extension.ps1` before installation, and core guardrails are self-authored with zero dependencies in `extensions/local-templates/`.

| Guardrail | Location | Purpose |
|---|---|---|
| **`damage-control.ts`** | `extensions/local-templates/damage-control.ts` + `config/damage-control-rules.yaml` | Loads rules dynamically from `~/.pi/damage-control-rules.yaml`; blocks destructive commands (including split-flag `rm -r -f`, `mkfs`, `dd`, `git clean -fd`), blocks secret reads in **both** file tools **and** `bash`/`powershell`, blocks file-mutating bash commands in `lead` (`PI_LEAD_STRICT=1`), enforces shared per-task budget caps (`$0.50` hybrid / `$0.00` free), and writes `~/pi-logs/cost-ledger.jsonl` + `.swarm/<task>.json`. |
| **Engine-Enforced `lead` Mode** | `wsl/pi-swarm.sh` (`job-init`) | Launches `lead` with Pi `1.10.0` `--exclude-tools write,edit` + `PI_LEAD_STRICT=1` so `lead` cannot hoard coding work (opt-out: `PI_LEAD_ALLOW_EDITS=1`). |
| **Human-Only Merge Gate** | `~/pi-swarm.sh approve-merge` | Hard-refuses (`exit 4`) if `PI_ROLE` is set, displays diffs/logs, prompts `[y/N]` directly on `/dev/tty`, and merges `--no-ff`. |
| **`free-mode.ts`** | `extensions/local-templates/free-mode.ts` | Selects and checks the local-only route; not a network boundary. See [Model Routing & Free Mode](https://github.com/sumoward/pi-legion-setup/wiki/Model-Routing-and-Free-Mode). |
| **`purpose-gate.ts`** | `extensions/local-templates/purpose-gate.ts` | `/purpose` session intent banner and optional strict scope gate (`PI_PURPOSE_GATE=1`). |
| **`tilldone.ts`** | `extensions/local-templates/tilldone.ts` | `/todo` hook-enforced task checklist for smaller local models (`PI_TILLDONE_ENFORCE=1`). |
| **`@gotgenes/pi-permission-system`** | `~/.pi/agent/extensions/pi-permission-system/config.json` | Secondary defense-in-depth permission denylist. |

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
- LF-only and UTF-8 no-BOM across `.sh`, `.ts`, and `.json`
- JSON & YAML parsing validation
- Secret and Tailscale CGNAT IP (`100.x.y.z`) leak scan across all tracked files
- Root TypeScript checks and Vitest, meeting recorder tests with stubbed Whisper, Python proxy/launcher tests, and full Bun plugin tests and bundle build

The review fixes expanded coverage for the Prompt 4–6 code paths. The suites include fake engines, test credentials, and temporary homes; passing them does not verify an engine switch, device dictation or restore on the Legion. See [[Legion Runbooks & Verification|Legion-Runbooks-and-Verification]] for the dated live evidence and run [the hardening checklist](https://github.com/sumoward/pi-legion-setup/blob/main/docs/LEGION-HARDENING-RUNBOOK.md) for host acceptance.

## 4. No-Secrets Policy

- Never commit API keys, tokens, passwords, private keys, or Tailscale `100.x.y.z` IPs.
- Only the SSH **public** key (`hatch`, overridable via `PI_SSH_PUBKEY`) is configured by `scripts/03-wsl-pi-tmux-ssh.ps1`.
- `MOONSHOT_API_KEY` stays strictly in Windows User environment variables and forwards dynamically via `WSLENV=MOONSHOT_API_KEY` (with `/run/WSL/*_interop` auto-discovery over SSH/systemd).
