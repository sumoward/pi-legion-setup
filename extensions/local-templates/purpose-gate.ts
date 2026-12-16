/**
 * purpose-gate.ts — Self-authored Pi extension template for session purpose discipline.
 *
 * STATUS: Reference template staged in extensions/local-templates/.
 *         NOT auto-installed. Review before copying to ~/.pi/agent/extensions/.
 *
 * Behavior:
 *   - Reads initial purpose from PI_PURPOSE env var (set by ~/pi-swarm.sh spawn)
 *     or requires /purpose <text> before tool execution begins.
 *   - Appends the declared purpose to the system prompt and renders a status banner.
 */

export interface PurposeState {
  purpose: string | null;
  taskId: string | null;
}

export function createPurposeState(): PurposeState {
  const envPurpose = (process.env.PI_PURPOSE || "").trim();
  const envTaskId = (process.env.PI_TASK_ID || "").trim();
  return {
    purpose: envPurpose.length > 0 ? envPurpose : null,
    taskId: envTaskId.length > 0 ? envTaskId : null,
  };
}

export function formatPurposeBanner(state: PurposeState): string {
  if (!state.purpose) {
    return "[PURPOSE GATE] No purpose set. Run /purpose <what this session should accomplish>.";
  }
  const prefix = state.taskId ? `[${state.taskId}] ` : "";
  return `[PURPOSE] ${prefix}${state.purpose}`;
}

export default function registerPurposeGate(pi: {
  on?: (event: string, handler: (...args: unknown[]) => unknown) => void;
  registerCommand?: (name: string, handler: (arg: string) => string) => void;
}) {
  const state = createPurposeState();

  if (typeof pi?.registerCommand === "function") {
    pi.registerCommand("purpose", (arg: string) => {
      const cleaned = (arg || "").trim();
      if (!cleaned) {
        return formatPurposeBanner(state);
      }
      state.purpose = cleaned;
      return `Purpose updated: ${formatPurposeBanner(state)}`;
    });
  }

  if (typeof pi?.on === "function") {
    pi.on("before_agent_start", (ctx: unknown) => {
      if (state.purpose && ctx && typeof ctx === "object" && "systemPrompt" in ctx) {
        const record = ctx as { systemPrompt?: string };
        record.systemPrompt = `${record.systemPrompt || ""}\n\nSession Purpose: ${state.purpose}`;
      }
    });

    pi.on("tool_call", () => {
      if (!state.purpose) {
        return {
          block: true,
          reason:
            "[Purpose Gate] Declare a session purpose first via /purpose <goal> (or PI_PURPOSE env var).",
        };
      }
    });
  }
}
