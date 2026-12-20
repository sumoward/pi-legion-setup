# Prompt 13: Mistral 5 Nano/Flash API Tier Plan (Plan Only)

**Status: PLAN ONLY — not authorised for implementation, signup, or spend.**

No Mistral account has been created, no API key exists in this repo or environment, no money has been spent, and **no code path or provider config in this repository calls any Mistral cloud endpoint**. Live Lenovo Legion state and live runs of Prompts 8–12 are **unverified** from this repository/VM; Muse runs all live Legion verification steps.

---

## 1. Sequence Gate & Current Baseline

Prompt 13 is queued after Prompts 5, 6, 7 (Basalt trial), 8 (Basalt benchmark gate), and 9 (backend profile switch + fail-closed local-only mode). It does **not** authorise Prompt 10 (Strata) or any other prompt.

What is already merged on `main` vs. what still needs live Legion verification:

| Prompt | Repo state on `main` | Live Legion status |
|---|---|---|
| Prompt 8 — Basalt benchmark gate | Harness & gate merged (`benchmarks/basalt/`, [runbook](BASALT-BENCHMARK-RUNBOOK.md)) | Formal 10×3 + 100-tool run **unverified** (morning trial 2026-12-20 reported 2.64× & 20/20 tools in [Basalt default record](BASALT-DEFAULT-2026-12-20.md)) |
| Prompt 9 — Backend switch & Free Mode | `scripts/backend_profile.py` & fail-closed `wsl/pi_local.py` merged ([runbook](BACKEND-PROFILE-RUNBOOK.md)) | Live Windows switch & WSL bubblewrap smoke **unverified** |
| Prompt 10 — Strata trial | Opt-in pinned manifest `config/strata-trial.json` & `scripts/strata_trial.py` ([runbook](STRATA-TRIAL-RUNBOOK.md)) | Separate opt-in trial; not an automatic fallback |
| Prompt 11 — VRAM scheduler & observability | Modes A–E (`scripts/vram_scheduler.py`) & dashboard (`scripts/vram_observability.py`) ([runbook](VRAM-SCHEDULER-RUNBOOK.md)) | Live A–E switches **unverified** |
| Prompt 12 — Hardening & backup/restore | Pinned versions, `scripts/config_backup.py`, [supply-chain audit](SUPPLY-CHAIN.md), [hardening runbook](LEGION-HARDENING-RUNBOOK.md) | Live acceptance & backup rehearsal **unverified** |

Confirm live Prompt 8 and Prompt 9 verification on the **Lenovo Legion** (`gaming-1`, Windows + WSL2, RTX 5070 Ti 12 GiB VRAM / 64 GiB RAM — never the Omarchy Dell) before enabling any live Mistral calls.

---

## 2. Candidate Models & Hardware Reality

Preview facts checked 2026-12-18 (models released 2026-12-17). **Re-verify exact GA/preview model IDs, pricing, licence, and data-retention terms at implementation time before any live call.**

| Candidate | Architecture & context | Local footprint | Reference API price (per 1M tokens) | Local Legion viability (12 GiB VRAM / 64 GiB RAM) |
|---|---|---|---|---|
| **Mistral 5 Nano** | 95.2B total / 6.7B active MoE, 1M context | ~58.9 GiB official (~34.5 GiB GGUF `IQ2_M`) | `$0.105` input / `$0.30` output | **API only** — RAM-offload would crawl; revisit local only if formal Prompt 8 Basalt gate passes and expert-parking proves usable speed + tool-call integrity |
| **Mistral 5 Flash** | 422.1B total / 24.1B active MoE, 1M context | ~240.5 GiB official | `$0.21` input / `$0.60` output | **Out of scope locally** — API only |
| **Kimi K3.1 Pro** *(existing comparison)* | Cloud API | 0 GiB | `$2.00` input / `$10.00` output *(reference in Prompt 13 & `scripts/vram_observability.py`)* | Cloud API |

Relative to the `$2.00 / $10.00` Kimi K3.1 Pro baseline, Mistral 5 Nano and Flash are roughly 10–19× cheaper on input and 17–33× cheaper on output.

