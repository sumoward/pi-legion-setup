import { describe, it, expect } from "vitest";
import { evaluateToolCall } from "../extensions/local-templates/damage-control";
import { isAllowedInFreeMode } from "../extensions/local-templates/free-mode";

describe("Safety Templates", () => {
  const templates = new Map<string, string>();

  it("should have empty state on initialization", () => {
    expect(templates.size).toBe(0);
  });

  it("should add a template entry", () => {
    templates.set("template-1", "Template 1 content");
    expect(templates.size).toBe(1);
    expect(templates.get("template-1")).toBe("Template 1 content");
  });

  it("keeps the Free Mode allowlist local", () => {
    expect(isAllowedInFreeMode({ provider: "ollama", id: "qwen3.5:9b" })).toBe(true);
    expect(isAllowedInFreeMode({ provider: "fallback", id: "free" })).toBe(true);
    expect(isAllowedInFreeMode({ provider: "fallback", id: "builder" })).toBe(false);
    expect(isAllowedInFreeMode({ provider: "moonshot", id: "kimi-k3.1-pro" })).toBe(false);
  });

  it("blocks writes by the strict lead but allows read-only commands", () => {
    const options = { role: "lead", leadStrict: true };
    expect(evaluateToolCall({ toolName: "write", input: { path: "notes.md" } }, options).block).toBe(true);
    expect(evaluateToolCall({ toolName: "bash", input: { command: "git status --short" } }, options).block).toBe(false);
  });
});
