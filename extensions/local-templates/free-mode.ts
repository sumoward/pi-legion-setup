/**
 * free-mode.ts — Self-authored, zero-dependency Pi 1.10.0 extension for strict Free Local Mode.
 *
 * Behavior:
 *   - `/free` (or `/free on|off|status`) toggles local-only Free Mode per session.
 *   - Forces the local fallback chain: `fallback/free` (`ollama/qwen3.8:27b` -> `ollama/qwen3.5:9b`),
 *     or direct `ollama/qwen3.8:27b` / `ollama/qwen3.5:9b` if `fallback/free` is unavailable.
 *   - Hard-blocks Moonshot and all cloud providers across `model_select`, `before_agent_start`,
 *     and `before_provider_request` (zero outbound cloud spend possible while Free Mode is ON).
 *   - Renders a live `FREE $0` footer status badge (`ctx.ui.setStatus`).
 *   - Persists Free Mode state per session via `pi.appendEntry("pi-free-mode", ...)` and restores
 *     it automatically on `session_start`. Also honors `PI_FREE_MODE=1` for headless/swarm runs.
 *   - Logs `$0` cost entries per turn to session history and `~/.pi/agent/free-mode-cost.jsonl`.
 */

import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";

export interface ModelRef {
  provider: string;
  id: string;
}

export interface FreeModeState {
  enabled: boolean;
  previousModel: ModelRef | null;
  blockedAttempts: number;
  freeTurns: number;
  totalTokens: number;
}

export const FREE_FALLBACK_CHAIN: readonly ModelRef[] = [
  { provider: "fallback", id: "free" },
  { provider: "ollama", id: "qwen3.8:27b" },
  { provider: "ollama", id: "qwen3.5:9b" },
];

export const FREE_MODE_ENTRY_TYPE = "pi-free-mode";
export const FREE_COST_ENTRY_TYPE = "pi-free-mode-cost";
export const FREE_BLOCKED_ENTRY_TYPE = "pi-free-mode-blocked";
export const FREE_STATUS_KEY = "free-mode";

/**
 * Strict allowlist for Free Mode:
 *   - `ollama/*` (local Windows/WSL Ollama only — $0.00)
 *   - `fallback/free` (local-only chain: ollama/qwen3.8:27b -> ollama/qwen3.5:9b)
 * Everything else (moonshot, moonshotai, fallback/builder, openai, anthropic,
 * google, antigravity-acp*, openrouter, etc.) is blocked.
 */
export function isAllowedInFreeMode(model: ModelRef | null | undefined): boolean {
  if (!model || !model.provider || !model.id) {
    return false;
  }
  const provider = model.provider.trim().toLowerCase();
  const id = model.id.trim().toLowerCase();
  if (provider === "ollama") {
    return true;
  }
  if (provider === "fallback" && id === "free") {
    return true;
  }
  return false;
}

export function formatFreeBadge(state: FreeModeState): string {
  if (!state.enabled) {
    return "";
  }
  return state.freeTurns > 0 ? `FREE $0 (${state.freeTurns}t)` : "FREE $0";
}

export type FreeCommandAction = "toggle" | "on" | "off" | "status" | "usage";

export function parseFreeCommand(rawArgs: string | undefined): FreeCommandAction {
  const token = (rawArgs || "").trim().toLowerCase().split(/\s+/)[0] || "";
  if (token === "" || token === "toggle") return "toggle";
  if (token === "on" || token === "enable" || token === "1" || token === "true") return "on";
  if (token === "off" || token === "disable" || token === "0" || token === "false") return "off";
  if (token === "status" || token === "info") return "status";
  return "usage";
}

export function restoreStateFromEntries(entries: readonly any[]): Partial<FreeModeState> | null {
  let latest: Partial<FreeModeState> | null = null;
  for (const entry of entries || []) {
    if (entry?.type === "custom" && entry?.customType === FREE_MODE_ENTRY_TYPE && entry?.data) {
      latest = {
        enabled: Boolean(entry.data.enabled),
        previousModel: entry.data.previousModel ?? null,
      };
    }
  }
  return latest;
}

function resolveFreeCostLogPath(): string {
  const agentDir = process.env.PI_CODING_AGENT_DIR || path.join(os.homedir(), ".pi", "agent");
  return path.join(agentDir, "free-mode-cost.jsonl");
}

