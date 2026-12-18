#!/usr/bin/env tsx
/** Real smoke: POST a real speech file to local Whisper, print word timestamps + timing. Usage: tsx tests/smoke.ts <audio> */
import { WhisperProcessor } from "../src/whisper-processor.js";
import { OutputFormatter } from "../src/output-formatter.js";
const file = process.argv[2];
if (!file) { console.error("usage: tsx tests/smoke.ts <audio-file>"); process.exit(2); }
const start = Date.now();
const result = await new WhisperProcessor().processFile(file);
const elapsed = (Date.now() - start) / 1000;
console.log(JSON.stringify({ text: result.text, duration: result.duration, language: result.language, words: result.wordTimestamps, elapsedSeconds: elapsed, realtimeFactor: result.duration ? elapsed / result.duration : null, estimated1hMinutes: result.duration ? (elapsed / result.duration) * 60 : null }, null, 2));
console.log("--- SRT ---\n" + OutputFormatter.generateSRT(result.text, result.wordTimestamps));
if (!result.wordTimestamps.length) { console.error("FAIL: no word timestamps"); process.exit(1); }