> **Pricing table reconciliation note:** The WSL, Windows, and Basalt model configs now match the `scripts/vram_observability.py` savings baseline of **$2.00 per 1M uncached input tokens and $10.00 per 1M output tokens**, as listed for standard `kimi-k3.1-pro` in [Kimi's public API pricing guide](https://www.kimi.ai/resources/kimi-k3-1-pro-pricing). The configs also use the listed $0.20 cache-read and $2.00 default (5-minute) cache-write rates per 1M tokens. Savings reports use the uncached baseline; ledger costs can reflect cache usage. Recheck vendor pricing before the Step 4 eval.

---

## 3. Planned Design (Not Implemented Yet)

### 3.1 Provider configuration (config-only, opt-in)
- Add a `mistral` provider block to Pi's OpenAI-compatible provider configs (`config/models.basalt.example.json`, `config/models.wsl.json`, `config/models.windows.json`) with:
  - Official HTTPS `baseUrl` and `"api": "openai-completions"`
  - `"apiKey": "$MISTRAL_API_KEY"` (environment variable name only, matching `"$MOONSHOT_API_KEY"` on `moonshot`)
  - Pinned model IDs for Mistral 5 Nano and Mistral 5 Flash (no floating aliases), default reasoning effort, context/max-token limits, and verified token + cached-input pricing
- **No provider becomes default** without Brian's explicit approval after the Step 3.4 eval.
- Leave `config/strata-trial.json`, `scripts/backend_profile.py`, and `scripts/vram_scheduler.py` local-only; Mistral consumes 0 GiB VRAM and does not alter local VRAM residency modes A–E.

### 3.2 Routing tiers & fail-closed local-only guarantee
Explicit cheapest-first tiers, visible in the active pane banner and Pi Swarm Monitor:

| Tier | Provider / models | Intended role | Cloud? | Allowed in Free Mode? |
|---|---|---|---|---|
| **Tier 0** *(default)* | Free local Qwen: `basalt/qwen4` (Mode B) or `ollama/qwen3.5:9b` / `ollama/qwen3.8:27b` (Modes A/C) | Everyday swarm execution (`$0.00`) | No | **Yes** |
| **Tier 1** *(opt-in)* | Mistral 5 Nano API | Routine worker tasks when local is insufficient and job authorises Tier 1 | Yes | **No (blocked)** |
| **Tier 2** *(opt-in)* | Mistral 5 Flash API | Harder worker / lead tasks when job authorises Tier 2 | Yes | **No (blocked)** |
| **Tier 3** *(opt-in)* | Moonshot Kimi K3.1 Pro | Hardest / architect tasks (as now) | Yes | **No (blocked)** |

**Local-only boundary rules (hard requirement):**
1. **`wsl/pi_local.py` (Prompt 9) stays strictly local-only and fail-closed.** Never add `mistral` to `PROFILES`, never widen its bubblewrap network namespace (`lo` only, `ENETUNREACH` external route proof) or Unix-socket loopback relay (`127.0.0.1:8080` / `11434` / `8081`), and never pass `MISTRAL_API_KEY` into the sandboxed child process.
2. **Legacy `/free` and `damage-control.ts` defence-in-depth:** `extensions/local-templates/free-mode.ts` and `extensions/local-templates/damage-control.ts` must continue blocking `mistral/*` alongside `moonshot/*` whenever Free Mode or `PI_BUDGET_CAP_USD=0` is active. (Because Pi 1.10.0 catches request-hook exceptions, hooks remain secondary guardrails; `wsl/pi_local.py` is the real network boundary. While touching these templates during implementation, also align `basalt` as a `$0` local provider so Basalt works cleanly under zero-budget checks while `mistral` stays classified as paid.)
3. **Dispatch scripts:** `wsl/pi-swarm.sh` and `wsl/pi-github-dispatch.sh` must `unset MISTRAL_API_KEY` whenever `PI_FREE_MODE=1` or `PI_BUDGET_CAP_USD=0`, matching `MOONSHOT_API_KEY`.
4. **No silent cloud fallback:** Every job declares its maximum authorised tier (default `tier0`). Any request to escalate above the job's authorised tier either stops and asks Brian or falls back to Tier 0 local, per job config. Every escalation is logged with timestamp, task ID, role/pane, from-tier, to-tier, reason, and cost.

### 3.3 Cost controls, caps & per-task accounting
- **Per-job cap:** Keep `PI_BUDGET_CAP_USD` (default `$0.50` in hybrid mode; `$0.00` in Free Mode) shared across panes via `.swarm/<task-id>.json`.
- **Daily spend cap (new):** Add `PI_DAILY_BUDGET_CAP_USD` tracked in a dated local ledger under `~/pi-logs/` (defaulting tiny at **`$1.00/day`** during trial; Brian sets the real cap).
- **Hard stop at cap:** Hitting either the per-job cap or the daily cap blocks further paid turns and falls back to Tier 0 local (or halts the task per job policy), never overspending silently. Because client-side Pi hooks are not a provider-side billing wall, **also set a hard spend limit in the Mistral console** before enabling any live key.
- **Accounting & observability:** Extend `~/pi-logs/cost-ledger.jsonl`, `.swarm/<task-id>.json`, `scripts/vram_observability.py`, and Pi Swarm Monitor to record:
  - Per-pane `input_tokens`, `cached_input_tokens` (where returned by the API), `output_tokens`, and USD cost (applying cached-input pricing when reported)
  - **Cost per completed task** (not just per-1M-token rates) and cost saved vs. Kimi

### 3.4 Evaluation before adoption (Pi Eval gate)
Before adopting either Mistral tier, run the same task set (extending the `benchmarks/basalt/` corpus and evaluators without altering local-only defaults) across four candidates:
1. Local Qwen (`basalt/qwen4` and/or `ollama/qwen3.5:9b`, `ollama/qwen3.8:27b`)
2. Mistral 5 Nano API
3. Mistral 5 Flash API
4. Kimi K3.1 Pro

**Metrics captured per candidate:** valid tool-call rate, silent argument corruption count, patch correctness, task completion rate, latency (TTFT and end-to-end), and **cost per successful task**.

**Per-tier adoption gate (Nano and Flash judged independently):**
- `>= 95%` valid tool calls
- `0` silent argument corruptions
- `0` patch regressions compared to the tier it would replace
- Cost per successful task strictly lower than the tier it would replace

Any tier that fails the gate stays opt-in/experimental or is dropped. Record the full comparison table and adopt/reject verdict with evidence either way.

### 3.5 Secret & key handling
- `MISTRAL_API_KEY` is stored strictly in Windows User environment variables (or Brian's secure vault) and forwarded into WSL memory only when needed via `WSLENV=MISTRAL_API_KEY` (same pattern as `MOONSHOT_API_KEY`).
- Never store the key on WSL disk, in git, in chat, in prompts, in logs, or in `scripts/config_backup.py` backups.
- Keep `.github/workflows/ci.yml` and `tests/Verify-Repo.ps1` scanning tracked files for leaked keys and literal `100.64/10` Tailscale CGNAT addresses (add Mistral key-prefix detection if Mistral uses a distinct prefix).
- Brian creates the account, configures console spend limits, and enters `MISTRAL_API_KEY` himself if/when approved.

### 3.6 Safety, privacy & data retention
- **Preview-model hygiene:** Pin exact model IDs; re-check pricing, licence, and Mistral's API data-retention / zero-data-retention / training opt-out policy at run time before sending any prompt.
- **Content boundary:** Send repository code within the job's authorised scope only. **Never** send private, family, or health material to the Mistral API.

---

## 4. Planned Acceptance & Rollback (When Authorised)

### Repo / CI verification (mocked API, zero live spend)
1. Provider config JSON/YAML validation passes CI with `"$MISTRAL_API_KEY"` placeholder only.
2. Unit tests with a mocked OpenAI-compatible HTTP server prove:
   - Tier routing selects the lowest authorised tier and refuses silent cloud escalation.
   - Free Mode (`wsl/pi_local.py`, `free-mode.ts`, `pi-github-dispatch.sh`) blocks Mistral cloud calls and strips `MISTRAL_API_KEY`.
   - Forced-cap tests enforce both per-job and daily (`$1.00/day` trial) caps and fall back to Tier 0 local without overspending.
   - Cost-per-task and cached-input accounting match mocked usage payloads.

### Live Legion verification (Muse + Brian, only after approval)
1. Capture a pre-change backup via `scripts/config_backup.py` ([hardening runbook](LEGION-HARDENING-RUNBOOK.md)).
2. Verify provider-side spend limit is active in the Mistral console.
3. Run the Pi Eval task set and save the Qwen vs. Nano vs. Flash vs. Kimi comparison table + adopt/reject verdict per tier (redacted, kept out of git unless explicitly approved).
4. Verify live cost-per-task reporting in `.swarm/<task-id>.json`, `~/pi-logs/cost-ledger.jsonl`, and Pi Swarm Monitor.

### Rollback
- Remove the `mistral` provider block from Pi configs (or restore the pre-change `scripts/config_backup.py` snapshot), unset `MISTRAL_API_KEY` in Windows User env, and re-run `python3 wsl/pi_local.py basalt --smoke` (or `ollama --smoke`). Local and Kimi paths remain untouched.

---

## 5. Decisions & Approvals Required from Brian Before Building

Nothing in Section 3 or Section 4 will be implemented, signed up for, or spent until Brian explicitly decides and approves:

1. **Build approval (repo-only vs. stay parked):** Whether to authorise implementing the repo side (config templates, tier routing, daily cap, mocked-API tests — `$0` spend) or keep Prompt 13 as plan-only for now.
2. **Sequence gate sign-off:** Whether live Legion verification of Prompt 8 (formal Basalt benchmark) and Prompt 9 (fail-closed `wsl/pi_local.py` Free Mode) must be completed by Muse first, or if the 2026-12-20 Basalt trial is sufficient to begin repo-side implementation.
3. **Mistral account, terms & key:** Explicit approval (and Brian's self-service action) to create a Mistral account, confirm Mistral's API data-retention / training opt-out terms, set a provider-side spend limit, and store `MISTRAL_API_KEY` in Windows User env.
4. **Spend caps & eval budget:** Exact per-job cap (default `$0.50`), daily spend cap (trial suggestion: `$1.00/day`), and maximum one-off budget authorised for the Step 3.4 live eval run.
5. **Cap/tier-ceiling behaviour:** When a task hits its authorised tier ceiling or spend cap, whether to **fall back to Tier 0 local** automatically or **stop and ask** Brian.
6. **Post-eval adoption:** Separate explicit approval after reviewing the live Qwen vs. Nano vs. Flash vs. Kimi eval table before making either Mistral tier active or default for any swarm role.