function resolveFreeSessionsPath(): string {
  const agentDir = process.env.PI_CODING_AGENT_DIR || path.join(os.homedir(), ".pi", "agent");
  return path.join(agentDir, "free-mode-sessions.json");
}

function loadSessionFileState(keys: string[]): Partial<FreeModeState> | null {
  try {
    const p = resolveFreeSessionsPath();
    if (!fs.existsSync(p)) return null;
    const map = JSON.parse(fs.readFileSync(p, "utf8")) as Record<string, any>;
    for (const k of keys) {
      if (k && map[k]) {
        return {
          enabled: Boolean(map[k].enabled),
          previousModel: map[k].previousModel ?? null,
        };
      }
    }
  } catch {
    // Non-fatal
  }
  return null;
}

function saveSessionFileState(keys: string[], data: Record<string, unknown>): void {
  try {
    const validKeys = keys.filter((k) => Boolean(k));
    if (validKeys.length === 0) return;
    const p = resolveFreeSessionsPath();
    fs.mkdirSync(path.dirname(p), { recursive: true });
    let map: Record<string, unknown> = {};
    if (fs.existsSync(p)) {
      try {
        map = JSON.parse(fs.readFileSync(p, "utf8")) as Record<string, unknown>;
      } catch {
        map = {};
      }
    }
    for (const k of validKeys) {
      map[k] = data;
    }
    // Keep map bounded to latest 100 sessions
    const allKeys = Object.keys(map);
    if (allKeys.length > 100) {
      for (const old of allKeys.slice(0, allKeys.length - 100)) {
        delete map[old];
      }
    }
    fs.writeFileSync(p, `${JSON.stringify(map, null, 2)}\n`, "utf8");
  } catch {
    // Non-fatal
  }
}

function getSessionKeys(ctx: any): string[] {
  const keys: string[] = [];
  const sf = ctx?.sessionManager?.getSessionFile?.();
  if (typeof sf === "string" && sf.length > 0) keys.push(path.resolve(sf));
  const sid = ctx?.sessionManager?.getSessionId?.();
  if (typeof sid === "string" && sid.length > 0) keys.push(sid);
  return keys;
}

function appendCostLogLine(record: Record<string, unknown>): void {
  try {
    const logPath = resolveFreeCostLogPath();
    fs.mkdirSync(path.dirname(logPath), { recursive: true });
    fs.appendFileSync(logPath, `${JSON.stringify(record)}\n`, "utf8");
  } catch {
    // Non-fatal: session entry still records $0 cost.
  }
}

function findPreferredFreeModel(ctx: any): any | undefined {
  for (const candidate of FREE_FALLBACK_CHAIN) {
    const found = ctx?.modelRegistry?.find?.(candidate.provider, candidate.id);
    if (found) {
      return found;
    }
  }
  return undefined;
}

