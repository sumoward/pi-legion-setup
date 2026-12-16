import { describe, expect, test } from "bun:test";
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import registerDamageControl, {
  evaluateToolCall,
  isLeadMutatingBash,
  isRecursiveForcedRm,
  loadDamageControlRules,
  parseSimpleDamageControlYaml,
  readSharedTaskCost,
} from "../extensions/local-templates/damage-control";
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
  test("blocks rm -rf and all split-flag recursive force variants", () => {
    expect(evaluateToolCall({ toolName: "bash", input: { command: "rm -rf /tmp/foo" } }).block).toBe(true);
    expect(evaluateToolCall({ toolName: "bash", input: { command: "rm -r -f /tmp/foo" } }).block).toBe(true);
    expect(evaluateToolCall({ toolName: "bash", input: { command: "rm -f -r /tmp/foo" } }).block).toBe(true);
    expect(evaluateToolCall({ toolName: "bash", input: { command: "rm --force --recursive /tmp/foo" } }).block).toBe(true);
    expect(evaluateToolCall({ toolName: "bash", input: { command: "rm -R --force /tmp/foo" } }).block).toBe(true);
    expect(isRecursiveForcedRm("rm -f single.txt")).toBe(false);
    expect(isRecursiveForcedRm("rm -- -rf")).toBe(false);
  });

  test("blocks git push --force, direct push to main, git clean -fd, and disk tools", () => {
    expect(evaluateToolCall({ toolName: "bash", input: { command: "git push --force origin feat" } }).block).toBe(true);
    expect(evaluateToolCall({ toolName: "bash", input: { command: "git push origin main" } }).block).toBe(true);
    expect(evaluateToolCall({ toolName: "bash", input: { command: "git clean -fd" } }).block).toBe(true);
    expect(evaluateToolCall({ toolName: "bash", input: { command: "dd if=/dev/zero of=/dev/sda" } }).block).toBe(true);
    expect(evaluateToolCall({ toolName: "bash", input: { command: "mkfs.ext4 /dev/sdb1" } }).block).toBe(true);
    expect(evaluateToolCall({ toolName: "powershell", input: { command: "Remove-Item -Recurse -Force C:\\Users\\sumow\\PycharmProjects\\repo" } }).block).toBe(true);
  });

  test("allows pushing a feature branch and running tests", () => {
    expect(evaluateToolCall({ toolName: "bash", input: { command: "git push origin pi/task-001" } }).block).toBe(false);
    expect(evaluateToolCall({ toolName: "bash", input: { command: "bun test" } }).block).toBe(false);
    expect(evaluateToolCall({ toolName: "bash", input: { command: "/usr/bin/env bash -c 'echo ok'" } }).block).toBe(false);
  });

  test("blocks secret-path access on BOTH file tools and bash/powershell commands", () => {
    expect(evaluateToolCall({ toolName: "read", input: { path: ".env" }, cwd: "/repos/app" }).block).toBe(true);
    expect(evaluateToolCall({ toolName: "read", input: { path: "/home/u/.pi/agent/auth.json" }, cwd: "/repos/app" }).block).toBe(true);
    expect(evaluateToolCall({ toolName: "read", input: { path: "credentials-prod.json" }, cwd: "/repos/app" }).block).toBe(true);
    expect(evaluateToolCall({ toolName: "write", input: { path: ".git/config" }, cwd: "/repos/app" }).block).toBe(true);
    expect(evaluateToolCall({ toolName: "write", input: { path: "/etc/hosts" }, cwd: "/repos/app" }).block).toBe(true);
    expect(evaluateToolCall({ toolName: "write", input: { path: "../outside.txt" }, cwd: "/repos/app" }).block).toBe(true);
    expect(evaluateToolCall({ toolName: "write", input: { path: "src/ok.ts" }, cwd: "/repos/app" }).block).toBe(false);

    // Bash / PowerShell secret exfiltration must be blocked
    expect(evaluateToolCall({ toolName: "bash", input: { command: "cat .env" } }).block).toBe(true);
    expect(evaluateToolCall({ toolName: "bash", input: { command: "head -n 5 .env.local" } }).block).toBe(true);
    expect(evaluateToolCall({ toolName: "bash", input: { command: "cat ~/.ssh/id_ed25519" } }).block).toBe(true);
    expect(evaluateToolCall({ toolName: "bash", input: { command: 'cat "$HOME/.pi/agent/auth.json"' } }).block).toBe(true);
    expect(evaluateToolCall({ toolName: "bash", input: { command: "grep API_KEY credentials.json" } }).block).toBe(true);
    expect(evaluateToolCall({ toolName: "powershell", input: { command: "Get-Content C:\\secrets\\prod.key" } }).block).toBe(true);
  });

  test("loads custom rules dynamically from config/damage-control-rules.yaml", () => {
    const repoYaml = path.resolve(import.meta.dir, "../config/damage-control-rules.yaml");
    const parsed = parseSimpleDamageControlYaml(fs.readFileSync(repoYaml, "utf8"));
    expect(parsed.blockedBashPatterns.length).toBeGreaterThanOrEqual(10);
    expect(parsed.readDenyGlobs).toContain("**/credentials*.json");
    expect(parsed.writeDenyGlobs).toContain("**/.git/config");

    const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "pi-dc-rules-"));
    try {
      const customPath = path.join(tmpDir, "rules.yaml");
      fs.writeFileSync(
        customPath,
        [
          "version: 1",
          "blocked_bash_patterns:",
          "  - pattern: '\\bcustom-danger-tool\\b'",
          '    reason: "Custom rule blocked danger tool."',
          "protected_paths_read_deny:",
          '  - "**/vault.db"',
          "protected_paths_write_deny:",
          '  - "**/LOCKED.txt"',
        ].join("\n"),
        "utf8"
      );
      const loaded = loadDamageControlRules(customPath);
      expect(evaluateToolCall({ toolName: "bash", input: { command: "custom-danger-tool --go" } }, { rules: loaded }).block).toBe(true);
      expect(evaluateToolCall({ toolName: "read", input: { path: "sub/vault.db" }, cwd: tmpDir }, { rules: loaded }).block).toBe(true);
      expect(evaluateToolCall({ toolName: "write", input: { path: "LOCKED.txt" }, cwd: tmpDir }, { rules: loaded }).block).toBe(true);
    } finally {
      fs.rmSync(tmpDir, { recursive: true, force: true });
    }
  });

  test("enforces strict read/delegate-only lead mode when PI_ROLE=lead and PI_LEAD_STRICT=1", () => {
    // Allowed orchestration and read-only inspection commands
    expect(isLeadMutatingBash('~/pi-swarm.sh delegate worker1 "Build cli.py and write tests"')).toBe(false);
    expect(isLeadMutatingBash("~/pi-swarm.sh peek worker1 60")).toBe(false);
    expect(isLeadMutatingBash('~/pi-swarm.sh job-done my-task "Ready for Brian"')).toBe(false);
    expect(isLeadMutatingBash("git diff main..pi/task-worker1")).toBe(false);
    expect(isLeadMutatingBash("git status > /dev/null 2>&1")).toBe(false);
    expect(isLeadMutatingBash("python3 -m unittest discover -v")).toBe(false);

    // Blocked file-mutating shell commands in strict lead
    expect(isLeadMutatingBash('echo "print(1)" > app.py')).toBe(true);
    expect(isLeadMutatingBash("cat foo | tee app.py")).toBe(true);
    expect(isLeadMutatingBash("sed -i 's/old/new/' app.py")).toBe(true);
    expect(isLeadMutatingBash("touch app.py")).toBe(true);
    expect(isLeadMutatingBash('git commit -m "lead solo"')).toBe(true);

    expect(
      evaluateToolCall({ toolName: "bash", input: { command: 'echo "x" > app.py' } }, { role: "lead", leadStrict: true }).block
    ).toBe(true);
    expect(
      evaluateToolCall({ toolName: "write", input: { path: "app.py" }, cwd: "/code/app" }, { role: "lead", leadStrict: true }).block
    ).toBe(true);
    expect(
      evaluateToolCall({ toolName: "bash", input: { command: '~/pi-swarm.sh delegate worker1 "Create app.py"' } }, { role: "lead", leadStrict: true }).block
    ).toBe(false);
  });

  test("enforces $0 budget cap (PI_BUDGET_CAP_USD=0) while allowing $0 local Ollama", () => {
    const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "pi-dc-zero-"));
    const prevCap = process.env.PI_BUDGET_CAP_USD;
    const prevTask = process.env.PI_TASK_ID;
    const prevLedger = process.env.PI_COST_LEDGER_PATH;
    const prevSwarm = process.env.PI_SWARM_DIR;

    try {
      process.env.PI_BUDGET_CAP_USD = "0";
      process.env.PI_TASK_ID = "free-task";
      process.env.PI_COST_LEDGER_PATH = path.join(tmpDir, "cost-ledger.jsonl");
      process.env.PI_SWARM_DIR = tmpDir;

      const handlers: Record<string, (...args: any[]) => any> = {};
      registerDamageControl({
        on: (ev, fn) => {
          handlers[ev] = fn;
        },
      });

      // Local Ollama is allowed at $0.00
      expect(() =>
        handlers.before_provider_request({ model: { provider: "ollama", id: "qwen3.5:9b" } })
      ).not.toThrow();
      handlers.turn_end({
        message: { role: "assistant", provider: "ollama", model: "qwen3.5:9b", usage: { totalTokens: 500, cost: { total: 0 } } },
      });
      expect(handlers.tool_call({ toolName: "bash", input: { command: "bun test" } })).toBeUndefined();

      // Paid cloud provider request is hard-blocked at $0.00 cap
      expect(() =>
        handlers.before_provider_request({ model: { provider: "moonshot", id: "kimi-k3.1-pro" } })
      ).toThrow(/Budget cap is \$0\.00/);

      // Any paid spend > 0 also blocks subsequent tool calls when cap is 0
      handlers.turn_end({
        message: { role: "assistant", provider: "moonshot", model: "kimi-k3.1-pro", usage: { totalTokens: 200, cost: { total: 0.002 } } },
      });
      const blocked = handlers.tool_call({ toolName: "bash", input: { command: "bun test" } });
      expect(blocked?.block).toBe(true);
      expect(blocked?.reason).toContain("Budget cap reached");
    } finally {
      if (prevCap === undefined) delete process.env.PI_BUDGET_CAP_USD;
      else process.env.PI_BUDGET_CAP_USD = prevCap;
      if (prevTask === undefined) delete process.env.PI_TASK_ID;
      else process.env.PI_TASK_ID = prevTask;
      if (prevLedger === undefined) delete process.env.PI_COST_LEDGER_PATH;
      else process.env.PI_COST_LEDGER_PATH = prevLedger;
      if (prevSwarm === undefined) delete process.env.PI_SWARM_DIR;
      else process.env.PI_SWARM_DIR = prevSwarm;
      fs.rmSync(tmpDir, { recursive: true, force: true });
    }
  });

  test("persists cost ledger and shares task spend across lead and worker2 via .swarm/<task>.json", () => {
    const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "pi-dc-shared-"));
    const swarmDir = path.join(tmpDir, "swarm");
    const repoDir = path.join(tmpDir, "repo");
    fs.mkdirSync(swarmDir, { recursive: true });
    fs.mkdirSync(path.join(repoDir, ".swarm"), { recursive: true });

    const taskId = "shared-cap-task";
    const initialState = {
      version: 2,
      id: taskId,
      repo: repoDir,
      cost: 0,
      budget: 0.5,
      workers: {
        lead: { cost: 0, updated_at: "" },
        worker2: { cost: 0, updated_at: "" },
      },
      updated_at: "",
    };
    fs.writeFileSync(path.join(swarmDir, `${taskId}.json`), JSON.stringify(initialState, null, 2), "utf8");
    fs.writeFileSync(path.join(repoDir, ".swarm", `${taskId}.json`), JSON.stringify(initialState, null, 2), "utf8");

    const prevEnv = {
      PI_BUDGET_CAP_USD: process.env.PI_BUDGET_CAP_USD,
      PI_TASK_ID: process.env.PI_TASK_ID,
      PI_ROLE: process.env.PI_ROLE,
      PI_SWARM_DIR: process.env.PI_SWARM_DIR,
      PI_COST_LEDGER_PATH: process.env.PI_COST_LEDGER_PATH,
    };

    try {
      const ledgerPath = path.join(tmpDir, "cost-ledger.jsonl");
      process.env.PI_BUDGET_CAP_USD = "0.50";
      process.env.PI_TASK_ID = taskId;
      process.env.PI_SWARM_DIR = swarmDir;
      process.env.PI_COST_LEDGER_PATH = ledgerPath;

      // Simulate Lead spending $0.35
      process.env.PI_ROLE = "lead";
      const leadHandlers: Record<string, (...args: any[]) => any> = {};
      registerDamageControl({ on: (ev, fn) => { leadHandlers[ev] = fn; } });
      leadHandlers.turn_end({
        message: { role: "assistant", provider: "moonshot", model: "kimi-k3.1-pro", usage: { input: 1000, output: 500, totalTokens: 1500, cost: { total: 0.35 } } },
      });

      expect(readSharedTaskCost(taskId, repoDir)).toBeCloseTo(0.35, 5);
      const mirrorAfterLead = JSON.parse(fs.readFileSync(path.join(repoDir, ".swarm", `${taskId}.json`), "utf8"));
      expect(mirrorAfterLead.cost).toBeCloseTo(0.35, 5);
      expect(mirrorAfterLead.workers.lead.cost).toBeCloseTo(0.35, 5);

      // Simulate Worker2 in a separate process spending $0.20 (combined = $0.55 >= $0.50 cap)
      process.env.PI_ROLE = "worker2";
      const w2Handlers: Record<string, (...args: any[]) => any> = {};
      registerDamageControl({ on: (ev, fn) => { w2Handlers[ev] = fn; } });
      w2Handlers.turn_end({
        message: { role: "assistant", provider: "moonshot", model: "kimi-k3.1-pro", usage: { totalTokens: 900, cost: { total: 0.2 } } },
      });

      const finalState = JSON.parse(fs.readFileSync(path.join(swarmDir, `${taskId}.json`), "utf8"));
      expect(finalState.cost).toBeCloseTo(0.55, 5);
      expect(finalState.workers.worker2.cost).toBeCloseTo(0.2, 5);

      // Both lead and worker2 now see shared spend >= $0.50 and block tool calls
      expect(leadHandlers.tool_call({ toolName: "bash", input: { command: "git status" } })?.block).toBe(true);
      expect(w2Handlers.tool_call({ toolName: "bash", input: { command: "git status" } })?.block).toBe(true);

      // Verify JSONL ledger has both records
      const ledgerLines = fs.readFileSync(ledgerPath, "utf8").trim().split("\n").map((l) => JSON.parse(l));
      expect(ledgerLines.length).toBe(2);
      expect(ledgerLines[0].role).toBe("lead");
      expect(ledgerLines[1].role).toBe("worker2");
    } finally {
      for (const [k, v] of Object.entries(prevEnv)) {
        if (v === undefined) delete process.env[k];
        else process.env[k] = v;
      }
      fs.rmSync(tmpDir, { recursive: true, force: true });
    }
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
