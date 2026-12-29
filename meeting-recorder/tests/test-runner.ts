#!/usr/bin/env tsx
/** Behaviour tests. Whisper HTTP is stubbed via injected fetchFn; no simulation in production code. */
import assert from "node:assert";
import fs from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { PassThrough } from "node:stream";
import { createServer } from "node:http";
import { WhisperProcessor } from "../src/whisper-processor.js";
import { OutputFormatter } from "../src/output-formatter.js";
import { BatchProcessor, isAudioFile } from "../src/batch-processor.js";
import { ActionItemExtractor } from "../src/action-item-extractor.js";
import { HashDedupeQueue } from "../src/hash-dedupe-queue.js";
import { MeetingRecorderSystem, processTranscriptForOutput, runConsentFlow } from "../src/index.js";
import { ConsentDialog } from "../src/consent-dialog.js";
import { testDedupeBeforeWhisper } from "./dedupe-before-whisper.test.js";

let passed = 0, failed = 0;
async function test(name: string, fn: () => Promise<void> | void) {
  try { await fn(); passed++; console.log(`ok - ${name}`); }
  catch (e) { failed++; console.log(`FAIL - ${name}: ${e instanceof Error ? e.message : e}`); }
}

const tmp = await fs.mkdtemp(path.join(os.tmpdir(), "p5-"));
const audioPath = path.join(tmp, "clip.wav");
await fs.writeFile(audioPath, Buffer.from([0x52, 0x49, 0x46, 0x46, 1, 2, 3, 255, 254]));
process.env.MEETING_TRANSCRIPTION_CONSENT = "yes";

await test("consent requires explicit confirmation and denies blank, timeout, and EOF", async () => {
  delete process.env.MEETING_TRANSCRIPTION_CONSENT;
  try {
    for (const [answer, expected] of [["yes\n", "yes"], ["n\n", ""], ["yesterday\n", ""], ["\n", ""], [null, ""]] as const) {
      const input = Object.assign(new PassThrough(), { isTTY: true });
      const output = new PassThrough();
      const dialog = new ConsentDialog(input, output);
      const result = dialog.waitForConfirmation("Allow this upload?", 20);
      if (answer !== null) input.end(answer);
      assert.match(output.read()?.toString() ?? "", /Allow this upload\? \[y\/N\]/);
      assert.equal(await result, expected);
      input.destroy();
      output.destroy();
    }
    const eof = Object.assign(new PassThrough(), { isTTY: true });
    const result = new ConsentDialog(eof, new PassThrough()).waitForConfirmation();
    eof.end();
    assert.equal(await result, "");
    await assert.rejects(runConsentFlow(new ConsentDialog(new PassThrough())), /Transcription consent is required/);
  } finally {
    process.env.MEETING_TRANSCRIPTION_CONSENT = "yes";
  }
});

await test("unconsented batch and standalone requests never reach Whisper", async () => {
  delete process.env.MEETING_TRANSCRIPTION_CONSENT;
  try {
    let uploads = 0;
    const whisper = new WhisperProcessor({
      consentDialog: new ConsentDialog(new PassThrough()),
      fetchFn: async () => { uploads++; return Response.json({ text: "speech" }); },
    });
    await assert.rejects(whisper.processFile(audioPath), /Transcription consent is required/);
    const dir = path.join(tmp, "unconsented");
    await fs.mkdir(dir);
    await fs.copyFile(audioPath, path.join(dir, "clip.wav"));
    const outputDirectory = path.join(tmp, "unconsented-out");
    const batch = new BatchProcessor({ watchDirectories: [dir], outputDirectory, whisper });
    await assert.rejects(batch.processWatchDirectories(), /Transcription consent is required/);
    assert.equal(uploads, 0);
    assert.deepEqual(await fs.readdir(outputDirectory), []);
  } finally {
    process.env.MEETING_TRANSCRIPTION_CONSENT = "yes";
  }
});

