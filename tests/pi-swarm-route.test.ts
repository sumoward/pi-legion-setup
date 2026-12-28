import { afterAll, describe, expect, it, vi } from "vitest";
import { chmodSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const stdout = vi.hoisted(() => ({ text: "", errors: [] as string[] }));
vi.mock("node:fs", async (original) => {
  const fs = await original<typeof import("node:fs")>();
  return {
    ...fs,
    writeSync: (fd: number, data: any, offset: number) => {
      if (fd !== 1) return fs.writeSync(fd, data, offset);
      const code = stdout.errors.shift();
      if (code) throw Object.assign(new Error(code), { code });
      const chunk = data.subarray(offset, offset + 7);
      stdout.text += chunk;
      return chunk.length;
    },
  };
});

const dir = mkdtempSync(join(tmpdir(), "pi-route-"));
const ssh = join(dir, "ssh");

function fakeSsh(body: string) {
  writeFileSync(ssh, `#!/bin/sh\nprintf '%s\\n' "$@" > '${dir}/args'\ncat > '${dir}/stdin'\n${body}\n`);
  chmodSync(ssh, 0o755);
}

async function load(mode = "tui") {
  process.env.PI_SSH_BIN = ssh;
  const sent: string[] = [];
  const saved: any[] = [];
  let onInput: any;
  const mod = await import("../extensions/dell/pi-swarm-route");
  mod.default({
    on: (_name: string, handler: any) => (onInput = handler),
    sendMessage: (message: any) => sent.push(message.content),
  });
  const sessionManager = { appendMessage: (message: any) => saved.push(message) };
  const ctx = { hasUI: mode === "tui", mode, ui: { setStatus() {}, notify() {} }, sessionManager };
  return { sent, saved, input: (text: string, extra = {}) => onInput({ text, source: "interactive", ...extra }, ctx) };
}

afterAll(() => rmSync(dir, { recursive: true, force: true }));

describe.skipIf(process.platform === "win32")("Dell pi-swarm-route extension", () => {
  it("sends the prompt on stdin, not argv, and shows the labelled answer", async () => {
    fakeSsh("echo '[handled by: Pi Swarm lead in Herdr, basalt/qwen4]'; echo hi");
    const { sent, input } = await load();
    const prompt = "fix \"this\"; rm -rf $(pwd)";
    expect(await input(prompt)).toEqual({ action: "handled" });
    expect(readFileSync(join(dir, "stdin"), "utf8")).toBe(prompt);
    expect(readFileSync(join(dir, "args"), "utf8")).not.toContain("rm -rf");
    expect(sent).toEqual([`> ${prompt}\n\n[handled by: Pi Swarm lead in Herdr, basalt/qwen4]\nhi`]);
  });

  it("records the prompt as a user message so Pi saves the session", async () => {
    fakeSsh("echo '[handled by: x]'");
    const { saved, input } = await load();
    await input("keep me");
    expect(saved).toMatchObject([{ role: "user", content: "keep me" }]);
  });

  it("writes the answer to stdout in print mode", async () => {
    fakeSsh("echo '[handled by: x]'; echo hi");
    const { sent, input } = await load("print");
    await input("x");
    expect(stdout.text).toBe("[handled by: x]\nhi\n");
    expect(sent).toEqual(["> x\n\n[handled by: x]\nhi"]);
  });

  it("keeps the prompt handled when stdout is full or closed", async () => {
    fakeSsh("echo '[handled by: x]'; echo hi");
    const { input } = await load("print");
    stdout.text = "";
    stdout.errors = ["EAGAIN"];
    expect(await input("x")).toEqual({ action: "handled" });
    expect(stdout.text).toBe("[handled by: x]\nhi\n");
    stdout.errors = ["EPIPE"];
    expect(await input("x")).toEqual({ action: "handled" });
  });

  it("sends answers and refusals as events, not raw stdout, in json mode", async () => {
    fakeSsh("echo '[handled by: x]'");
    const { sent, input } = await load("json");
    stdout.text = "";
    await input("x");
    await input("y", { images: [{}] });
    expect(stdout.text).toBe("");
    expect(sent).toEqual(["> x\n\n[handled by: x]", expect.stringContaining("images cannot be sent")]);
  });

  it("shows a labelled fallback answer even when the remote exits non-zero", async () => {
    fakeSsh("echo '[not handled: fallback also failed]'; exit 1");
    const { sent, input } = await load();
    await input("x");
    expect(sent[0]).toContain("[not handled: fallback also failed]");
  });

  it("says so when the Legion cannot be reached", async () => {
    fakeSsh("echo 'ssh: connect timed out' >&2; exit 255");
    const { sent, input } = await load();
    await input("x");
    expect(sent[0]).toContain("[not handled: no answer from the Legion");
    expect(sent[0]).toContain("connect timed out");
  });

  it("leaves commands and extension input local", async () => {
    const { input } = await load();
    for (const text of ["/model", "!ls", "  "]) {
      expect(await input(text)).toEqual({ action: "continue" });
    }
    expect(await input("x", { source: "extension" })).toEqual({ action: "continue" });
  });
});
