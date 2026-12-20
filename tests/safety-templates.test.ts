import { afterEach, describe, it, expect, vi } from "vitest";
import { mkdtempSync, mkdirSync, readFileSync, readdirSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import registerDamageControl, { evaluateToolCall, isPaidProvider } from "../extensions/local-templates/damage-control";
import registerFreeMode, { isAllowedInFreeMode } from "../extensions/local-templates/free-mode";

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
    expect(isAllowedInFreeMode({ provider: "basalt", id: "qwen4" })).toBe(true);
    expect(isAllowedInFreeMode({ provider: "mistral", id: "mistral-5-nano-2612" })).toBe(false);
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

describe("Mistral provider guards and cost ledger", () => {
  const basalt = { provider: "basalt", id: "qwen4" };
  const mistral = { provider: "mistral", id: "mistral-5-nano-2612" };
  let directory: string | undefined;

  afterEach(() => {
    vi.unstubAllEnvs();
    if (directory) rmSync(directory, { recursive: true, force: true });
    directory = undefined;
  });

  function hooks(register: typeof registerDamageControl | typeof registerFreeMode) {
    const handlers = new Map<string, (...args: any[]) => any>();
    register({ on: (event: string, handler: (...args: any[]) => any) => handlers.set(event, handler) });
    return (event: string, ...args: any[]) => handlers.get(event)!(...args);
  }

  function ledgers() {
    directory = mkdtempSync(join(tmpdir(), "pi-cost-test-"));
    vi.stubEnv("PI_COST_LEDGER_PATH", join(directory, "cost.jsonl"));
    vi.stubEnv("PI_DAILY_LEDGER_DIR", "");
    vi.stubEnv("PI_SWARM_DIR", directory);
    vi.stubEnv("PI_TASK_ID", "job");
    vi.stubEnv("PI_ROLE", "worker1");
    vi.stubEnv("PI_BUDGET_CAP_USD", "2.00");
    vi.stubEnv("PI_DAILY_BUDGET_CAP_USD", undefined);
    return directory;
  }

  it("allows Basalt and refuses Mistral in the Free Mode provider hook", () => {
    vi.stubEnv("PI_FREE_MODE", "1");
    const call = hooks(registerFreeMode);
    expect(() => call("before_provider_request", { model: basalt })).not.toThrow();
    expect(() => call("before_provider_request", { model: mistral })).toThrow("Blocked outbound cloud request");
    expect(isPaidProvider("basalt")).toBe(false);
    expect(isPaidProvider("mistral")).toBe(true);
    expect(() => hooks(registerDamageControl)("before_provider_request", { model: mistral })).toThrow("PI_FREE_MODE");
    vi.stubEnv("PI_FREE_MODE", undefined);
    vi.stubEnv("PI_BUDGET_CAP_USD", "0");
    expect(() => hooks(registerFreeMode)("before_provider_request", { model: mistral })).toThrow("Blocked outbound cloud request");
  });

  it("enforces the per-job cap in both hooks without blocking local tools", () => {
    ledgers();
    vi.stubEnv("PI_BUDGET_CAP_USD", "0");
    const call = hooks(registerDamageControl);
    expect(() => call("before_provider_request", { model: mistral })).toThrow("PI_BUDGET_CAP_USD");
    expect(call("tool_call", { toolName: "bash", input: { command: "git status" } }, { model: mistral }).block).toBe(true);
    expect(() => call("before_provider_request", { model: basalt })).not.toThrow();
    expect(call("tool_call", { toolName: "bash", input: { command: "git status" } }, { model: basalt })).toBeUndefined();
  });

  it("records cached usage and shares the daily cap across sessions and jobs", () => {
    const dir = ledgers();
    const state = join(dir, "job.json");
    writeFileSync(state, JSON.stringify({ workers: { worker1: { cost: 0 } } }));
    const call = hooks(registerDamageControl);
    expect(() => call("before_provider_request", { model: mistral })).not.toThrow();
    call("turn_end", { message: { provider: mistral.provider, model: mistral.id,
      usage: { input: 1000, cacheRead: 500, output: 100, totalTokens: 1600, cost: { total: 1 } } } });
    const daily = readdirSync(dir).find((file) => /^daily-spend-.*\.jsonl$/.test(file));
    expect(daily).toBeDefined();
    for (const ledger of ["cost.jsonl", daily!]) {
      expect(JSON.parse(readFileSync(join(dir, ledger), "utf8"))).toMatchObject({
        tokensIn: 1500, cachedTokensIn: 500, cached_input_tokens: 500, tokensOut: 100,
        totalTokens: 1600, costUsd: 1,
      });
    }
    expect(JSON.parse(readFileSync(state, "utf8"))).toMatchObject({
      costUsd: 1, cachedTokensIn: 500, workers: { worker1: { cachedTokensIn: 500 } },
    });
    vi.stubEnv("PI_TASK_ID", "another-job");
    const second = hooks(registerDamageControl);
    expect(() => second("before_provider_request", { model: mistral })).toThrow("PI_DAILY_BUDGET_CAP_USD");
    expect(second("tool_call", { toolName: "bash", input: { command: "git status" } }, { model: mistral }).block).toBe(true);
  });

  it("fails closed if the configured daily ledger is malformed", () => {
    const dir = join(ledgers(), "daily");
    mkdirSync(dir);
    vi.stubEnv("PI_DAILY_LEDGER_DIR", dir);
    writeFileSync(join(dir, `daily-spend-${new Date().toISOString().slice(0, 10)}.jsonl`), "broken");
    const call = hooks(registerDamageControl);
    expect(() => call("before_provider_request", { model: mistral })).toThrow("PI_DAILY_BUDGET_CAP_USD");
    expect(() => call("before_provider_request", { model: basalt })).not.toThrow();
  });
});