await test("a later recorder scan requires fresh consent for a new recording", async () => {
  delete process.env.MEETING_TRANSCRIPTION_CONSENT;
  try {
    const dir = path.join(tmp, "consent-rescan");
    await fs.mkdir(dir);
    const first = path.join(dir, "first.wav");
    await fs.copyFile(audioPath, first);
    let prompts = 0;
    const consentDialog = new ConsentDialog();
    consentDialog.waitForConfirmation = async () => ++prompts === 1 ? "yes" : "";
    const uploads: string[] = [];
    const whisper = new WhisperProcessor({
      consentDialog,
      fetchFn: async (_url, init) => {
        uploads.push(((init?.body as FormData).get("file") as File).name);
        return Response.json({ text: "speech" });
      },
    });
    const outputDirectory = path.join(tmp, "consent-rescan-out");
    const recorder = new MeetingRecorderSystem({ watchDirectories: [dir], outputDirectory, whisper });
    assert.equal((await recorder.processWatchDirectories()).processedFiles, 1);
    await fs.unlink(first);
    await fs.copyFile(audioPath, path.join(dir, "later.wav"));
    await assert.rejects(recorder.processWatchDirectories(), /Transcription consent is required/);
    assert.equal(prompts, 2);
    assert.deepEqual(uploads, ["first.wav"]);
    assert.deepEqual((await fs.readdir(outputDirectory)).sort(), ["first.wav.md", "first.wav.srt", "first.wav.txt"]);
  } finally {
    process.env.MEETING_TRANSCRIPTION_CONSENT = "yes";
  }
});

await test("batch consent names each recording and saves approved outputs before stopping on denial", async () => {
  delete process.env.MEETING_TRANSCRIPTION_CONSENT;
  try {
    const dir = path.join(tmp, "consent-partial");
    const outputDirectory = path.join(tmp, "consent-partial-out");
    await fs.mkdir(dir);
    const approved = "a approved.wav";
    const declined = "b declined\u202eclip.wav";
    await fs.writeFile(path.join(dir, approved), "first recording");
    await fs.writeFile(path.join(dir, declined), "second recording");
    const prompts: string[] = [];
    const consentDialog = new ConsentDialog();
    consentDialog.waitForConfirmation = async (prompt = "") => {
      prompts.push(prompt);
      return prompts.length === 1 ? "yes" : "";
    };
    const uploads: string[] = [];
    const whisper = new WhisperProcessor({
      consentDialog,
      fetchFn: async (_url, init) => {
        uploads.push(((init?.body as FormData).get("file") as File).name);
        return Response.json({ text: "approved speech" });
      },
    });
    const batch = new BatchProcessor({ watchDirectories: [dir], outputDirectory, whisper });
    await assert.rejects(batch.processWatchDirectories(), /Transcription consent is required/);
    assert.deepEqual(prompts, [
      'Do all participants consent to transcription of "a approved.wav"?',
      'Do all participants consent to transcription of "b declined\\u{202e}clip.wav"?',
    ]);
    assert.deepEqual(uploads, [approved]);
    assert.deepEqual((await fs.readdir(outputDirectory)).sort(), [`${approved}.md`, `${approved}.srt`, `${approved}.txt`]);
    assert.equal(await fs.readFile(path.join(outputDirectory, `${approved}.txt`), "utf8"), "approved speech\n");
  } finally {
    process.env.MEETING_TRANSCRIPTION_CONSENT = "yes";
  }
});

await test("Whisper POST is binary FormData with exact fields", async () => {
  let seenUrl = "", seenForm: any = null;
  const fetchFn = (async (url: any, init: any) => {
    seenUrl = String(url); seenForm = init.body;
    return new Response(JSON.stringify({
      text: "hello world", duration: 1.2, language: "en",
      words: [{ word: "hello", start: 0.1, end: 0.5 }, { word: "world", start: 0.6, end: 1.1 }],
      segments: [],
    }), { status: 200, headers: { "content-type": "application/json" } });
  }) as typeof fetch;
  const result = await new WhisperProcessor({ fetchFn }).processFile(audioPath);
  assert.equal(seenUrl, "http://127.0.0.1:8765/v1/audio/transcriptions");
  assert.ok(seenForm instanceof FormData);
  assert.equal(seenForm!.get("model"), "large-v3");
  assert.equal(seenForm!.get("response_format"), "verbose_json");
  assert.equal(seenForm!.get("timestamp_granularities[]"), "word");
  const file = seenForm!.get("file") as File;
  assert.equal(file.name, "clip.wav");
  assert.equal(file.size, 9);
  assert.equal(result.text, "hello world");
  assert.deepEqual(result.wordTimestamps.map((w) => w.word), ["hello", "world"]);
  assert.match(result.hash, /^[0-9a-f]{32}$/);
  const markdown = await processTranscriptForOutput(audioPath, result, new OutputFormatter(), tmp);
  assert.match(markdown, /0\.10s–0\.50s/);
  assert.equal(await fs.readFile(path.join(tmp, "clip.wav.md"), "utf8"), markdown);
  await assert.rejects(processTranscriptForOutput(audioPath, result, new OutputFormatter(), audioPath), /ENOTDIR/);
});

