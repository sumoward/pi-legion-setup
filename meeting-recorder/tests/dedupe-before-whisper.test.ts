import assert from "node:assert/strict";
import fs from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { BatchProcessor } from "../src/batch-processor.js";
import { WhisperProcessor } from "../src/whisper-processor.js";

async function inBatch(inputs: string[], test: (dir: string) => Promise<void>) {
  const dir = await fs.mkdtemp(path.join(os.tmpdir(), "whisper-dedupe-"));
  try {
    await Promise.all(inputs.map((data, index) => fs.writeFile(path.join(dir, `${index}.wav`), data)));
    await test(dir);
  } finally {
    await fs.rm(dir, { recursive: true, force: true });
  }
}

function processor(dir: string, fetchFn: typeof fetch, hashDedupeEnabled = true) {
  return new BatchProcessor({
    watchDirectories: [dir], outputDirectory: path.join(dir, "out"),
    whisper: new WhisperProcessor({ fetchFn }), hashDedupeEnabled,
  });
}

export async function testDedupeBeforeWhisper(test: (name: string, run: () => Promise<void>) => Promise<void>) {
  for (const [name, inputs, expected] of [
    ["duplicate audio POSTs only once", ["clip", "clip"], 1],
    ["changed audio makes separate POSTs", ["clip", "different"], 2],
    ["no audio makes no POSTs", [], 0],
  ] as const) {
    await test(name, () => inBatch([...inputs], async (dir) => {
      let calls = 0;
      const batch = processor(dir, async () => {
        calls++;
        return Response.json({ text: "speech", duration: 1 });
      });
      const result = await batch.processWatchDirectories();
      assert.equal(calls, expected);
      assert.equal(result.processedFiles, expected);
      assert.equal(result.skippedDuplicates, inputs.length - expected);
      await batch.processWatchDirectories();
      assert.equal(calls, expected);
    }));
  }

  await test("failed Whisper upload is retried and only the success is recorded", () => inBatch(["clip", "clip"], async (dir) => {
    let calls = 0;
    const batch = processor(dir, async () => ++calls === 1
      ? new Response("retry", { status: 503 })
      : Response.json({ text: "speech", duration: 1 }));
    await assert.rejects(batch.processWatchDirectories(), /HTTP 503/);
    const result = await batch.processWatchDirectories();
    assert.equal(calls, 2);
    assert.equal(result.processedFiles, 1);
    assert.equal(result.skippedDuplicates, 1);
  }));

  await test("deduplication can still be disabled", () => inBatch(["clip", "clip"], async (dir) => {
    let calls = 0;
    const batch = processor(dir, async () => {
      calls++;
      return Response.json({ text: "speech", duration: 1 });
    }, false);
    await batch.processWatchDirectories();
    assert.equal(calls, 2);
  }));
}
