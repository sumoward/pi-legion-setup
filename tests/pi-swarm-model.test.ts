import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import extension from "../extensions/legion/pi-swarm-model";

describe("Legion pi-swarm-model extension", () => {
  it("records the live provider at session start and on every model switch", () => {
    const dir = mkdtempSync(join(tmpdir(), "pi-model-"));
    const session = join(dir, "sessions", "s.jsonl");
    const handlers: Record<string, any> = {};
    extension({ on: (name: string, handler: any) => (handlers[name] = handler) });
    const ctx = { model: { provider: "basalt" }, sessionManager: { getSessionFile: () => session } };
    handlers.session_start({}, ctx);
    expect(readFileSync(`${session}.provider`, "utf8")).toBe("basalt");
    handlers.model_select({ model: { provider: "moonshot" } }, ctx);
    expect(readFileSync(`${session}.provider`, "utf8")).toBe("moonshot");
    rmSync(dir, { recursive: true, force: true });
  });
});
