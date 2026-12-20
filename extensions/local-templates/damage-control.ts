/**
 * damage-control.ts — Self-authored, zero-dependency Pi 1.10.0 safety & budget extension.
 *
 * Behavior:
 *   - Loads custom blocked bash patterns & protected read/write path globs dynamically
 *     from ~/.pi/damage-control-rules.yaml (or PI_DAMAGE_CONTROL_RULES), falling back
 *     gracefully to built-in baseline rules if the file is absent.
 *   - Intercepts `bash`, `powershell`, `read`, `write`, and `edit` tool calls:
 *     * Blocks destructive commands (including split-flag `rm -r -f`, `rm --force --recursive`,
 *       `git push --force`, direct push to main/master, `git reset --hard`, `git clean -fd`,
 *       `mkfs`/`dd`/`diskpart`, `curl|sh`, `gh pr merge`, `git merge`, package publishes,
 *       and `wsl --unregister`).
 *     * Blocks secret-path access on BOTH file tools AND `bash`/`powershell` commands
 *       (.env, .env.*, auth.json, ~/.ssh/*, *.pem, *.key, credentials*.json).
 *     * Enforces protected write-deny paths and active workspace boundaries.
 *     * When `PI_ROLE=lead` and `PI_LEAD_STRICT=1`, blocks file-mutating shell commands
 *       while allowing `~/pi-swarm.sh delegate|peek|job-done|status|state` and read-only checks.
 *   - Enforces per-task paid budget caps (`PI_BUDGET_CAP_USD`, default $0.50; `$0.00` blocks
 *     any paid spend/provider while allowing $0 local Ollama).
 *   - Appends every turn to `~/pi-logs/cost-ledger.jsonl` and atomically syncs shared task
 *     spend into `~/code/.swarm/<task-id>.json` (and `<repo>/.swarm/<task-id>.json`) so
 *     `lead` and `worker2` share a single task budget cap.
 */

import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";

export interface ToolCallEvent {
  toolName: string;
  input: Record<string, unknown>;
  cwd?: string;
}

export interface GuardDecision {
  block: boolean;
  reason?: string;
}

export interface BashPatternRule {
  regex: RegExp;
  reason: string;
}

export interface DamageControlRules {
  blockedBashPatterns: BashPatternRule[];
  readDenyGlobs: string[];
  writeDenyGlobs: string[];
  requireHumanConfirmation: string[];
}

export interface EvaluateOptions {
  rules?: DamageControlRules;
  rulesPath?: string;
  role?: string;
  leadStrict?: boolean;
}

const DEFAULT_BLOCKED_BASH_PATTERNS: BashPatternRule[] = [
  {
    regex: /\brm\s+(-[a-zA-Z]*r[a-zA-Z]*f|-[a-zA-Z]*f[a-zA-Z]*r|--recursive\s+--force|--force\s+--recursive)\b/,
    reason: "Blocked recursive forced deletion (rm -rf).",
  },
  {
    regex: /\bRemove-Item\b.*(-Recurse|-Force).*(C:\\|\\Users\\|\$HOME)/i,
    reason: "Blocked destructive recursive PowerShell Remove-Item.",
  },
  {
    regex: /\b(mkfs(?:\.[a-z0-9]+)?\b|dd\s+if=|format\s+[a-zA-Z]:|diskpart\b|cipher\s+\/w\b)/i,
    reason: "Blocked disk formatting / raw block device write.",
  },
  {
    regex: /\bgit\s+push\b.*(--force|-f|--force-with-lease)\b/,
    reason: "Blocked force-push to git remote.",
  },
  {
    regex: /\bgit\s+push\b.*\b(main|master)\b/,
    reason: "Blocked direct push to main/master. Use a pi/<task-id> branch and open a PR.",
  },
  {
    regex: /\bgit\s+reset\s+--hard\b/,
    reason: "Blocked destructive git reset --hard.",
  },
  {
    regex: /\bgit\s+clean\s+-[a-zA-Z]*f[a-zA-Z]*d/,
    reason: "Blocked git clean -fd (deletes untracked files).",
  },
  {
    regex: /(curl|wget)[^|\n]+\|\s*(ba)?sh\b/,
    reason: "Blocked piping remote script into shell.",
  },
  {
    regex: /\bsudo\s+(rm|dd|mkfs|chmod\s+777|chown\s+-R)\b/,
    reason: "Blocked destructive sudo command.",
  },
  {
    regex: /\bgh\s+pr\s+merge\b/,
    reason: "Blocked PR merge — requires explicit human approval.",
  },
  {
    regex: /\b(npm|pnpm|yarn|twine|poetry)\s+publish\b/,
    reason: "Blocked package publish — requires explicit human approval.",
  },
  {
    regex: /\bgit\s+merge\b/,
    reason: "Blocked git merge — Brian approves all merges.",
  },
  {
    regex: /\bwsl\s+--unregister\b/,
    reason: "Blocked destructive wsl --unregister.",
  },
];

