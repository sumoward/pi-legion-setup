# Safety & Testing

## 1. Audit-First Extension Policy

Third-party Pi extensions execute with user permissions. Every candidate package is audited via `scripts/audit-extension.ps1` before installation, and core guardrails are self-authored with zero dependencies in `extensions/local-templates/`.

| Guardrail | Location | Purpose |
|---|---|---|
| **`damage-control.ts`** | `extensions/local-templates/damage-control.ts` + `config/damage-control-rules.yaml` | Loads rules dynamically from `~/.pi/damage-control-rules.yaml`; blocks destructive commands (including split-flag `rm -r -f`, `mkfs`, `dd`, `git clean -fd`), blocks secret reads in **both** file tools **and** `bash`/`powershell`, blocks file-mutating bash commands in `lead` (`PI_LEAD_STRICT=1`), enforces shared per-task budget caps (`$0.50` hybrid / `$0.00` free), and writes `~/pi-logs/cost-ledger.jsonl` + `.swarm/<task>.json`. |
| **Engine-Enforced `lead` Mode** | `wsl/pi-swarm.sh` (`job-init`) | Launches `lead` with Pi `1.10.0` `--exclude-tools write,edit` + `PI_LEAD_STRICT=1` so `lead` cannot hoard coding work (opt-out: `PI_LEAD_ALLOW_EDITS=1`). |
| **Human-Only Merge Gate** | `~/pi-swarm.sh approve-merge` | Hard-refuses (`exit 4`) if `PI_ROLE` is set, displays diffs/logs, prompts `[y/N]` directly on `/dev/tty`, and merges `--no-ff`. |
| **`free-mode.ts`** | `extensions/local-templates/free-mode.ts` | `/free` local-only toggle; hard-blocks cloud providers across `model_select`, `before_agent_start`, and `before_provider_request`. |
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

Run Bun unit tests directly (Windows or WSL):

```bash
# Pi safety extension unit tests (YAML rules, bash secret blocking, split-flag rm, strict lead, $0 cap, shared cost ledger, /free)
bun test tests/safety-templates.test.ts

# Bundled Pi Swarm Voice plugin unit tests
cd plugins/pi-swarm-voice && bun test src/swarm.test.ts
```

## 3. Continuous Integration (`.github/workflows/ci.yml`)

Every push and pull request runs `ubuntu-latest` CI verifying:
- `bash -n` on all `wsl/*.sh` and `supervisor/*.sh`
- LF-only and UTF-8 no-BOM across `.sh`, `.ts`, and `.json`
- JSON & YAML parsing validation
- Secret and Tailscale CGNAT IP (`100.x.y.z`) leak scan across all tracked files
- `bun test tests/safety-templates.test.ts` and `plugins/pi-swarm-voice` install, test, and bundle build

## 4. No-Secrets Policy

- Never commit API keys, tokens, passwords, private keys, or Tailscale `100.x.y.z` IPs.
- Only the SSH **public** key (`hatch`, overridable via `PI_SSH_PUBKEY`) is configured by `scripts/03-wsl-pi-tmux-ssh.ps1`.
- `MOONSHOT_API_KEY` stays strictly in Windows User environment variables and forwards dynamically via `WSLENV=MOONSHOT_API_KEY` (with `/run/WSL/*_interop` auto-discovery over SSH/systemd).