export default function registerFreeMode(pi: any): void {
  const state: FreeModeState = {
    enabled: process.env.PI_FREE_MODE === "1" || process.env.PI_FREE_MODE === "true",
    previousModel: null,
    blockedAttempts: 0,
    freeTurns: 0,
    totalTokens: 0,
  };

  let enforcingSwitch = false;

  const updateBadge = (ctx: any): void => {
    ctx?.ui?.setStatus?.(FREE_STATUS_KEY, formatFreeBadge(state));
  };

  const persistState = (ctx?: any): void => {
    const payload = {
      enabled: state.enabled,
      previousModel: state.previousModel,
      chain: "ollama/qwen3.8:27b -> ollama/qwen3.5:9b",
      updatedAt: new Date().toISOString(),
    };
    try {
      pi.appendEntry?.(FREE_MODE_ENTRY_TYPE, payload);
    } catch {
      // Ignore if session is ephemeral/unavailable
    }
    saveSessionFileState(getSessionKeys(ctx), payload);
  };

  const enforceLocalModel = async (ctx: any, reason?: string): Promise<boolean> => {
    const target = findPreferredFreeModel(ctx);
    if (!target) {
      ctx?.ui?.notify?.(
        "[FREE MODE] Could not find fallback/free or local Ollama models (qwen3.8:27b / qwen3.5:9b).",
        "error"
      );
      return false;
    }
    enforcingSwitch = true;
    try {
      const ok = await pi.setModel?.(target);
      updateBadge(ctx);
      if (reason) {
        ctx?.ui?.notify?.(reason, "warning");
      }
      return Boolean(ok);
    } finally {
      enforcingSwitch = false;
    }
  };

  const enableFreeMode = async (ctx: any, persist = true): Promise<void> => {
    if (ctx?.model && !isAllowedInFreeMode(ctx.model)) {
      state.previousModel = { provider: ctx.model.provider, id: ctx.model.id };
    }
    state.enabled = true;
    await enforceLocalModel(ctx);
    if (persist) {
      persistState(ctx);
    }
    updateBadge(ctx);
    const active = ctx?.model ? `${ctx.model.provider}/${ctx.model.id}` : "fallback/free";
    ctx?.ui?.notify?.(
      `[FREE MODE: ON] Local-only active (${active}: ollama/qwen3.8:27b -> ollama/qwen3.5:9b). Moonshot & cloud providers blocked. Cost: $0.00.`,
      "info"
    );
  };

  const disableFreeMode = async (ctx: any, persist = true): Promise<void> => {
    state.enabled = false;
    if (persist) {
      persistState(ctx);
    }
    updateBadge(ctx);
    let restoredMsg = "";
    if (state.previousModel) {
      const prev = ctx?.modelRegistry?.find?.(state.previousModel.provider, state.previousModel.id);
      if (prev) {
        enforcingSwitch = true;
        try {
          await pi.setModel?.(prev);
          restoredMsg = ` Restored model: ${prev.provider}/${prev.id}.`;
        } finally {
          enforcingSwitch = false;
        }
      }
    }
    ctx?.ui?.notify?.(`[FREE MODE: OFF] Cloud providers re-enabled.${restoredMsg}`, "info");
  };

  const formatStatusMessage = (ctx: any): string => {
    const active = ctx?.model ? `${ctx.model.provider}/${ctx.model.id}` : "(none)";
    return [
      `Free Mode: ${state.enabled ? "ON [FREE $0]" : "OFF"}`,
      `Active model: ${active}`,
      `Free chain: fallback/free (ollama/qwen3.8:27b -> ollama/qwen3.5:9b)`,
      `Cloud blocked attempts (this session): ${state.blockedAttempts}`,
      `Free turns logged ($0.00): ${state.freeTurns} (${state.totalTokens} tokens)`,
    ].join("\n");
  };

  // Register `/free` slash command
  if (typeof pi?.registerCommand === "function") {
    try {
      pi.registerCommand("free", {
        description: "Toggle local-only Free Mode ($0 Ollama fallback, blocks Moonshot/cloud): /free [on|off|status]",
        handler: async (args: string, ctx: any) => {
          const action = parseFreeCommand(args);
          if (action === "usage") {
            ctx?.ui?.notify?.("Usage: /free [on | off | status]", "warning");
            return;
          }
          if (action === "status") {
            ctx?.ui?.notify?.(formatStatusMessage(ctx), "info");
            return;
          }
          if (action === "on" || (action === "toggle" && !state.enabled)) {
            await enableFreeMode(ctx, true);
            return;
          }
          await disableFreeMode(ctx, true);
        },
      });
    } catch {
      // Ignore command conflicts
    }
  }

  if (typeof pi?.on === "function") {
    // Restore per-session persisted Free Mode state on startup/resume
    pi.on("session_start", async (_event: any, ctx: any) => {
      const entries = ctx?.sessionManager?.getEntries?.() ?? [];
      const restored = restoreStateFromEntries(entries) ?? loadSessionFileState(getSessionKeys(ctx));
      if (restored) {
        state.enabled = Boolean(restored.enabled);
        state.previousModel = restored.previousModel ?? null;
      } else if (process.env.PI_FREE_MODE === "1" || process.env.PI_FREE_MODE === "true") {
        state.enabled = true;
      }
      updateBadge(ctx);
      if (state.enabled && !isAllowedInFreeMode(ctx?.model)) {
        await enforceLocalModel(ctx);
      }
    });

    // Layer 1 block: Intercept any attempt to switch to Moonshot or cloud providers via /model or Ctrl+P
    pi.on("model_select", async (event: any, ctx: any) => {
      if (!state.enabled || enforcingSwitch) {
        return;
      }
      const chosen = event?.model;
      if (!isAllowedInFreeMode(chosen)) {
        state.blockedAttempts += 1;
        const blockedName = chosen ? `${chosen.provider}/${chosen.id}` : "unknown-cloud-model";
        try {
          pi.appendEntry?.(FREE_BLOCKED_ENTRY_TYPE, {
            blocked: blockedName,
            layer: "model_select",
            timestamp: new Date().toISOString(),
          });
        } catch {
          // Non-fatal
        }
        await enforceLocalModel(
          ctx,
          `[FREE MODE] Blocked cloud model ${blockedName}. Enforced local fallback/free ($0.00). Run /free off to allow cloud providers.`
        );
      } else {
        updateBadge(ctx);
      }
    });

    // Layer 2 block: Enforce local model before any agent turn starts & annotate system prompt
    pi.on("before_agent_start", async (ev: any, ctx: any) => {
      if (!state.enabled) {
        return;
      }
      if (!isAllowedInFreeMode(ctx?.model)) {
        state.blockedAttempts += 1;
        const blockedName = ctx?.model ? `${ctx.model.provider}/${ctx.model.id}` : "unknown";
        const ok = await enforceLocalModel(
          ctx,
          `[FREE MODE] Blocked cloud model ${blockedName} before turn start; switched to local fallback/free ($0.00).`
        );
        if (!ok) {
          throw new Error(
            `[FREE MODE] Blocked cloud model ${blockedName} and no local Ollama fallback model is available.`
          );
        }
      }
      updateBadge(ctx);
      const basePrompt = typeof ev?.systemPrompt === "string" ? ev.systemPrompt : "";
      return {
        systemPrompt: `${basePrompt}\n\n[FREE MODE ACTIVE] Local-only Ollama execution ($0.00). Cloud providers are blocked.`,
      };
    });

    // Layer 3 hard firewall: Block any outbound provider request if not local Ollama
    pi.on("before_provider_request", (event: any, ctx: any) => {
      if (!state.enabled) {
        return;
      }
      const resolvedModel: ModelRef | undefined = event?.model ?? ctx?.model;
      const provider = String(resolvedModel?.provider || "").toLowerCase();
      // At provider-request time, virtual models have resolved to physical providers (`ollama`).
      // Allow only `ollama` (or `fallback/free` if unexpanded). Block moonshot & all cloud providers.
      if (!isAllowedInFreeMode(resolvedModel)) {
        state.blockedAttempts += 1;
        const blockedName = resolvedModel ? `${resolvedModel.provider}/${resolvedModel.id}` : "unknown-provider";
        try {
          pi.appendEntry?.(FREE_BLOCKED_ENTRY_TYPE, {
            blocked: blockedName,
            layer: "before_provider_request",
            timestamp: new Date().toISOString(),
          });
        } catch {
          // Non-fatal
        }
        throw new Error(
          `[FREE MODE] Blocked outbound cloud request to ${blockedName}. Only local Ollama (ollama/qwen3.8:27b -> ollama/qwen3.5:9b) is allowed while /free is ON.`
        );
      }
      if (provider !== "ollama" && !(provider === "fallback" && String(resolvedModel?.id || "").toLowerCase() === "free")) {
        throw new Error(`[FREE MODE] Blocked non-local provider: ${provider}`);
      }
    });

    // Cost $0 logging per completed turn in Free Mode
    pi.on("turn_end", (event: any, ctx: any) => {
      if (!state.enabled || event?.message?.role !== "assistant") {
        return;
      }
      const msg = event.message;
      const tokens = Number(msg?.usage?.totalTokens || 0);
      state.freeTurns += 1;
      state.totalTokens += Number.isFinite(tokens) ? tokens : 0;
      updateBadge(ctx);

      const record = {
        timestamp: new Date().toISOString(),
        sessionId: ctx?.sessionManager?.getSessionId?.() ?? null,
        provider: msg.provider || "ollama",
        model: msg.model || "unknown",
        totalTokens: tokens,
        costUsd: 0,
        mode: "FREE",
      };
      try {
        pi.appendEntry?.(FREE_COST_ENTRY_TYPE, record);
      } catch {
        // Non-fatal
      }
      appendCostLogLine(record);
    });
  }
}
