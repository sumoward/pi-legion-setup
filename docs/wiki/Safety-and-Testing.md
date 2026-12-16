# Safety & Testing

## 1. Audit-First Extension Policy

Third-party Pi extensions execute with user permissions. Every package is audited via `scripts/audit-extension.ps1` before installation, and core guardrails are self-authored with zero dependencies in `extensions/local-templates/`.

| Guardrail | Location | Purpose |
|---|---|---|
| **`@gotgenes/pi-permission-system`** | `~/.pi/agent/extensions/pi-permission-system/config.json` | Denies `.env*`, `~/.ssh/*`, `*id_rsa*`, `*id_ed25519*`, `*.pem`, `*.key`, `auth.json`, `rm -rf`, `git push`, `git merge`, `gh pr merge`, `git reset --hard`, `publish`, and `wsl --unregister`. |
| **`damage-control.ts`** | `extensions/local-templates/damage-control.ts` | Enforces `$0.50` per-task Kimi budget cap (`PI_BUDGET_CAP_USD=0.50`), blocks destructive commands and out-of-workspace writes. |
| **`free-mode.ts`** | `extensions/local-templates/free-mode.ts` | `/free` local-only toggle; hard-blocks cloud providers across `model_select`, `before_agent_start`, and `before_provider_request`. |
| **`purpose-gate.ts`** | `extensions/local-templates/purpose-gate.ts` | `/purpose` session intent banner and scope guard. |
| **`tilldone.ts`** | `extensions/local-templates/tilldone.ts` | `/todo` hook-enforced task checklist for smaller local models. |

Full policy and shortlist details: [SAFETY-EXTENSIONS.md](https://github.com/sumoward/pi-legion-setup/blob/main/SAFETY-EXTENSIONS.md).

## 2. Automated Verification

Run the built-in test suites before pushing changes:

```powershell
# PowerShell syntax, JSON validity, UTF-8 no-BOM, LF line endings, secret scan, and host checks
powershell -NoProfile -ExecutionPolicy Bypass -File .\tests\Verify-Repo.ps1
```

And extension unit tests (`tests/safety-templates.test.ts`):
```bash
# Inside WSL or Node/Bun environment
npx tsx --test tests/safety-templates.test.ts
```

## 3. No-Secrets Policy

- Never commit API keys, tokens, passwords, or private keys.
- Only Muse's SSH **public** key (`hatch`) is included in `scripts/03-wsl-pi-tmux-ssh.ps1`.
- `MOONSHOT_API_KEY` stays strictly in Windows User environment variables and is forwarded dynamically to WSL via `WSLENV=MOONSHOT_API_KEY`.
