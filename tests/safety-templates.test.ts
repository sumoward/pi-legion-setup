import { describe, expect, test } from "bun:test";
import { evaluateToolCall } from "../extensions/local-templates/damage-control";
import { createPurposeState, formatPurposeBanner } from "../extensions/local-templates/purpose-gate";
import { TilldoneTracker } from "../extensions/local-templates/tilldone";
import {
  formatFreeBadge,
  FREE_MODE_ENTRY_TYPE,
  isAllowedInFreeMode,
  parseFreeCommand,
  restoreStateFromEntries,
} from "../extensions/local-templates/free-mode";

describe("Damage Control template", () => {
  test("blocks rm -rf", () => {
    const res = evaluateToolCall({ toolName: "bash", input: { command: "rm -rf /tmp/foo" } });
    expect(res.block).toBe(true);
  });

  test("blocks git push --force and direct push to main", () => {
    expect(evaluateToolCall({ toolName: "bash", input: { command: "git push --force origin feat" } }).block).toBe(true);
    expect(evaluateToolCall({ toolName: "bash", input: { command: "git push origin main" } }).block).toBe(true);
  });

  test("allows pushing a feature branch and running tests", () => {
    expect(evaluateToolCall({ toolName: "bash", input: { command: "git push origin pi/task-001" } }).block).toBe(false);
    expect(evaluateToolCall({ toolName: "bash", input: { command: "bun test" } }).block).toBe(false);
  });

  test("blocks reading secret files and writing outside workspace", () => {
    expect(evaluateToolCall({ toolName: "read", input: { path: ".env" }, cwd: "/repos/app" }).block).toBe(true);
    expect(evaluateToolCall({ toolName: "read", input: { path: "/home/u/.pi/agent/auth.json" }, cwd: "/repos/app" }).block).toBe(true);
    expect(evaluateToolCall({ toolName: "write", input: { path: "../outside.txt" }, cwd: "/repos/app" }).block).toBe(true);
    expect(evaluateToolCall({ toolName: "write", input: { path: "src/ok.ts" }, cwd: "/repos/app" }).block).toBe(false);
  });
});

describe("Purpose Gate template", () => {
  test("formats banner when purpose is missing vs set", () => {
    const empty = formatPurposeBanner({ purpose: null, taskId: null });
    expect(empty).toContain("No purpose set");

    const active = formatPurposeBanner({ purpose: "Add unit tests", taskId: "TASK-1" });
    expect(active).toBe("[PURPOSE] [TASK-1] Add unit tests");

    const state = createPurposeState();
    expect(typeof state).toBe("object");
  });
});

describe("Tilldone template", () => {
  test("enforces task tracking and human confirmation on clear", () => {
    const tracker = new TilldoneTracker();
    expect(tracker.hasTasks()).toBe(false);

    const t1 = tracker.add("Write tests");
    const t2 = tracker.add("Run verify");
    expect(tracker.hasTasks()).toBe(true);
    expect(tracker.incomplete().length).toBe(2);

    tracker.setStatus(t1.id, "done");
    expect(tracker.incomplete().length).toBe(1);

    // Clearing non-empty list without human confirmation fails
    expect(tracker.clear(false)).toBe(false);
    expect(tracker.list().length).toBe(2);

    // Clearing with human confirmation succeeds
    expect(tracker.clear(true)).toBe(true);
    expect(tracker.list().length).toBe(0);
    expect(t2.status).toBe("pending");
  });
});

describe("Free Mode extension", () => {
  test("allows only local ollama and fallback/free, blocking moonshot and all cloud providers", () => {
    expect(isAllowedInFreeMode({ provider: "ollama", id: "qwen3.8:27b" })).toBe(true);
    expect(isAllowedInFreeMode({ provider: "ollama", id: "qwen3.5:9b" })).toBe(true);
    expect(isAllowedInFreeMode({ provider: "fallback", id: "free" })).toBe(true);

    expect(isAllowedInFreeMode({ provider: "moonshot", id: "kimi-k3.1-pro" })).toBe(false);
    expect(isAllowedInFreeMode({ provider: "moonshotai", id: "kimi-k3" })).toBe(false);
    expect(isAllowedInFreeMode({ provider: "fallback", id: "builder" })).toBe(false);
    expect(isAllowedInFreeMode({ provider: "openai", id: "gpt-5.4" })).toBe(false);
    expect(isAllowedInFreeMode({ provider: "anthropic", id: "claude-sonnet-5-5" })).toBe(false);
    expect(isAllowedInFreeMode({ provider: "antigravity-acp-cli", id: "gemini-4-neon" })).toBe(false);
    expect(isAllowedInFreeMode(null)).toBe(false);
  });

  test("parses /free command arguments and formats FREE badge", () => {
    expect(parseFreeCommand("")).toBe("toggle");
    expect(parseFreeCommand("on")).toBe("on");
    expect(parseFreeCommand("off")).toBe("off");
    expect(parseFreeCommand("status")).toBe("status");
    expect(parseFreeCommand("bogus")).toBe("usage");

    expect(formatFreeBadge({ enabled: false, previousModel: null, blockedAttempts: 0, freeTurns: 0, totalTokens: 0 })).toBe("");
    expect(formatFreeBadge({ enabled: true, previousModel: null, blockedAttempts: 0, freeTurns: 0, totalTokens: 0 })).toBe("FREE $0");
    expect(formatFreeBadge({ enabled: true, previousModel: null, blockedAttempts: 0, freeTurns: 3, totalTokens: 1200 })).toBe("FREE $0 (3t)");
  });

  test("restores latest per-session Free Mode state from session entries", () => {
    const restored = restoreStateFromEntries([
      { type: "custom", customType: FREE_MODE_ENTRY_TYPE, data: { enabled: true, previousModel: { provider: "fallback", id: "builder" } } },
      { type: "custom", customType: "other", data: { enabled: false } },
    ]);
    expect(restored?.enabled).toBe(true);
    expect(restored?.previousModel).toEqual({ provider: "fallback", id: "builder" });
  });
});
