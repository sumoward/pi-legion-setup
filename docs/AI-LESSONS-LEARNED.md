# AI Lessons Learned While Building Pi Legion

Practical lessons captured from designing, debugging, and running a self-owned multi-agent coding swarm (`Windows 11 + WSL2 Ubuntu + tmux + single Windows Ollama + Kimi failover + Pi Swarm Voice`) on a single Lenovo Legion Pro 7 (`RTX 5070 Ti 12 GB VRAM`, `64 GB RAM`).

---

## 1. Orchestration & Multi-Agent Behavior

### Lead Agents Hoard Work Unless Forced to Delegate ("Lead Solo" Failure Mode)
- **What happened**: Early swarm runs sent a high-level spec to `lead`, expecting it to split work across `worker1` and `worker2`. Instead, `lead` quietly implemented everything itself while `worker1` and `worker2` sat idle at `0.0%` context.
- **What fixed it**:
  - Built explicit **Swarm Task Mode** (`job-init`, `delegate`, `job-done` in `wsl/pi-swarm.sh`) with a strict `MUST-DELEGATE` prompt contract and Option B role-clause fan-out in Pi Swarm Voice (`"Lead, ... Worker one, ... Worker two, ... Shell, ..."`).
  - Added a 5-second-glance **`LEAD SOLO — NOT SPREAD`** amber warning banner (plus one-time spoken alert) whenever `lead` is active while both workers remain idle at `0.0%`.

### Never Route Agents Using Mutable Terminal Titles or Pane Indices
- **What happened**: Pi rewrites terminal titles via OSC sequences, and tmux pane indices can shift or swap (`worker2=wall.1`, `worker1=wall.2`), silently misrouting prompts to the wrong agent.
- **What fixed it**:
  - Pinned immutable tmux user options (`@pi_role = lead | worker1 | worker2 | shell | ops`) via `~/pi-swarm.sh tag-panes`.
  - Locked `allow-rename off` and `automatic-rename off` in `config/tmux.conf` and rendered `@pi_role` directly in the pane border header.

### Stale Observability Is Worse Than No Observability ("False BUSY" Traps)
- **What happened**: Snapshot-based wall monitoring kept displaying `BUSY` on an old capture whenever polling failed or paused, creating a false sense of progress.
- **What fixed it**:
  - Tracked both **Snapshot Age** and **Last Output Change** age per pane.
  - Added a prominent red **`CAPTURE STALE`** banner whenever capture age exceeds `max(120s, 2 × refresh)` — **never** showing `BUSY` on stale data.
  - Added automatic poll pause during in-flight dispatches, exponential backoff (`2x / 4x / 8x`) on poll errors, and a stale-dispatch reaper (>5 minutes).

---

## 2. Models, Cost & Local GPU Physics

### VRAM Physics Dictate Swarm Topology (12 GB Discipline)
- **What happened**: Running `qwen3.8:27b` (~17 GB, spilling to RAM) concurrently with `qwen3.5:9b` (~6.6 GB) on a 12 GB GPU caused severe swap thrashing. Running a second Ollama inside WSL2 would also duplicate 17+ GB of weights and split VRAM.
- **What fixed it**:
  - **One Windows Ollama** (`http://localhost:11434`, `OLLAMA_KEEP_ALIVE=30m`) shared into WSL2 over Windows 11 mirrored networking (`config/wslconfig.example`).
  - Parallel Free Mode workers share a single warm `ollama/qwen3.5:9b` (~6.1 GB VRAM), leaving `qwen3.8:27b` for sequential heavy reasoning or fallback.