await test("Whisper falls back to the CPU copy when the GPU one is unreachable, but not on timeout", async () => {
  const ports: string[] = [];
  let failure: Error = new TypeError("fetch failed");
  const fetchFn = (async (url: any) => {
    ports.push(new URL(String(url)).port);
    if (ports.length === 1) throw failure;
    return new Response(JSON.stringify({ text: "from cpu" }), { status: 200 });
  }) as typeof fetch;
  assert.equal((await new WhisperProcessor({ fetchFn }).processFile(audioPath)).text, "from cpu");
  assert.deepEqual(ports, ["8765", "8766"]);
  ports.length = 0;
  failure = new DOMException("timed out", "TimeoutError");
  await assert.rejects(new WhisperProcessor({ fetchFn }).processFile(audioPath), /8765.*timed out/);
  assert.deepEqual(ports, ["8765"]);
});

await test("Whisper uses the configured model and refuses an endpoint redirect", async () => {
  const requests: string[] = [];
  const server = createServer((request, response) => {
    request.setEncoding("utf8");
    let body = "";
    request.on("data", (chunk) => { body += chunk; });
    request.on("end", () => {
      requests.push(`${request.url}: ${body.includes("configured-model")}`);
      response.writeHead(307, { Location: "/redirected" }).end();
    });
  });
  await new Promise<void>((resolve, reject) => server.once("error", reject).listen(0, "127.0.0.1", resolve));
  const address = server.address();
  const previousUrl = process.env.WHISPER_URL;
  const previousModel = process.env.MEETING_WHISPER_MODEL;
  try {
    assert.ok(address && typeof address !== "string");
    process.env.WHISPER_URL = `http://127.0.0.1:${address.port}/whisper`;
    process.env.MEETING_WHISPER_MODEL = "configured-model";
    const whisper = new WhisperProcessor({ timeoutMs: 1000 });
    await assert.rejects(whisper.processFile(audioPath), /Whisper request.*failed/);
    assert.deepEqual(requests, ["/whisper: true"]);
  } finally {
    if (previousUrl === undefined) delete process.env.WHISPER_URL; else process.env.WHISPER_URL = previousUrl;
    if (previousModel === undefined) delete process.env.MEETING_WHISPER_MODEL; else process.env.MEETING_WHISPER_MODEL = previousModel;
    server.closeAllConnections();
    await new Promise<void>((resolve) => server.close(() => resolve()));
  }
});
await test("Whisper HTTP error throws, no simulation fallback", async () => {
  const fetchFn = (async () => new Response("boom", { status: 500 })) as typeof fetch;
  await assert.rejects(() => new WhisperProcessor({ fetchFn }).processFile(audioPath), /HTTP 500/);
});

await test("Whisper connection error throws", async () => {
  const fetchFn = (async () => { throw new Error("ECONNREFUSED"); }) as typeof fetch;
  await assert.rejects(() => new WhisperProcessor({ fetchFn }).processFile(audioPath), /ECONNREFUSED/);
});

await test("SRT format is proper SRT, no WEBVTT", () => {
  const srt = OutputFormatter.generateSRT("hello world", [
    { word: "hello", start: 0.1, end: 0.5 }, { word: "world", start: 65.25, end: 66.0 },
  ]);
  assert.ok(!srt.includes("WEBVTT"));
  assert.match(srt, /^1\n00:00:00,100 --> 00:01:06,000\nhello world\n$/);
});

