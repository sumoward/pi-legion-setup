import { describe, expect, test } from "bun:test";
import { parseVoiceCommand, postAudioToTranscription, transcribeOrTyping } from "./voice.ts";

describe("voiceCommandParser", () => {
  test.each([
    ["send to worker one, run pytest", "worker1", "run pytest"],
    ["send to worker two: review the diff", "worker2", "review the diff"],
    ["send to worker 1 run pytest", "worker1", "run pytest"],
    ["pass to worker 2, check git status", "worker2", "check git status"],
    ["route to lead, plan the fix", "lead", "plan the fix"],
    ["tell shell, run bun test", "shell", "run bun test"],
    ["worker one, run pytest and summarize failures", "worker1", "run pytest and summarize failures"],
    ["worker two review README", "worker2", "review README"],
    ["lead: review diff", "lead", "review diff"],
    ["shell, run tests", "shell", "run tests"],
    ["ops, check GPU temperature", "ops", "check GPU temperature"],
  ])("routes %s", (input: string, target: string, task: string) => {
    const r = parseVoiceCommand(input);
    expect(r.kind).toBe("dispatch");
    expect(r.target as string).toBe(target);
    expect(r.task).toBe(task);
    expect(r.matchedPrefix).toBe(true);
    expect(r.rawInput).toBe(input);
  });

  test("task text is preserved verbatim after the role", () => {
    const r = parseVoiceCommand("send to worker one, fix the send to worker two bug");
    expect(r.target).toBe("worker1");
    expect(r.task).toBe("fix the send to worker two bug");
  });

  test("free mode on/off/toggle", () => {
    expect(parseVoiceCommand("free mode on").freeMode).toBe(true);
    expect(parseVoiceCommand("turn free mode off", { currentFreeMode: true }).freeMode).toBe(false);
    expect(parseVoiceCommand("free mode", { currentFreeMode: true }).freeMode).toBe(false);
    expect(parseVoiceCommand("free mode on").kind).toBe("free-mode");
  });

  test("stop", () => {
    expect(parseVoiceCommand("stop").kind).toBe("stop");
    expect(parseVoiceCommand("stop listening").kind).toBe("stop");
  });

  test("no prefix falls back with task intact; empty is none", () => {
    const r = parseVoiceCommand("summarize git log", { fallbackTarget: "worker2" });
    expect(r).toMatchObject({ kind: "dispatch", target: "worker2", task: "summarize git log", matchedPrefix: false });
    expect(parseVoiceCommand("  ").kind).toBe("none");
  });
});

describe("postAudioToTranscription", () => {
  test("posts binary FormData file field and reads data.text", async () => {
    let seenUrl = "";
    let seenBody: unknown = null;
    const fetchFn = (async (url: string, init: RequestInit) => {
      seenUrl = url;
      seenBody = init.body;
      return new Response(JSON.stringify({ text: " worker one, run tests " }), { status: 200 });
    }) as unknown as typeof fetch;
    const blob = new Blob(["fake-audio-bytes"], { type: "audio/webm" });
    const text = await postAudioToTranscription(blob, { fetchFn });
    expect(text).toBe("worker one, run tests");
    expect(seenUrl).toBe("http://127.0.0.1:8765/v1/audio/transcriptions");
    expect(seenBody).toBeInstanceOf(FormData);
    const file = (seenBody as FormData).get("file") as File;
    expect(file).toBeInstanceOf(Blob);
    expect(await file.text()).toBe("fake-audio-bytes");
    expect((seenBody as FormData).get("model")).toBe("large-v3-turbo");
  });

  test("falls back to CPU Whisper only when the default GPU one is unreachable", async () => {
    const seen: string[] = [];
    const fetchFn = (async (url: string) => {
      seen.push(url);
      if (url.includes(":8765")) throw new TypeError("connection refused");
      return new Response(JSON.stringify({ text: "from cpu" }), { status: 200 });
    }) as unknown as typeof fetch;
    expect(await postAudioToTranscription(new Blob(["x"]), { fetchFn })).toBe("from cpu");
    expect(seen.map((url) => new URL(url).port)).toEqual(["8765", "8766"]);
    const endpoint = "http://127.0.0.1:8765/v1/audio/transcriptions";
    await expect(postAudioToTranscription(new Blob(["x"]), { endpoint, fetchFn })).rejects.toThrow("refused");
  });

  test("refuses non-localhost endpoint (no cloud in Free Mode)", async () => {
    await expect(
      postAudioToTranscription(new Blob(["x"]), { endpoint: "https://api.openai.com/v1/audio/transcriptions" })
    ).rejects.toThrow("non-localhost");
  });

  test("typing fallback wins and survives Whisper failure", async () => {
    expect(await transcribeOrTyping(new Blob(["x"]), " typed task ")).toBe("typed task");
    const fail = (async () => new Response("no", { status: 500 })) as unknown as typeof fetch;
    expect(await transcribeOrTyping(new Blob(["x"]), "", { fetchFn: fail })).toBe("");
    expect(await transcribeOrTyping(null, "")).toBe("");
  });
});