### Cloud Inference Fails in Bursts — Make Zero-Cost Local Fallback First-Class
- **What happened**: Cloud endpoints hit transient timeouts (`UND_ERR_BODY_TIMEOUT`), HTTP `429` rate limits, or quota walls mid-task.
- **What fixed it**:
  - Configured `fallback/builder` (`moonshot/kimi-k3.1-pro -> ollama/qwen3.8:27b -> ollama/qwen3.5:9b`) with a 30-minute cooldown on errors.
  - Built a self-authored, zero-dependency **`free-mode.ts`** (`/free` -> `fallback/free`) that hard-blocks cloud providers across `model_select`, `before_agent_start`, and `before_provider_request`, verified end-to-end with parallel swarm runs at **`$0.0000`**.
  - Added a hard `$0.50`/task budget cap in `damage-control.ts` so hybrid runs cannot silently burn credits.

---

## 3. Git Safety & Human-in-the-Loop Autonomy

### Parallel Agents Need Real Git Worktrees, Disjoint Scopes, and a Human Merge Gate
- **What happened**: Letting multiple agents touch the same working tree causes file stomping; running git on `/mnt/c` across the WSL/Windows boundary is slow and flaky.
- **What fixed it**:
  - Enforced WSL ext4 paths (`~/code/`), rejecting `/mnt/c`.
  - Automated atomic pre-dispatch checkpoint tags (`checkpoint/<task-id>-<timestamp>`) and isolated git worktrees (`pi/<task-id>-worker1`, `pi/<task-id>-worker2`) with disjoint responsibilities (e.g., `worker1` builds code + tests, `worker2` reviews diff + writes docs).
  - Kept `main` strictly read-only (`merge_approved=false` in `.swarm/<task>.json`; agents never auto-merge or auto-push).

---

## 4. Windows + WSL2 + AI-Generated Script Pitfalls

### Cross-OS Encoding & Shell Quoting Will Bite Silently
- **What happened**:
  - Windows PowerShell 5.1 writes UTF-8 **with BOM** by default, breaking JSON configs (`models.json`) and WSL bash shebangs.
  - CRLF line endings broke WSL shell scripts.
  - Double-quoted PowerShell here-strings accidentally expanded bash `$` variables, StrictMode tripped on single-element array `.Count`, and a quoting bug even created a literal mangled `C:\Users\sumow` directory inside the repo.
- **What fixed it**:
  - Centralized `Write-Utf8NoBom` in `scripts/lib/Common.ps1` and LF-only deployment with `bash -n` checks in `scripts/04-tmux-launcher.ps1`.
  - Built an automated verification gate (`tests/Verify-Repo.ps1` + `tests/safety-templates.test.ts`) checking PowerShell 5.1 AST syntax, JSON validity + no-BOM, Bash LF + no-BOM, secret scanning, and extension unit tests on every change.

### Audit-First Security Beats Blind Extension Installs
- **What happened**: Third-party agent extensions have full shell/tool access, and copying API keys into WSL config files risks leaking secrets into commits or logs.
- **What fixed it**:
  - Adopted a strict audit-first policy (`SAFETY-EXTENSIONS.md` + `scripts/audit-extension.ps1` quarantine scanner with git hooks disabled).
  - Kept `MOONSHOT_API_KEY` only in the Windows User environment, forwarded dynamically via `WSLENV` — zero secrets on disk in WSL or in git.

### Idempotent, Non-Admin Recovery Beats Fragile One-Shot Setup
- **What happened**: Early check scripts mixed side effects (`winget install`) into diagnostics, and reboots risked leaving stale tmux panes or duplicate sessions.
- **What fixed it**:
  - Made `01-check.ps1` 100% read-only and `RUN-ALL.bat` idempotent with UAC only when Ubuntu is missing.
  - Built a non-admin logon task (`PiLegionAutostart`) verified back-to-back with zero duplicate panes, paired with plain-text `docs/REBOOT-RECOVERY-CHECKLIST.txt` and `docs/PI-SWARM-HANDOVER.txt`.

### Sandboxed UIs Need OS-Level Voice Fallbacks
- **What happened**: Sandboxed MCP app iframes can block the browser Web Speech API microphone.
- **What fixed it**: Treated Windows native **`Win+H`** voice typing as a first-class input path alongside the Pi Swarm Voice UI rather than relying solely on browser mic permissions.
