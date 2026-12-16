/**
 * tilldone.ts — Self-authored Pi 1.10.0 extension for deterministic task discipline.
 *
 * Behavior:
 *   - Provides `/todo [add <title> | done <id> | list | clear --confirm]` to track tasks.
 *   - When PI_TILLDONE_ENFORCE=1, blocks write/edit/bash until at least one task is tracked.
 *   - Clearing a non-empty task list requires explicit human confirmation.
 */

export type TaskStatus = "pending" | "in_progress" | "done" | "blocked";

export interface TaskItem {
  id: number;
  title: string;
  status: TaskStatus;
}

export class TilldoneTracker {
  private tasks: TaskItem[] = [];
  private nextId = 1;

  add(title: string): TaskItem {
    const item: TaskItem = { id: this.nextId++, title: title.trim(), status: "pending" };
    this.tasks.push(item);
    return item;
  }

  setStatus(id: number, status: TaskStatus): TaskItem | null {
    const item = this.tasks.find((t) => t.id === id);
    if (!item) return null;
    item.status = status;
    return item;
  }

  list(): TaskItem[] {
    return [...this.tasks];
  }

  hasTasks(): boolean {
    return this.tasks.length > 0;
  }

  incomplete(): TaskItem[] {
    return this.tasks.filter((t) => t.status === "pending" || t.status === "in_progress");
  }

  clear(confirmedByHuman: boolean): boolean {
    if (this.tasks.length > 0 && !confirmedByHuman) {
      return false;
    }
    this.tasks = [];
    return true;
  }
}

const MUTATING_TOOLS = new Set(["write", "edit", "bash", "powershell"]);

export default function registerTilldone(pi: {
  on?: (event: string, handler: (...args: any[]) => any) => void;
  registerCommand?: (
    name: string,
    def: {
      description: string;
      handler: (args: string, ctx: { ui?: { notify?: (msg: string, level?: string) => void } }) => Promise<void> | void;
    }
  ) => void;
}) {
  const tracker = new TilldoneTracker();
  const enforce = process.env.PI_TILLDONE_ENFORCE === "1";

  if (typeof pi?.registerCommand === "function") {
    try {
      pi.registerCommand("todo", {
        description: "Manage Tilldone task list: /todo [add <title> | done <id> | list | clear --confirm]",
        handler: async (args, ctx) => {
          const raw = (args || "").trim();
          const [sub = "list", ...rest] = raw.split(/\s+/);
          const payload = rest.join(" ").trim();
          if (sub === "add" && payload) {
            const item = tracker.add(payload);
            ctx?.ui?.notify?.(`[Tilldone] Added #${item.id}: ${item.title}`, "info");
            return;
          }
          if (sub === "done" && payload) {
            const updated = tracker.setStatus(Number(payload), "done");
            ctx?.ui?.notify?.(
              updated ? `[Tilldone] Completed #${updated.id}: ${updated.title}` : `[Tilldone] Task #${payload} not found.`,
              updated ? "info" : "warning"
            );
            return;
          }
          if (sub === "clear") {
            const ok = tracker.clear(payload.includes("--confirm"));
            ctx?.ui?.notify?.(
              ok ? "[Tilldone] Cleared task list." : "[Tilldone] Pass --confirm to clear non-empty task list.",
              ok ? "info" : "warning"
            );
            return;
          }
          const items = tracker.list();
          if (items.length === 0) {
            ctx?.ui?.notify?.("[Tilldone] No tasks tracked. Use /todo add <title>.", "info");
            return;
          }
          const summary = items.map((t) => `  #${t.id} [${t.status}] ${t.title}`).join("\n");
          ctx?.ui?.notify?.(`[Tilldone] Tasks (${items.length}):\n${summary}`, "info");
        },
      });
    } catch {
      // Ignore command name conflicts
    }
  }

  if (typeof pi?.on === "function") {
    pi.on("tool_call", (ev: any) => {
      if (enforce && ev?.toolName && MUTATING_TOOLS.has(ev.toolName) && !tracker.hasTasks()) {
        return {
          block: true,
          reason:
            "[Tilldone] Create a task list (/todo add <title>) before calling write/edit/bash.",
        };
      }
    });
  }
}
