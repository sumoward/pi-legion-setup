/**
 * purpose-gate.ts — Self-authored Pi 1.10.0 extension for session purpose discipline.
 *
 * Behavior:
 *   - Reads initial purpose from PI_PURPOSE env var (set automatically by ~/pi-swarm.sh)
 *     or via `/purpose <goal>`.
 *   - Appends the declared purpose to the system prompt on `before_agent_start`.
 *   - Enforces purpose-before-tools when PI_PURPOSE_GATE=1 (opt-in strict mode so ad-hoc
 *     interactive chats stay smooth while swarm tasks enforce explicit purpose).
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
  on?: (event: string, handler: (...args: any[]) => any) => void;
  registerCommand?: (
    name: string,
    def: {
      description: string;
      handler: (args: string, ctx: { ui?: { notify?: (msg: string, level?: string) => void } }) => Promise<void> | void;
    }
  ) => void;
}) {
  const state = createPurposeState();
  const strictGate = process.env.PI_PURPOSE_GATE === "1";

  if (typeof pi?.registerCommand === "function") {
    try {
      pi.registerCommand("purpose", {
        description: "Show or set the declared session purpose",
        handler: async (args, ctx) => {
          const cleaned = (args || "").trim();
          if (!cleaned) {
            ctx?.ui?.notify?.(formatPurposeBanner(state), "info");
            return;
          }
          state.purpose = cleaned;
          ctx?.ui?.notify?.(`Purpose updated: ${formatPurposeBanner(state)}`, "info");
        },
      });
    } catch {
      // Ignore command name conflicts
    }
  }

  if (typeof pi?.on === "function") {
    pi.on("before_agent_start", (ev: any) => {
      if (state.purpose && ev && typeof ev === "object") {
        const basePrompt = typeof ev.systemPrompt === "string" ? ev.systemPrompt : "";
        return {
          systemPrompt: `${basePrompt}\n\nSession Purpose: ${state.purpose}`,
        };
      }
    });

    pi.on("tool_call", () => {
      if (strictGate && !state.purpose) {
        return {
          block: true,
          reason:
            "[Purpose Gate] Declare a session purpose first via /purpose <goal> (or PI_PURPOSE env var).",
        };
      }
    });
  }
}
