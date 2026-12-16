/**
 * damage-control.ts — Self-authored, zero-dependency Pi safety extension template.
 *
 * STATUS: Reference template staged in extensions/local-templates/.
 *         NOT auto-installed. Review carefully before copying to ~/.pi/agent/extensions/.
 *
 * Behavior:
 *   - Intercepts `bash`, `write`, and `edit` tool calls before execution.
 *   - Blocks destructive shell commands (rm -rf, git push --force, direct push to main/master,
 *     git reset --hard, curl|bash, gh pr merge, npm publish, wsl --unregister).
 *   - Blocks reading/writing secret paths (.env, auth.json, ~/.ssh/id_*, *.pem, *.key).
 *   - Enforces workspace boundary so unattended agents cannot modify files outside cwd.
 */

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

const BLOCKED_BASH_PATTERNS: Array<{ regex: RegExp; reason: string }> = [
  {
    regex: /\brm\s+(-[a-zA-Z]*r[a-zA-Z]*f|-[a-zA-Z]*f[a-zA-Z]*r|--recursive\s+--force)\b/,
    reason: "Blocked recursive forced deletion (rm -rf).",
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
    regex: /(curl|wget)[^|\n]+\|\s*(ba)?sh\b/,
    reason: "Blocked piping remote script into shell.",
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

const SECRET_PATH_PATTERNS: RegExp[] = [
  /(^|[\\/])\.env(\..+)?$/i,
  /\.pi[\\/]agent[\\/]auth\.json$/i,
  /\.ssh[\\/]/i,
  /\.(pem|key)$/i,
];

function isSecretPath(targetPath: string): boolean {
  return SECRET_PATH_PATTERNS.some((re) => re.test(targetPath));
}

function isOutsideWorkspace(targetPath: string, workspaceRoot: string): boolean {
  const resolvedTarget = path.resolve(workspaceRoot, targetPath);
  const resolvedRoot = path.resolve(workspaceRoot);
  const rel = path.relative(resolvedRoot, resolvedTarget);
  return rel.startsWith("..") || path.isAbsolute(rel);
}

export function evaluateToolCall(event: ToolCallEvent): GuardDecision {
  const cwd = event.cwd || process.cwd();

  if (event.toolName === "bash" || event.toolName === "powershell") {
    const command = String(event.input?.command ?? "");
    for (const rule of BLOCKED_BASH_PATTERNS) {
      if (rule.regex.test(command)) {
        return { block: true, reason: `[Damage Control] ${rule.reason}` };
      }
    }
    return { block: false };
  }

  if (event.toolName === "read" || event.toolName === "write" || event.toolName === "edit") {
    const filePath = String(event.input?.path ?? event.input?.file_path ?? "");
    if (!filePath) return { block: false };

    if (isSecretPath(filePath)) {
      return {
        block: true,
        reason: `[Damage Control] Access to protected secret path is blocked: ${filePath}`,
      };
    }

    if (
      (event.toolName === "write" || event.toolName === "edit") &&
      isOutsideWorkspace(filePath, cwd)
    ) {
      return {
        block: true,
        reason: `[Damage Control] Refusing write outside active workspace (${cwd}): ${filePath}`,
      };
    }
  }

  return { block: false };
}

/**
 * Pi Extension entry point (compatible with Pi hook API).
 * Verify exact hook signature against `pi --version` (1.10.0) before enabling.
 */
export default function registerDamageControl(pi: {
  on?: (event: string, handler: (...args: any[]) => any) => void;
}) {
  const budgetCapUsd = Number(process.env.PI_BUDGET_CAP_USD || "0.50");
  let cumulativePaidUsd = 0;

  if (typeof pi?.on === "function") {
    pi.on("turn_end", (ev: any) => {
      const msg = ev?.message;
      const provider = String(msg?.provider || "");
      const turnCost = Number(msg?.usage?.cost?.total || 0);
      if (provider.includes("moonshot") && Number.isFinite(turnCost) && turnCost > 0) {
        cumulativePaidUsd += turnCost;
      }
    });

    pi.on("tool_call", (ev: ToolCallEvent) => {
      if (Number.isFinite(budgetCapUsd) && budgetCapUsd > 0 && cumulativePaidUsd >= budgetCapUsd) {
        return {
          block: true,
          reason: `[Damage Control] Kimi budget cap reached ($${cumulativePaidUsd.toFixed(4)} / $${budgetCapUsd.toFixed(2)}). Switch to free local Ollama or wait for Brian's approval.`,
        };
      }
      const decision = evaluateToolCall(ev);
      if (decision.block) {
        return decision;
      }
    });
  }
}