await test("md/txt outputs", () => {
  const out = OutputFormatter.generateAll("hello   world", tmp, [{ word: "hello", start: 0, end: 0.4 }]);
  assert.equal(out.text, "hello world\n");
  assert.match(out.markdown, /hello/);
  assert.match(out.markdown, /0\.00s/);
});

await test("isAudioFile filters by extension only", () => {
  assert.ok(isAudioFile("a.WAV") && isAudioFile("b.mp3"));
  assert.ok(!isAudioFile("notes.txt") && !isAudioFile("audio") && !isAudioFile("movie.mkv"));
});

await test("batch dedupes identical hashes", async () => {
  const dir = path.join(tmp, "watch"); await fs.mkdir(dir);
  await fs.writeFile(path.join(dir, "a.wav"), Buffer.from([1, 2, 3]));
  await fs.writeFile(path.join(dir, "b.wav"), Buffer.from([1, 2, 3]));
  await fs.writeFile(path.join(dir, "c.txt"), "ignore");
  const fetchFn = (async () => Response.json({ text: "x", duration: 1, words: [{ word: "x", start: 0.2, end: 0.4 }] })) as typeof fetch;
  const outputDirectory = path.join(tmp, "out");
  const batch = new BatchProcessor({ watchDirectories: [dir], outputDirectory, whisper: new WhisperProcessor({ fetchFn }) });
  const result = await batch.processWatchDirectories();
  assert.equal(result.processedFiles, 1);
  assert.equal(result.skippedDuplicates, 1);
  assert.deepEqual((await fs.readdir(outputDirectory)).sort(), ["a.wav.md", "a.wav.srt", "a.wav.txt"]);
  assert.match(await fs.readFile(path.join(outputDirectory, "a.wav.md"), "utf8"), /0\.20s–0\.40s/);
  assert.match(await fs.readFile(path.join(outputDirectory, "a.wav.srt"), "utf8"), /00:00:00,200 --> 00:00:00,400/);
  assert.equal(await fs.readFile(path.join(outputDirectory, "a.wav.txt"), "utf8"), "x\n");
});

await test("batch outputs do not overwrite equal filenames from different folders", async () => {
  const directories = [path.join(tmp, "watch-a"), path.join(tmp, "watch-b")];
  for (const [index, dir] of directories.entries()) {
    await fs.mkdir(dir);
    await fs.writeFile(path.join(dir, "same.wav"), `clip ${index}`);
  }
  const whisper = new WhisperProcessor({ fetchFn: async (_url, init) => {
    const file = (init?.body as FormData).get("file") as File;
    return Response.json({ text: await file.text() });
  } });
  const outputDirectory = path.join(tmp, "separate-out");
  await new BatchProcessor({ watchDirectories: directories, outputDirectory, whisper }).processWatchDirectories();
  assert.equal(await fs.readFile(path.join(outputDirectory, "watch-1/same.wav.txt"), "utf8"), "clip 0\n");
  assert.equal(await fs.readFile(path.join(outputDirectory, "watch-2/same.wav.txt"), "utf8"), "clip 1\n");
});

await test("batch preserves existing transcripts when a filename is reused", async () => {
  const watch = path.join(tmp, "reused-name");
  const outputDirectory = path.join(tmp, "reused-name-out");
  await fs.mkdir(watch);
  const clip = path.join(watch, "clip.wav");
  await fs.copyFile(audioPath, clip);
  let uploads = 0;
  const whisper = new WhisperProcessor({ fetchFn: async () => Response.json({ text: `take ${++uploads}` }) });
  const batch = new BatchProcessor({ watchDirectories: [watch], outputDirectory, whisper });
  await batch.processWatchDirectories();
  const extensions = ["srt", "md", "txt"];
  const read = (suffix: string, extension: string) => fs.readFile(path.join(outputDirectory, `clip.wav${suffix}.${extension}`), "utf8");
  const originals = await Promise.all(extensions.map((extension) => read("", extension)));
  await fs.writeFile(path.join(outputDirectory, "clip.wav.2.md"), "existing partial output");
  await fs.appendFile(clip, "new audio");
  assert.equal((await batch.processWatchDirectories()).processedFiles, 1);
  assert.deepEqual(await Promise.all(extensions.map((extension) => read("", extension))), originals);
  assert.equal(await read(".2", "md"), "existing partial output");
  assert.deepEqual((await fs.readdir(outputDirectory)).sort(), [
    "clip.wav.2.md", "clip.wav.3.md", "clip.wav.3.srt", "clip.wav.3.txt", "clip.wav.md", "clip.wav.srt", "clip.wav.txt",
  ]);
  for (const extension of extensions) assert.match(await read(".3", extension), /take 2/);
});

