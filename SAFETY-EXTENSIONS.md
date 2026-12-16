# Safety & Extensions — Audit-First Policy

> **Rule #1**: Pi runs with full local filesystem & shell access by default ("YOLO mode").
> **Never run Pi unattended without Damage Control + git worktree isolation + human approval gates.**
> **Rule #2**: **NEVER install unreviewed third-party Pi extensions.** Extensions execute arbitrary TypeScript/Node code inside Pi with full access to your user account.

---

## 1. Phase 1 Mandatory Safety Trio (Install First, Audit First)

Before enabling any unattended or swarm workflow, review and enable these three extensions in order:

1. **Damage Control** (`extensions/local-templates/damage-control.ts` + `config/damage-control-rules.yaml`)
   - Intercepts `bash`, `write`, and `edit` tool calls before execution.
   - Blocks destructive shell patterns (`rm -rf`, `git push --force`, `git push origin main/master`, `git reset --hard`, `curl | bash`, `wsl --unregister`, disk/registry wipes).
   - Blocks reading or writing secret files (`.env`, `auth.json`, `~/.ssh/id_*`, `*.pem`, `*.key`) and writes outside the active repo/worktree.
   - Blocks unapproved external side effects (`gh pr merge`, `npm publish`, `git push` to protected branches).
2. **Purpose Gate** (`extensions/local-templates/purpose-gate.ts`)
   - Requires a declared session purpose on startup (or reads `PI_PURPOSE` from the swarm launcher).
   - Pins the purpose in a persistent header/footer widget and appends it to the system prompt so parallel tmux agents never drift off-task.
3. **Tilldone** (`extensions/local-templates/tilldone.ts`)
   - Blocks file-editing/bash tool calls until a concrete task checklist exists.
   - Tracks `pending -> in_progress -> done` states and requires human confirmation before clearing or replacing the task list.
   - Critical for local `qwen3.5:9b` / `qwen3.8:27b` reliability: deterministic hook enforcement compensates for smaller models.

> **Status right now**: Zero third-party extensions have been installed into `~/.pi`. Self-authored, zero-dependency reference templates are staged in `extensions/local-templates/` for Brian to inspect before enabling.

---

## 2. Third-Party Extension Shortlist (Audit Status)

| Candidate | Category | What it offers | Status | Audit Focus |
|---|---|---|---|---|
| `disler/pi-vs-claude-code` | Safety & Workflow | Reference Purpose Gate, Tilldone, Damage Control, Cross-Agent loader, `pi-pi` meta-agent | **NOT INSTALLED** (Pending audit) | Inspect all `.ts` files, check Bun/Node APIs, pin commit SHA |
| `@aliou/pi-guardrails` / `@oisin-ee/pi-guardrails` | Safety | Tool/bash guardrails | **NOT INSTALLED** | Compare against our `damage-control.ts` + YAML rules |
| `aldoborrero/pi-agent-kit` | Workflow / Voice | Subagents, voice, workflows | **NOT INSTALLED** | Check network calls, audio binaries, dependencies |
| `alexoberneyer/pi-extensions` | Swarm / Ops | tmux agent dashboard, supervisor, voice | **NOT INSTALLED** | Compare against our `wsl/pi-swarm.sh` + `supervisor/pi-supervisor.sh` |
| `privateer-speak` | Voice | `/talk` input, `/speak` TTS | **NOT INSTALLED** | Verify local-only audio (no cloud upload without consent) |
| `pi-subagents` / `pi-dynamic-workflows` | Orchestration | Subagent widget & pipelines | **NOT INSTALLED** | Phase 2 after P1 safety trio is verified |
| `pi-auto-compact` / `pi-rtk-optimizer` | Context | Context compaction & token reduction | **NOT INSTALLED** | Phase 2; verify it does not drop safety rules from context |

---

## 3. Mandatory Audit Protocol (Before Enabling Any Extension)

Use `scripts\audit-extension.ps1` to inspect any third-party repo safely without executing it:

```powershell
# Example: clone into gitignored quarantine/ and run static risk scan
.\scripts\audit-extension.ps1 -RepoUrl "https://github.com/disler/pi-vs-claude-code"
```

Manual checklist before copying into `~/.pi/agent/extensions/`:
1. **No `postinstall` scripts** in `package.json` that execute shell commands or download binaries.
2. **Zero unexpected network calls** (`fetch`, `http`, `https`, `axios`, `curl`, `wget`, WebSockets).
3. **Zero secret harvesting** (no reading `~/.ssh`, `~/.aws`, `~/.pi/agent/auth.json`, `.env`, or dumping `process.env`).
4. **Zero `eval` / `new Function` / obfuscated/minified code**.
5. **Pin exact version or git commit SHA** in a lockfile/changelog so upstream updates cannot silently alter behavior.
6. **Test in a disposable git worktree** on a dummy repo before using on real projects.

---

## 4. Human Approval Gates (Non-Negotiable)

Even with all safety extensions enabled, Pi agents **propose** and **Brian (or designated chat layer + Brian) approves**:
- `git merge` / `gh pr merge`
- `npm publish` / package releases / deployments
- Sending emails, messages, or external API mutations
- Any financial spend or paid API subscription
- Deleting repositories, branches, or WSL distributions
