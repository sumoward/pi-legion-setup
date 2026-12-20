#!/usr/bin/env tsx
/** Behaviour tests. Whisper HTTP is stubbed via injected fetchFn; no simulation in production code. */
import assert from "node:assert";
import fs from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { WhisperProcessor } from "../src/whisper-processor.js";
import { OutputFormatter } from "../src/output-formatter.js";
import { BatchProcessor, isAudioFile } from "../src/batch-processor.js";
import { ActionItemExtractor } from "../src/action-item-extractor.js";
import { HashDedupeQueue } from "../src/hash-dedupe-queue.js";
import { MeetingRecorderSystem } from "../src/index.js";
import { testDedupeBeforeWhisper } from "./dedupe-before-whisper.test.js";

let passed = 0, failed = 0;
async function test(name: string, fn: () => Promise<void> | void) {
  try { await fn(); passed++; console.log(`ok - ${name}`); }
  catch (e) { failed++; console.log(`FAIL - ${name}: ${e instanceof Error ? e.message : e}`); }
}

const tmp = await fs.mkdtemp(path.join(os.tmpdir(), "p5-"));
const audioPath = path.join(tmp, "clip.wav");
await fs.writeFile(audioPath, Buffer.from([0x52, 0x49, 0x46, 0x46, 1, 2, 3, 255, 254]));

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
  const fetchFn = (async () => new Response(JSON.stringify({ text: "x", duration: 1, words: [], segments: [] }), { status: 200 })) as typeof fetch;
  const batch = new BatchProcessor({ watchDirectories: [dir], outputDirectory: path.join(tmp, "out"), whisper: new WhisperProcessor({ fetchFn }) });
  const result = await batch.processWatchDirectories();
  assert.equal(result.processedFiles, 1);
  assert.equal(result.skippedDuplicates, 1);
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