await test("recorder batch handles empty folders and filters non-audio before transcription", async () => {
  const empty = path.join(tmp, "empty");
  const watch = path.join(tmp, "recorder");
  await fs.mkdir(empty);
  await fs.mkdir(watch);
  await fs.copyFile(audioPath, path.join(watch, "first.wav"));
  await fs.copyFile(audioPath, path.join(watch, "second.wav"));
  await fs.writeFile(path.join(watch, "notes.txt"), "not for transcription");
  await fs.mkdir(path.join(watch, "directory.wav"));
  const uploads: string[] = [];
  const whisper = new WhisperProcessor({ fetchFn: async (_url, init) => {
    uploads.push(((init?.body as FormData).get("file") as File).name);
    return Response.json({ text: "speech", duration: 1 });
  } });
  const previous = process.env.MEETING_HASH_DEDUPE_ENABLED;
  process.env.MEETING_HASH_DEDUPE_ENABLED = "true";
  try {
    const recorder = new MeetingRecorderSystem({
      watchDirectories: [empty, watch], outputDirectory: path.join(tmp, "recorder-out"), whisper,
    });
    await recorder.init();
    const result = await recorder.processWatchDirectories();
    assert.deepEqual(uploads, ["first.wav"]);
    assert.equal(result.processedFiles, 1);
    assert.equal(result.skippedDuplicates, 1);
  } finally {
    if (previous === undefined) delete process.env.MEETING_HASH_DEDUPE_ENABLED;
    else process.env.MEETING_HASH_DEDUPE_ENABLED = previous;
  }
});

await test("a failed batch does not mark unreturned transcripts as duplicates on retry", async () => {
  const dir = path.join(tmp, "retry");
  await fs.mkdir(dir);
  await fs.writeFile(path.join(dir, "a.wav"), "first clip");
  await fs.writeFile(path.join(dir, "b.wav"), "second clip");
  let fail = true;
  const whisper = new WhisperProcessor({ fetchFn: async (_url, init) => {
    const name = ((init?.body as FormData).get("file") as File).name;
    return fail && name === "b.wav"
      ? new Response("retry", { status: 503 })
      : Response.json({ text: name, duration: 1 });
  } });
  const batch = new BatchProcessor({ watchDirectories: [dir], outputDirectory: path.join(tmp, "retry-out"), whisper });

  await assert.rejects(() => batch.processWatchDirectories(), /HTTP 503/);
  assert.deepEqual(await fs.readdir(path.join(tmp, "retry-out")), []);
  fail = false;
  const retry = await batch.processWatchDirectories();
  assert.deepEqual(retry.transcripts.map(({ text }) => text), ["a.wav", "b.wav"]);
  assert.equal(retry.skippedDuplicates, 0);
  const next = await batch.processWatchDirectories();
  assert.equal(next.processedFiles, 0);
  assert.equal(next.skippedDuplicates, 2);
});

await test("action items require human review", async () => {
  const result = await new ActionItemExtractor().extract("TODO: send the report. Remember: book the room.");
  assert.ok(result.actions.length >= 1);
  assert.ok(result.reviewRequired);
});

await test("hash dedupe queue", async () => {
  const q = new HashDedupeQueue();
  assert.equal((await q.addAndCheck("a", "h1")).isDuplicate, undefined);
  assert.equal((await q.addAndCheck("a", "h1")).isDuplicate, true);
});

await testDedupeBeforeWhisper(test);

console.log(`\n${passed} passed, ${failed} failed`);
process.exit(failed ? 1 : 0);