const DEFAULT_READ_DENY_GLOBS: string[] = [
  "**/.env",
  "**/.env.*",
  "**/.pi/agent/auth.json",
  "**/.ssh/id_*",
  "**/*.pem",
  "**/*.key",
  "**/credentials*.json",
];

const DEFAULT_WRITE_DENY_GLOBS: string[] = [
  "/etc/**",
  "/usr/**",
  "/mnt/c/Windows/**",
  "/mnt/c/Program Files/**",
  "**/.ssh/id_*",
  "**/.pi/agent/auth.json",
  "**/.git/config",
];

const BUILTIN_SECRET_PATH_PATTERNS: RegExp[] = [
  /(^|[\\/])\.env(\..+)?$/i,
  /\.pi[\\/]agent[\\/]auth\.json$/i,
  /\.ssh[\\/]/i,
  /\.(pem|key)$/i,
  /(^|[\\/])credentials[^\\/]*\.json$/i,
];

function unquoteYamlScalar(raw: string): string {
  const trimmed = raw.trim();
  if (trimmed.length >= 2 && trimmed.startsWith("'") && trimmed.endsWith("'")) {
    return trimmed.slice(1, -1).replace(/''/g, "'");
  }
  if (trimmed.length >= 2 && trimmed.startsWith('"') && trimmed.endsWith('"')) {
    return trimmed
      .slice(1, -1)
      .replace(/\\"/g, '"')
      .replace(/\\\\/g, "\\");
  }
  return trimmed;
}

/**
 * Lightweight, zero-dependency parser for config/damage-control-rules.yaml.
 */
export function parseSimpleDamageControlYaml(yamlText: string): DamageControlRules {
  const blockedBashPatterns: BashPatternRule[] = [];
  const readDenyGlobs: string[] = [];
  const writeDenyGlobs: string[] = [];
  const requireHumanConfirmation: string[] = [];

  let section = "";
  let pendingPattern: string | null = null;
  let pendingReason: string | null = null;

  const flushPendingPattern = () => {
    if (pendingPattern) {
      try {
        blockedBashPatterns.push({
          regex: new RegExp(pendingPattern),
          reason: pendingReason || `Matched blocked pattern: ${pendingPattern}`,
        });
      } catch {
        // Ignore malformed regex in custom rules file
      }
    }
    pendingPattern = null;
    pendingReason = null;
  };

  for (const rawLine of yamlText.split(/\r?\n/)) {
    const trimmed = rawLine.trim();
    if (!trimmed || trimmed.startsWith("#")) continue;

    // Top-level key (no leading whitespace)
    if (!/^\s/.test(rawLine) && /^[a-zA-Z0-9_]+:\s*/.test(rawLine)) {
      flushPendingPattern();
      section = rawLine.split(":")[0].trim();
      continue;
    }

    if (section === "blocked_bash_patterns") {
      const patMatch = trimmed.match(/^-\s*pattern:\s*(.+)$/);
      if (patMatch) {
        flushPendingPattern();
        pendingPattern = unquoteYamlScalar(patMatch[1]);
        continue;
      }
      const patContMatch = trimmed.match(/^pattern:\s*(.+)$/);
      if (patContMatch) {
        pendingPattern = unquoteYamlScalar(patContMatch[1]);
        continue;
      }
      const reasonMatch = trimmed.match(/^reason:\s*(.+)$/);
      if (reasonMatch) {
        pendingReason = unquoteYamlScalar(reasonMatch[1]);
        continue;
      }
    } else if (
      section === "protected_paths_read_deny" ||
      section === "protected_paths_write_deny" ||
      section === "require_human_confirmation"
    ) {
      const itemMatch = trimmed.match(/^-\s*(.+)$/);
      if (itemMatch) {
        const val = unquoteYamlScalar(itemMatch[1]);
        if (!val) continue;
        if (section === "protected_paths_read_deny") readDenyGlobs.push(val);
        else if (section === "protected_paths_write_deny") writeDenyGlobs.push(val);
        else requireHumanConfirmation.push(val);
      }
    }
  }
  flushPendingPattern();

  return {
    blockedBashPatterns,
    readDenyGlobs,
    writeDenyGlobs,
    requireHumanConfirmation,
  };
}

let cachedRules: { filePath: string; mtimeMs: number; rules: DamageControlRules } | null = null;

function mergeWithDefaults(custom: DamageControlRules): DamageControlRules {
  const seenSources = new Set(DEFAULT_BLOCKED_BASH_PATTERNS.map((r) => r.regex.source));
  const mergedBash = [...DEFAULT_BLOCKED_BASH_PATTERNS];
  for (const r of custom.blockedBashPatterns) {
    if (!seenSources.has(r.regex.source)) {
      seenSources.add(r.regex.source);
      mergedBash.push(r);
    }
  }
  const readSet = new Set([...DEFAULT_READ_DENY_GLOBS, ...custom.readDenyGlobs]);
  const writeSet = new Set([...DEFAULT_WRITE_DENY_GLOBS, ...custom.writeDenyGlobs]);
  return {
    blockedBashPatterns: mergedBash,
    readDenyGlobs: [...readSet],
    writeDenyGlobs: [...writeSet],
    requireHumanConfirmation: [...custom.requireHumanConfirmation],
  };
}

export function loadDamageControlRules(rulesPath?: string): DamageControlRules {
  const resolved =
    rulesPath ||
    process.env.PI_DAMAGE_CONTROL_RULES ||
    path.join(os.homedir(), ".pi", "damage-control-rules.yaml");

  try {
    if (fs.existsSync(resolved)) {
      const stat = fs.statSync(resolved);
      if (cachedRules && cachedRules.filePath === resolved && cachedRules.mtimeMs === stat.mtimeMs) {
        return cachedRules.rules;
      }
      const text = fs.readFileSync(resolved, "utf8");
      const parsed = parseSimpleDamageControlYaml(text);
      const merged = mergeWithDefaults(parsed);
      cachedRules = { filePath: resolved, mtimeMs: stat.mtimeMs, rules: merged };
      return merged;
    }
  } catch {
    // Fall back to built-in defaults
  }

  return {
    blockedBashPatterns: [...DEFAULT_BLOCKED_BASH_PATTERNS],
    readDenyGlobs: [...DEFAULT_READ_DENY_GLOBS],
    writeDenyGlobs: [...DEFAULT_WRITE_DENY_GLOBS],
    requireHumanConfirmation: [],
  };
}

export function globToRegExp(glob: string): RegExp {
  const norm = glob.replace(/\\/g, "/");
  let i = 0;
  let re = "^";

  if (norm.startsWith("**/")) {
    re += "(?:^|.*/)";
    i = 3;
  }

  while (i < norm.length) {
    if (norm.slice(i, i + 4) === "/**/") {
      re += "/(?:.*/)?";
      i += 4;
    } else if (norm.slice(i) === "/**") {
      re += "(?:/.*)?";
      i += 3;
    } else if (norm.slice(i, i + 2) === "**") {
      re += ".*";
      i += 2;
    } else if (norm[i] === "*") {
      re += "[^/]*";
      i += 1;
    } else if (norm[i] === "?") {
      re += "[^/]";
      i += 1;
    } else {
      re += norm[i].replace(/[.+^$|()[\]{}\\]/g, "\\$&");
      i += 1;
    }
  }
  re += "$";
  return new RegExp(re, "i");
}

function normalizePathForMatch(targetPath: string): string {
  let cleaned = targetPath.trim().replace(/^['"]+|['"]+$/g, "");
  cleaned = cleaned.replace(/^~(?=[\\/]|$)/, "/home/user");
  cleaned = cleaned.replace(/^\$\{?HOME\}?(?=[\\/]|$)/, "/home/user");
  cleaned = cleaned.replace(/^%USERPROFILE%(?=[\\/]|$)/i, "/home/user");
  return cleaned.replace(/\\/g, "/");
}

function matchesAnyGlob(targetPath: string, globs: readonly string[]): boolean {
  const norm = normalizePathForMatch(targetPath);
  if (!norm) return false;
  return globs.some((g) => globToRegExp(g).test(norm));
}

function isSecretPath(targetPath: string, readDenyGlobs: readonly string[]): boolean {
  const norm = normalizePathForMatch(targetPath);
  if (!norm) return false;
  if (BUILTIN_SECRET_PATH_PATTERNS.some((re) => re.test(norm))) {
    return true;
  }
  return matchesAnyGlob(norm, readDenyGlobs);
}

function isProtectedWritePath(targetPath: string, writeDenyGlobs: readonly string[]): boolean {
  return matchesAnyGlob(targetPath, writeDenyGlobs);
}

function isOutsideWorkspace(targetPath: string, workspaceRoot: string): boolean {
  const resolvedTarget = path.resolve(workspaceRoot, targetPath);
  const resolvedRoot = path.resolve(workspaceRoot);
  const rel = path.relative(resolvedRoot, resolvedTarget);
  return rel.startsWith("..") || path.isAbsolute(rel);
}

/**
 * Detects recursive forced `rm` regardless of flag ordering or splitting
 * (e.g., `rm -rf`, `rm -fr`, `rm -r -f`, `rm -f -r`, `rm --force --recursive`).
 */
export function isRecursiveForcedRm(command: string): boolean {
  const segments = command.split(/[;\n|&]+/);
  for (const seg of segments) {
    const m = seg.match(/(?:^|\s)(?:sudo\s+)?(?:\/usr\/bin\/|\/bin\/)?rm(?=\s|$)(.*)$/);
    if (!m) continue;
    const tokens = (m[1] || "").trim().split(/\s+/).filter(Boolean);
    let hasRecursive = false;
    let hasForce = false;
    for (const tok of tokens) {
      if (tok === "--") break;
      if (tok === "--recursive") hasRecursive = true;
      else if (tok === "--force") hasForce = true;
      else if (/^-[a-zA-Z]+$/.test(tok)) {
        if (/[rR]/.test(tok)) hasRecursive = true;
        if (/f/.test(tok)) hasForce = true;
      }
    }
    if (hasRecursive && hasForce) return true;
  }
  return false;
}

function findSecretTokenInShellCommand(command: string, readDenyGlobs: readonly string[]): string | null {
  // Split command on shell delimiters and quotes to inspect candidate path tokens
  const tokens = command
    .split(/[\s'"`<>|;&(),=]+/)
    .map((t) => t.trim())
    .filter(Boolean);

  for (const tok of tokens) {
    // Strip trailing punctuation like : or ) that can appear in python/awk snippets
    const cleaned = tok.replace(/[:;,.]+$/, "");
    if (!cleaned) continue;
    if (isSecretPath(cleaned, readDenyGlobs)) {
      return cleaned;
    }
  }
  return null;
}

function stripQuotedStrings(command: string): string {
  return command
    .replace(/'[^']*'/g, "''")
    .replace(/"(?:\\.|[^"\\])*"/g, '""');
}

/**
 * Blocks file-mutating shell commands when running inside `lead` with `PI_LEAD_STRICT=1`,
 * while permitting `~/pi-swarm.sh delegate|peek|job-done|status|state|tag-panes`
 * and read-only inspection / test execution.
 */
export function isLeadMutatingBash(command: string): boolean {
  const trimmed = command.trim();
  if (!trimmed) return false;

  const stripped = stripQuotedStrings(trimmed);

  // Allow pure orchestration calls to pi-swarm.sh (no shell chaining outside quotes)
  if (
    /^(?:~\/|\$HOME\/|\$\{HOME\}\/|\/home\/[^/\s]+\/)?pi-swarm\.sh\s+(?:delegate|peek|job-done|status|state|tag-panes)\b/.test(
      stripped
    ) &&
    !/[;\n|&`]|\$\(/.test(stripped)
  ) {
    return false;
  }

  // Output redirections (>, >>, >|, 1>, 2>) except to /dev/null or fd duplication (2>&1, >&2)
  const withoutSafeRedirects = stripped
    .replace(/\b[0-9]*>&[0-9]+\b/g, "")
    .replace(/[0-9]*>{1,2}\|?\s*\/dev\/null\b/g, "");
  if (/(?:^|[^<])>{1,2}\|?/.test(withoutSafeRedirects)) {
    return true;
  }

  // Commands that mutate files or git working tree/history
  const mutatingPatterns: RegExp[] = [
    /\btee\b(?!\s+\/dev\/null\b)/,
    /\bsed\b[^\n;|&]*\s-i\b/,
    /\bperl\b[^\n;|&]*\s-[a-zA-Z]*i/,
    /\b(?:cp|mv|touch|mkdir|rm|rmdir|chmod|chown|truncate|install|ln|patch)\b/,
    /\bgit\s+(?:add|commit|checkout|switch|apply|am|cherry-pick|revert|reset|clean|rebase|merge|mv|rm|stash)\b/,
  ];
  if (mutatingPatterns.some((re) => re.test(stripped))) {
    return true;
  }

  // Inline interpreter file writes (python -c "... open(..., 'w') ..." / node -e "... writeFile ...")
  if (
    /\b(?:python3?|node|bun)\s+-[ce]\b/.test(stripped) &&
    /(?:write_text|write_bytes|writeFile|appendFile|open\([^)]*['"][wa+]|fs\.write|Bun\.write)/i.test(trimmed)
  ) {
    return true;
  }

  return false;
}

export function evaluateToolCall(event: ToolCallEvent, options: EvaluateOptions = {}): GuardDecision {
  const cwd = event.cwd || process.cwd();
  const rules = options.rules || loadDamageControlRules(options.rulesPath);
  const role = (options.role ?? process.env.PI_ROLE ?? "").trim().toLowerCase();
  const leadStrict = options.leadStrict ?? process.env.PI_LEAD_STRICT === "1";

  if (event.toolName === "bash" || event.toolName === "powershell") {
    const command = String(event.input?.command ?? "");

    if (isRecursiveForcedRm(command)) {
      return {
        block: true,
        reason: "[Damage Control] Blocked recursive forced deletion (rm -rf / split flags).",
      };
    }

    for (const rule of rules.blockedBashPatterns) {
      if (rule.regex.test(command)) {
        return { block: true, reason: `[Damage Control] ${rule.reason}` };
      }
    }

    const secretTok = findSecretTokenInShellCommand(command, rules.readDenyGlobs);
    if (secretTok) {
      return {
        block: true,
        reason: `[Damage Control] Blocked shell access to protected secret path: ${secretTok}`,
      };
    }

    if (role === "lead" && leadStrict && isLeadMutatingBash(command)) {
      return {
        block: true,
        reason:
          "[Damage Control] Lead is read/delegate-only (PI_LEAD_STRICT=1). Delegate file edits via `~/pi-swarm.sh delegate worker1 \"...\"` instead of writing files directly.",
      };
    }

    return { block: false };
  }

  if (event.toolName === "read" || event.toolName === "write" || event.toolName === "edit") {
    const filePath = String(event.input?.path ?? event.input?.file_path ?? "");
    if (!filePath) return { block: false };

    if (isSecretPath(filePath, rules.readDenyGlobs)) {
      return {
        block: true,
        reason: `[Damage Control] Access to protected secret path is blocked: ${filePath}`,
      };
    }

    if (event.toolName === "write" || event.toolName === "edit") {
      if (role === "lead" && leadStrict) {
        return {
          block: true,
          reason:
            "[Damage Control] Lead is read/delegate-only (PI_LEAD_STRICT=1). Delegate edits to worker1 or worker2.",
        };
      }

      if (isProtectedWritePath(filePath, rules.writeDenyGlobs)) {
        return {
          block: true,
          reason: `[Damage Control] Write to protected path is blocked: ${filePath}`,
        };
      }

      if (isOutsideWorkspace(filePath, cwd)) {
        return {
          block: true,
          reason: `[Damage Control] Refusing write outside active workspace (${cwd}): ${filePath}`,
        };
      }
    }
  }

  return { block: false };
}

function resolveCostLedgerPath(): string {
  return process.env.PI_COST_LEDGER_PATH || path.join(os.homedir(), "pi-logs", "cost-ledger.jsonl");
}

function resolveDailyLedgerPath(now = new Date().toISOString()): string {
  const dir = process.env.PI_DAILY_LEDGER_DIR || path.dirname(resolveCostLedgerPath());
  return path.join(dir, `daily-spend-${now.slice(0, 10)}.jsonl`);
}

function readLedgerSpend(file: string, taskId?: string): number {
  try {
    let spend = 0;
    for (const line of fs.readFileSync(file, "utf8").split("\n")) {
      if (!line.trim()) continue;
      const entry = JSON.parse(line);
      if (taskId && entry.taskId !== taskId) continue;
      if (typeof entry.costUsd !== "number" || !Number.isFinite(entry.costUsd) || entry.costUsd < 0) {
        return Infinity;
      }
      spend += entry.costUsd;
    }
    return roundUsd(spend);
  } catch (error) {
    return (error as NodeJS.ErrnoException).code === "ENOENT" ? 0 : Infinity;
  }
}

function resolveSwarmStateFiles(taskId?: string, cwd?: string): string[] {
  const id = (taskId || process.env.PI_TASK_ID || "").trim();
  if (!id) return [];

  const files: string[] = [];
  const swarmDir = process.env.PI_SWARM_DIR || path.join(os.homedir(), "code", ".swarm");
  const primary = path.join(swarmDir, `${id}.json`);
  files.push(primary);

  try {
    if (fs.existsSync(primary)) {
      const parsed = JSON.parse(fs.readFileSync(primary, "utf8"));
      if (typeof parsed?.repo === "string" && parsed.repo.trim()) {
        const repoMirror = path.join(parsed.repo, ".swarm", `${id}.json`);
        if (path.resolve(repoMirror) !== path.resolve(primary) && fs.existsSync(path.dirname(repoMirror))) {
          files.push(repoMirror);
        }
      }
    }
  } catch {
    // Non-fatal
  }

  if (cwd) {
    const cwdMirror = path.join(cwd, ".swarm", `${id}.json`);
    if (
      !files.some((f) => path.resolve(f) === path.resolve(cwdMirror)) &&
      fs.existsSync(cwdMirror)
    ) {
      files.push(cwdMirror);
    }
  }

  return files;
}

export function readSharedTaskCost(taskId?: string, cwd?: string): number {
  const files = resolveSwarmStateFiles(taskId, cwd);
  for (const sf of files) {
    try {
      if (!fs.existsSync(sf)) continue;
      const data = JSON.parse(fs.readFileSync(sf, "utf8"));
      const cost = Number(data?.cost ?? 0);
      if (Number.isFinite(cost) && cost >= 0) {
        return cost;
      }
    } catch {
      // Try next candidate
    }
  }
  return 0;
}

function roundUsd(n: number): number {
  return Math.round(n * 1_000_000_000_000) / 1_000_000_000_000;
}

export function recordTurnCost(params: {
  provider: string;
  model?: string;
  tokensIn?: number;
  cachedTokensIn?: number;
  tokensOut?: number;
  totalTokens?: number;
  costUsd: number;
  taskId?: string;
  role?: string;
  cwd?: string;
}): number {
  const now = new Date().toISOString();
  const taskId = (params.taskId ?? process.env.PI_TASK_ID ?? "").trim();
  const role = (params.role ?? process.env.PI_ROLE ?? "").trim().toLowerCase();
  const safeCost = Number.isFinite(params.costUsd) && params.costUsd > 0 ? roundUsd(params.costUsd) : 0;

  const tokens = {
    tokensIn: params.tokensIn ?? 0,
    cachedTokensIn: params.cachedTokensIn ?? 0,
    tokensOut: params.tokensOut ?? 0,
    totalTokens: params.totalTokens ?? 0,
  };
  for (const key of Object.keys(tokens) as (keyof typeof tokens)[]) {
    if (!Number.isSafeInteger(tokens[key]) || tokens[key] < 0) tokens[key] = 0;
  }
  const entry = {
    ts: now,
    taskId: taskId || null,
    role: role || null,
    provider: params.provider || "unknown",
    model: params.model || "unknown",
    ...tokens,
    cached_input_tokens: tokens.cachedTokensIn,
    costUsd: safeCost,
  };
  const ledgerPaths = [resolveCostLedgerPath()];
  if (safeCost > 0) ledgerPaths.push(resolveDailyLedgerPath(now));
  for (const ledgerPath of new Set(ledgerPaths)) {
    try {
      fs.mkdirSync(path.dirname(ledgerPath), { recursive: true });
      fs.appendFileSync(ledgerPath, `${JSON.stringify(entry)}\n`, "utf8");
    } catch (error) {
      if (safeCost > 0) throw error;
    }
  }

  // 2. Atomically update .cost and .workers[role].cost in .swarm/<task-id>.json
  let updatedTaskCost = safeCost;
  if (taskId) {
    const stateFiles = resolveSwarmStateFiles(taskId, params.cwd);
    const primary = stateFiles[0];
    if (primary && fs.existsSync(primary)) {
      try {
        const data = JSON.parse(fs.readFileSync(primary, "utf8"));
        const prevTotal = Number(data?.cost ?? 0);
        const nextTotal = roundUsd((Number.isFinite(prevTotal) ? prevTotal : 0) + safeCost);
        data.cost = nextTotal;
        data.costUsd = nextTotal;
        for (const [key, value] of Object.entries(tokens)) data[key] = (Number(data[key]) || 0) + value;
        data.cached_input_tokens = data.cachedTokensIn;
        data.updated_at = now;
        if (role && data.workers && typeof data.workers === "object" && data.workers[role]) {
          const prevRoleCost = Number(data.workers[role].cost ?? 0);
          const worker = data.workers[role];
          worker.cost = roundUsd((Number.isFinite(prevRoleCost) ? prevRoleCost : 0) + safeCost);
          worker.costUsd = worker.cost;
          for (const [key, value] of Object.entries(tokens)) worker[key] = (Number(worker[key]) || 0) + value;
          worker.cached_input_tokens = worker.cachedTokensIn;
          worker.updated_at = now;
        }
        const serialized = `${JSON.stringify(data, null, 2)}\n`;
        for (const sf of stateFiles) {
          try {
            const tmp = `${sf}.tmp.${process.pid}.${Date.now()}`;
            fs.writeFileSync(tmp, serialized, "utf8");
            fs.renameSync(tmp, sf);
          } catch {
            // Non-fatal mirror write failure
          }
        }
        updatedTaskCost = nextTotal;
      } catch {
        // Non-fatal
      }
    }
  }

  return updatedTaskCost;
}

export function isPaidProvider(provider: string, modelId = ""): boolean {
  const p = provider.trim().toLowerCase();
  if (!p) return false;
  if (["ollama", "basalt", "local"].includes(p) || (p === "fallback" && modelId === "free")) return false;
  return true;
}

function parseBudgetCapUsd(variable: string, fallback: number): number {
  const raw = process.env[variable];
  if (raw === undefined || raw.trim() === "") {
    return fallback;
  }
  const n = Number(raw);
  return Number.isFinite(n) && n >= 0 ? n : 0;
}

/**
 * Pi Extension entry point (compatible with Pi 1.10.0 hook API).
 */
export default function registerDamageControl(pi: {
  on?: (event: string, handler: (...args: any[]) => any) => void;
}) {
  let cumulativePaidUsd = 0;
  let lastPaidModel = false;
  let accountingFailed = false;

  function budgetBlock(cwd?: string): string | undefined {
    if (["1", "true"].includes(process.env.PI_FREE_MODE ?? "")) {
      return "[Damage Control] Paid provider blocked by PI_FREE_MODE.";
    }
    const taskId = process.env.PI_TASK_ID?.trim();
    const jobSpend = Math.max(cumulativePaidUsd, readSharedTaskCost(taskId, cwd),
      taskId ? readLedgerSpend(resolveCostLedgerPath(), taskId) : 0);
    const dailySpend = readLedgerSpend(resolveDailyLedgerPath());
    for (const [variable, cap, spend] of [
      ["PI_BUDGET_CAP_USD", parseBudgetCapUsd("PI_BUDGET_CAP_USD", 0.5), jobSpend],
      ["PI_DAILY_BUDGET_CAP_USD", parseBudgetCapUsd("PI_DAILY_BUDGET_CAP_USD", 1), dailySpend],
    ] as const) {
      if (accountingFailed || spend >= cap) {
        return `[Damage Control] Paid provider blocked by ${variable} ($${spend.toFixed(4)} / $${cap.toFixed(2)}). Switch to a free local model or wait for Brian's approval.`;
      }
    }
  }

  if (typeof pi?.on === "function") {
    pi.on("before_provider_request", (ev: any, ctx: any) => {
      const model = ev?.model ?? ctx?.model;
      const provider = String(model?.provider || "");
      const modelId = String(model?.id || "");
      lastPaidModel = isPaidProvider(provider, modelId);
      if (lastPaidModel) {
        const reason = budgetBlock(ctx?.cwd);
        if (reason) throw new Error(reason);
      }
    });

    pi.on("turn_end", (ev: any) => {
      const msg = ev?.message;
      if (!msg || (msg.role && msg.role !== "assistant")) return;
      const provider = String(msg?.provider || "");
      const model = String(msg?.model || "");
      const usage = msg?.usage || {};
      const turnCost = Number(usage?.cost?.total ?? 0);
      lastPaidModel = isPaidProvider(provider, model);
      const paidCost = lastPaidModel && Number.isFinite(turnCost) && turnCost > 0 ? turnCost : 0;

      if (paidCost > 0) {
        cumulativePaidUsd = roundUsd(cumulativePaidUsd + paidCost);
      }

      try {
        recordTurnCost({
          provider,
          model,
          tokensIn: Number(usage?.promptTokens ?? usage?.prompt_tokens ??
            (Number(usage?.input ?? 0) + Number(usage?.cacheRead ?? 0) + Number(usage?.cacheWrite ?? 0))),
          cachedTokensIn: Number(usage?.cacheRead ?? usage?.cached_input_tokens ?? usage?.prompt_tokens_details?.cached_tokens ?? 0),
          tokensOut: Number(usage?.output ?? usage?.completionTokens ?? usage?.completion_tokens ?? 0),
          totalTokens: Number(usage?.totalTokens ?? usage?.total_tokens ?? 0),
          costUsd: paidCost,
        });
      } catch {
        accountingFailed = true;
      }
    });

    pi.on("tool_call", (ev: ToolCallEvent, ctx: any) => {
      const model = ctx?.model;
      if (model ? isPaidProvider(model.provider || "", model.id) : lastPaidModel) {
        const reason = budgetBlock(ctx?.cwd ?? ev?.cwd);
        if (reason) return { block: true, reason };
      }

      const decision = evaluateToolCall(ev);
      if (decision.block) {
        return decision;
      }
    });
  }
}
