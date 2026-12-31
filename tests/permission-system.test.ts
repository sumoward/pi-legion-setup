import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import {
  createAgentSession,
  DefaultResourceLoader,
  SessionManager,
  SettingsManager,
  type ExtensionUIContext,
  type ToolCallEvent,
} from "@earendil-works/pi-coding-agent";
import { afterEach, expect, test, vi } from "vitest";

const extension = fileURLToPath(new URL(
  "../node_modules/@gotgenes/pi-permission-system/src/index.ts",
  import.meta.url,
));
let directory: string | undefined;
let activeSession: Awaited<ReturnType<typeof createAgentSession>>["session"] | undefined;

afterEach(async () => {
  try {
    if (activeSession) {
      try {
        await activeSession.extensionRunner.emit({ type: "session_shutdown", reason: "quit" });
      } finally {
        activeSession.dispose();
        activeSession = undefined;
      }
    }
  } finally {
    if (directory) rmSync(directory, { recursive: true, force: true });
    vi.unstubAllEnvs();
  }
});

async function fixture(permission: object, options: {
  autoApprove?: boolean;
  answers?: Array<"Yes" | "Yes, for this session" | "No" | undefined>;
} = {}) {
  directory = mkdtempSync(join(tmpdir(), "pi-permission-test-"));
  const home = join(directory, "home");
  const cwd = join(directory, "project");
  const agentDir = join(home, "agent");
  const policy = join(agentDir, "extensions", "pi-permission-system", "config.json");
  const skill = join(cwd, "skills", "private-demo", "SKILL.md");
  mkdirSync(dirname(policy), { recursive: true });
  mkdirSync(dirname(skill), { recursive: true });
  writeFileSync(policy, JSON.stringify({ permission }));
  writeFileSync(skill, "---\nname: private-demo\ndescription: Inert test skill\n---\nFixture\n");
  vi.stubEnv("HOME", home);
  vi.stubEnv("USERPROFILE", home);
  vi.stubEnv("PI_CODING_AGENT_DIR", agentDir);
  vi.stubEnv("PI_CODING_AGENT_SESSION_DIR", join(agentDir, "sessions"));

  const settingsManager = SettingsManager.inMemory();
  const loader = new DefaultResourceLoader({
    cwd,
    agentDir,
    settingsManager,
    noExtensions: true,
    additionalExtensionPaths: [extension],
    noSkills: true,
    additionalSkillPaths: [skill],
  });
  await loader.reload();
  expect(loader.getExtensions().errors).toEqual([]);
  const { session } = await createAgentSession({
    cwd,
    agentDir,
    settingsManager,
    resourceLoader: loader,
    sessionManager: SessionManager.inMemory(cwd),
  });
  activeSession = session;
  const runner = session.extensionRunner;
  expect(runner.getFlags().has("auto-approve")).toBe(true);
  if (options.autoApprove) runner.setFlagValue("auto-approve", true);

  const answers = options.answers?.slice();
  const select = vi.fn<ExtensionUIContext["select"]>(async (_title, choices) => {
    expect(answers?.length).toBeGreaterThan(0);
    const answer = answers?.shift();
    if (answer !== undefined) expect(choices).toContain(answer);
    return answer;
  });
  await session.bindExtensions({
    mode: answers ? "rpc" : "print",
    uiContext: answers ? { ...runner.getUIContext(), select } : undefined,
    onError: ({ error }) => { throw new Error(error); },
  });

  let callId = 0;
  return {
    home, cwd, policy, skill, select, loader, runner,
    call: (event: Omit<ToolCallEvent, "type" | "toolCallId">) =>
      runner.emitToolCall({ ...event, type: "tool_call", toolCallId: String(++callId) } as ToolCallEvent),
  };
}

test("ordinary reads pass while explicit denies block without prompting", async () => {
  const { call, select } = await fixture({
    "*": "allow",
    read: { "*blocked.txt": "deny" },
  }, { answers: [] });
  expect(await call({ toolName: "read", input: { path: "ordinary.txt" } })).toEqual({});
  expect(await call({ toolName: "read", input: { path: "blocked.txt" } })).toMatchObject({ block: true });
  expect(select).not.toHaveBeenCalled();
});

test("an ordinary ask can be allowed once, refused, or dismissed", async () => {
  const { call, select } = await fixture({
    "*": "allow",
    write: "ask",
  }, { answers: ["Yes", "No", undefined] });
  const write = () => call({ toolName: "write", input: { path: "notes.txt", content: "fixture" } });
  expect(await write()).toEqual({});
  expect(await write()).toMatchObject({ block: true });
  expect(await write()).toMatchObject({ block: true });
  expect(select).toHaveBeenCalledTimes(3);
});

test("protected policy edits still require a human on every call under auto-approve", async () => {
  const { call, policy, select } = await fixture(
    { "*": "allow", write: "allow" },
    { autoApprove: true, answers: ["Yes, for this session", "No"] },
  );
  const write = () => call({ toolName: "write", input: { path: policy, content: "{}" } });
  expect(await write()).toEqual({});
  expect(await write()).toMatchObject({ block: true });
  expect(select).toHaveBeenCalledTimes(2);
});

test("headless auto-approve answers ordinary asks but refuses a protected policy edit", async () => {
  const { call, policy } = await fixture({
    "*": "allow",
    write: { "*": "ask", "**/pi-permission-system/config.json": "allow" },
  }, { autoApprove: true });
  expect(await call({ toolName: "write", input: { path: "notes.txt", content: "fixture" } })).toEqual({});
  expect(await call({ toolName: "write", input: { path: policy, content: "{}" } })).toMatchObject({ block: true });
});

test("Bash resolves a home directory change and a redirect on cd in their shell directories", async () => {
  const { call, home } = await fixture({
    "*": "allow",
    path_read: { "~/read-denied.txt": "deny" },
    path_write: { "*/project/redirect-denied.txt": "deny" },
  });
  writeFileSync(join(home, "read-denied.txt"), "fixture");
  const bash = (command: string) => call({ toolName: "bash", input: { command } });
  expect(await bash("cat read-denied.txt")).toEqual({});
  expect(await bash("cd ~ && cat read-denied.txt")).toMatchObject({ block: true });
  expect(await bash("cd ~ > redirect-denied.txt")).toMatchObject({ block: true });
  expect(await bash("cd ~ && printf fixture > redirect-denied.txt")).toEqual({});
});

test("a denied skill's files cannot be read directly even with an ordinary read allow", async () => {
  const { call, cwd, loader, runner, skill } = await fixture({
    "*": "allow",
    read: "allow",
    skill: { "private-demo": "deny" },
  });
  const { skills } = loader.getSkills();
  expect(skills.map(({ name }) => name)).toEqual(["private-demo"]);
  await runner.emitBeforeAgentStart({ messageType: "user", prompt: "fixture" }, { cwd, skills });
  expect(await call({ toolName: "read", input: { path: join(cwd, "notes.txt") } })).toEqual({});
  expect(await call({ toolName: "read", input: { path: skill } })).toMatchObject({ block: true });
});
