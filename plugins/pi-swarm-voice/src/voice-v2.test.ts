import { describe, expect, test } from "bun:test";
import * as fs from "node:fs";
import * as path from "node:path";
import {
  MODEL_OPTIONS,
  captureSwarmFromRemote,
  computeWhisperPolicy,
  defaultSettings,
  dispatchWithReceipt,
  fetchBasaltStatus,
  parseVoiceCommand,
  postAudioToTranscription,
} from "./server.ts";

describe("Pi Swarm Voice v2.0 defaults & Basalt Qwen4 VRAM guard", () => {
  test("defaults to Herdr backend, pi-swarm workspace, Basalt Qwen4 URL, and Whisper OFF", () => {
    const s = defaultSettings();
    expect(s.backend).toBe("herdr");
    expect(s.herdrWorkspace).toBe("pi-swarm");
    expect(s.basaltUrl).toBe("http://127.0.0.1:8080");
    expect(s.whisperEnabled).toBe(false);
    expect(MODEL_OPTIONS.some((m) => m.id === "basalt/qwen4")).toBe(true);
  });

  test("fetchBasaltStatus detects qwen4 on localhost and refuses non-localhost URLs", async () => {
    const ok = await fetchBasaltStatus("http://127.0.0.1:8080", async () =>
      new Response(JSON.stringify({ data: [{ id: "qwen4" }] }), { status: 200 })
    );
    expect(ok.reachable).toBe(true);
    expect(ok.qwen4Loaded).toBe(true);
    expect(ok.models).toEqual(["qwen4"]);

    const refused = await fetchBasaltStatus("http://10.0.0.5:8080");
    expect(refused.reachable).toBe(false);
    expect(refused.error).toContain("Refusing non-localhost Basalt URL");
  });

  test("Whisper stays OFF while Basalt Qwen4 is serving (even if whisperEnabled=true)", () => {
    const policy = computeWhisperPolicy(
      { reachable: true, url: "http://127.0.0.1:8080", models: ["qwen4"], qwen4Loaded: true, error: "" },
      true
    );
    expect(policy.basaltServing).toBe(true);
    expect(policy.enabled).toBe(false);
    expect(policy.allowGpuWhisper).toBe(false);
    expect(policy.reason).toContain("Whisper OFF while Basalt Qwen4 is serving");
  });

  test("postAudioToTranscription refuses Whisper upload when basaltServing is true", async () => {
    const blob = new Blob(["fake-audio"], { type: "audio/webm" });
    await expect(postAudioToTranscription(blob, { basaltServing: true })).rejects.toThrow(
      /Whisper disabled while Basalt Qwen4 is serving/
    );
  });

  test("parseVoiceCommand routes worker 3 / worker three / w3 to worker3", () => {
    expect(parseVoiceCommand("worker three, run the build")).toMatchObject({
      kind: "dispatch",
      target: "worker3",
      task: "run the build",
      matchedPrefix: true,
    });
    expect(parseVoiceCommand("send to w3: check logs")).toMatchObject({
      kind: "dispatch",
      target: "worker3",
      task: "check logs",
      matchedPrefix: true,
    });
  });
});

describe("Pi Swarm Voice v2.0 Herdr-default + tmux-fallback transport", () => {
  test("captureSwarmFromRemote scripts Herdr-first and parses BACKEND_USED:herdr", async () => {
    let seenScript = "";
    const snap = await captureSwarmFromRemote(defaultSettings(), {
      includePaneContent: false,
      run: async (_settings, script) => {
        seenScript = script;
        return {
          ok: true,
          code: 0,
          timedOut: false,
          stderr: "",
          stdout: [
            "BACKEND_USED:herdr",
            "SESSION_RUNNING:1",
            "PANE_META|w1:p1|pi-swarm|lead|pi|/home/sumow/code|1|lead",
            "__PISWARM_DELIM_9F3A__:PANE_START:lead:w1:p1",
            "__PISWARM_DELIM_9F3A__:PANE_END:lead",
          ].join("\n"),
        };
      },
    });
    expect(seenScript).toContain("herdr_list_workspace_panes");
    expect(seenScript).toContain("PREFERRED_BACKEND='herdr'");
    expect(snap.activeBackend).toBe("herdr");
    expect(snap.sessionRunning).toBe(true);
    expect(snap.panes.find((p) => p.role === "lead")?.paneId).toBe("w1:p1");
  });

  test("captureSwarmFromRemote reports tmux when Herdr falls back to tmux", async () => {
    const snap = await captureSwarmFromRemote(defaultSettings(), {
      includePaneContent: false,
      run: async () => ({
        ok: true,
        code: 0,
        timedOut: false,
        stderr: "",
        stdout: [
          "BACKEND_USED:tmux",
          "SESSION_RUNNING:1",
          "PANE_META|%1|wall|lead|pi|/home/sumow/code|1|lead",
          "__PISWARM_DELIM_9F3A__:PANE_START:lead:%1",
          "__PISWARM_DELIM_9F3A__:PANE_END:lead",
        ].join("\n"),
      }),
    });
    expect(snap.activeBackend).toBe("tmux");
    expect(snap.sessionRunning).toBe(true);
  });

  test("dispatchWithReceipt generates Herdr-first script with tmux fallback", async () => {
    let seenScript = "";
    const { res } = await dispatchWithReceipt(
      defaultSettings(),
      "lead",
      "run unit tests",
      "basalt/qwen4",
      async (_settings, script) => {
        seenScript = script;
        return {
          ok: true,
          code: 0,
          timedOut: false,
          stderr: "",
          stdout: "BACKEND_USED:herdr\nSENT_OK:w1:p1\nHASH_BEFORE:aaa\nHASH_AFTER:bbb\n__VERIFY_PANE_7E2C__\nrun unit tests",
        };
      }
    );
    expect(res.ok).toBe(true);
    expect(seenScript).toContain("herdr_resolve_role_pane");
    expect(seenScript).toContain('agent prompt "$HPANE_ID"');
    expect(seenScript).toContain('tmux send-keys -t "$PANE_ID"');
  });
});

describe("Pi Swarm Voice v2.0 visible mic/save/send confirmation UI", () => {
  test("build.ts renders visible aria-live #voiceFeedbackBanner and Herdr/Basalt controls", () => {
    const buildSrc = fs.readFileSync(path.join(import.meta.dir, "../build.ts"), "utf-8");
    expect(buildSrc).toContain('id="voiceFeedbackBanner"');
    expect(buildSrc).toContain('role="status" aria-live="polite"');
    expect(buildSrc).toContain('id="setBackend"');
    expect(buildSrc).toContain('id="setHerdrWorkspace"');
    expect(buildSrc).toContain('id="setBasalt"');
    expect(buildSrc).toContain('data-target="worker3"');
  });

  test("client.ts updates #voiceFeedbackBanner visibly on mic, send, and save events", () => {
    const clientSrc = fs.readFileSync(path.join(import.meta.dir, "./client.ts"), "utf-8");
    expect(clientSrc).toContain("function setVoiceFeedback(");
    expect(clientSrc).toContain("Mic LIVE");
    expect(clientSrc).toContain("SENT & CONFIRMED");
    expect(clientSrc).toContain("Settings saved");
  });
});
