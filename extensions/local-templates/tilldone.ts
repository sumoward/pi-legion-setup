/**
 * tilldone.ts — Self-authored Pi extension template for deterministic task discipline.
 *
 * STATUS: Reference template staged in extensions/local-templates/.
 *         NOT auto-installed. Review before copying to ~/.pi/agent/extensions/.
 *
 * Why it matters for Brian's local Qwen fallback:
 *   Smaller local models (qwen3.5:9b) stay far more reliable when hooks enforce:
 *   1. No code-modifying tools (write/edit/bash) until a task list exists.
 *   2. Explicit in_progress -> done transitions.
 *   3. Agent cannot stop with incomplete tasks without flagging them.
 *   4. Clearing or replacing a non-empty task list requires explicit confirmation.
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

const MUTATING_TOOLS = new Set(["write", "edit", "bash"]);

export default function registerTilldone(pi: {
  on?: (event: string, handler: (...args: unknown[]) => unknown) => void;
}) {
  const tracker = new TilldoneTracker();

  if (typeof pi?.on === "function") {
    pi.on("tool_call", (ev: unknown) => {
      const event = ev as { toolName?: string };
      if (event?.toolName && MUTATING_TOOLS.has(event.toolName) && !tracker.hasTasks()) {
        return {
          block: true,
          reason:
            "[Tilldone] Create a task list before calling write/edit/bash so work stays deterministic.",
        };
      }
    });

    pi.on("agent_end", () => {
      const remaining = tracker.incomplete();
      if (remaining.length > 0) {
        return {
          continue: true,
          reminder: `[Tilldone] ${remaining.length} task(s) remain incomplete: ${remaining
            .map((t) => `#${t.id} ${t.title}`)
            .join("; ")}`,
        };
      }
    });
  }
}
