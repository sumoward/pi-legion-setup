import { expect, mock, test } from "bun:test";
import { RefreshCache } from "./refresh-cache.ts";
import { captureSwarmFromRemote, dispatchWithReceipt, type ConnectionSettings } from "./server.ts";

const settings: ConnectionSettings = {
  mode: "local-wsl", wslDistro: "Ubuntu", wslUser: "tester", sshHost: "",
  tmuxSession: "test", autoRefreshSec: 60, defaultRepo: "~/code", budgetCapUsd: 0,
  ollamaUrl: "http://127.0.0.1:11434", freeMode: true, speakReplies: false,
};

test("same-key refreshes coalesce and reuse a value until TTL, not across sessions or modes", async () => {
  let time = 0;
  const cache = new RefreshCache<number>(2000, () => time);
  let loads = 0;
  const load = async () => ++loads;
  const first = cache.read("pi/full", load);
  expect(cache.read("pi/full", load)).toBe(first);
  expect(await first).toBe(1);
  time = 1999;
  expect(await cache.read("pi/full", load)).toBe(1);
  expect(await cache.read("pi/metadata", load)).toBe(2);
  expect(await cache.read("other/full", load)).toBe(3);
  time = 2000;
  expect(await cache.read("pi/full", load)).toBe(4);
});

test("a stale refresh cannot populate the cache after a mutation", async () => {
  const cache = new RefreshCache<string>();
  let finish!: (value: string) => void;
  const stale = cache.read("pi", () => new Promise((resolve) => { finish = resolve; }));
  await Promise.resolve();
  await cache.mutate(async () => {
    expect(await cache.read("pi", async () => "during mutation")).toBe("during mutation");
  });
  expect(await cache.read("pi", async () => "new")).toBe("new");
  finish("old");
  expect(await stale).toBe("old");
  expect(await cache.read("pi", async () => "unexpected")).toBe("new");
});

test("failed reads retry and even a failed mutation invalidates cached observations", async () => {
  const cache = new RefreshCache<string>();
  await expect(cache.read("pi", async () => { throw new Error("offline"); })).rejects.toThrow("offline");
  expect(await cache.read("pi", async () => "reconnected")).toBe("reconnected");
  await expect(cache.mutate(async () => { throw new Error("send failed"); })).rejects.toThrow("send failed");
  expect(await cache.read("pi", async () => "after failure")).toBe("after failure");
});

test("metadata retains the pane role without requesting or analyzing its 200-line history", async () => {
  const mark = "__PISWARM_DELIM_9F3A__";
  const run = mock(async (_settings: ConnectionSettings, script: string) => {
    const paneOutput = script.includes("tmux capture-pane") ? "example pane output\n" : "";
    const stdout = "SESSION_RUNNING:1\nPANE_META|%42|wall|lead|pi|/home/tester/code|1|lead\n"
      + `${mark}:PANE_START:lead:%42\n${paneOutput}${mark}:PANE_END:lead\n`;
    return { ok: true, code: 0, stdout, stderr: "", timedOut: false };
  });
  const metadata = await captureSwarmFromRemote(settings, { includePaneContent: false, run });
  expect(run.mock.calls[0][1]).not.toContain("tmux capture-pane");
  expect(metadata.panes[0]).toMatchObject({ role: "lead", found: true, paneId: "%42", content: "", busyStatus: "unknown" });
  const full = await captureSwarmFromRemote(settings, { run });
  expect(run.mock.calls[1][1]).toContain("tmux capture-pane");
  expect(full.panes[0]).toMatchObject({ role: "lead", found: true, paneId: "%42", content: "example pane output" });
});

test("metadata-only refresh can represent a stopped session without inventing panes", async () => {
  const run = async () => ({ ok: true, code: 0, stdout: "SESSION_RUNNING:0\n", stderr: "", timedOut: false });
  const result = await captureSwarmFromRemote(settings, { includePaneContent: false, run });
  expect(result.sessionRunning).toBe(false);
  expect(result.panes.some((pane) => pane.found)).toBe(false);
});

test("dispatch retries always execute live before and after captures around the send", async () => {
  let receipts = 0;
  const run = mock(async (_settings: ConnectionSettings, script: string) => {
    const send = script.indexOf('tmux send-keys -t "$PANE_ID" -l "$TASK"');
    const before = script.indexOf("BEFORE_HASH=");
    const after = script.indexOf("AFTER_CONTENT=");
    expect(before).toBeGreaterThan(0);
    expect(send).toBeGreaterThan(before);
    expect(after).toBeGreaterThan(send);
    expect(script.match(/="\$\(pane_capture 60\)"/g)).toHaveLength(2);
    const stdout = `SENT_OK:%42\nHASH_BEFORE:a\nHASH_AFTER:b\n${++receipts}\n`;
    return { ok: true, code: 0, stdout, stderr: "", timedOut: false };
  });
  const first = await dispatchWithReceipt(settings, "lead", "test input", "keep", run);
  const second = await dispatchWithReceipt(settings, "lead", "test input", "keep", run);
  expect(run).toHaveBeenCalledTimes(2);
  expect(first.res.stdout).not.toBe(second.res.stdout);
});
