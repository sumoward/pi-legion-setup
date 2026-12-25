import fs from "node:fs/promises";
import { join, extname } from "node:path";
import { WhisperProcessor, type WhisperTranscriptResult } from "./whisper-processor.js";
import { HashDedupeQueue } from "./hash-dedupe-queue.js";
import { OutputFormatter } from "./output-formatter.js";

export interface BatchResult {
  processedFiles: number;
  skippedDuplicates: number;
  totalDuration: number;
  transcripts: WhisperTranscriptResult[];
}

const AUDIO_EXTENSIONS = new Set([".mp3", ".m4a", ".wav", ".flac", ".ogg", ".opus", ".aac", ".wma", ".webm"]);

export function isAudioFile(name: string): boolean {
  return AUDIO_EXTENSIONS.has(extname(name).toLowerCase());
}

export class BatchProcessor {
  private whisper: WhisperProcessor;
  private outputDirectory: string;
  private watchDirectories: string[];
  private dedupe: HashDedupeQueue | null;

  constructor(options: { outputDirectory?: string; watchDirectories?: string[]; hashDedupeEnabled?: boolean; whisper?: WhisperProcessor } = {}) {
    this.whisper = options.whisper ?? new WhisperProcessor();
    this.outputDirectory = options.outputDirectory ?? "./output";
    this.watchDirectories = options.watchDirectories ?? [];
    this.dedupe = options.hashDedupeEnabled === false ? null : new HashDedupeQueue();
  }

  async processWatchDirectories(): Promise<BatchResult> {
    const result: BatchResult = { processedFiles: 0, skippedDuplicates: 0, totalDuration: 0, transcripts: [] };
    const batchHashes = new Set<string>();
    const outputFiles: { directory: string; name: string; transcript: WhisperTranscriptResult }[] = [];
    await fs.mkdir(this.outputDirectory, { recursive: true });
    for (const [index, dir] of this.watchDirectories.entries()) {
      const directory = this.watchDirectories.length > 1
        ? join(this.outputDirectory, `watch-${index + 1}`)
        : this.outputDirectory;
      let entries: string[];
      try { entries = await fs.readdir(dir); }
      catch { continue; }
      for (const name of entries.filter(isAudioFile).sort()) {
        const fullPath = join(dir, name);
        const stat = await fs.stat(fullPath).catch(() => null);
        if (!stat?.isFile()) continue;
        const { fileBuffer, hash } = await this.whisper.readAndHashFile(fullPath);
        if (this.dedupe && (batchHashes.has(hash) || await this.dedupe.isDuplicate(hash))) {
          result.skippedDuplicates++;
          continue;
        }
        const transcript = await this.whisper.processBuffer(fileBuffer, name, hash);
        if (this.dedupe) batchHashes.add(hash);
        result.processedFiles++;
        result.totalDuration += transcript.duration;
        result.transcripts.push(transcript);
        outputFiles.push({ directory, name, transcript });
      }
    }
    for (const { directory, name, transcript } of outputFiles) {
      const outputs = OutputFormatter.generateAll(transcript.text, directory, transcript.wordTimestamps);
      await OutputFormatter.saveOutputs(outputs, directory, name);
    }
    if (this.dedupe) {
      for (const transcript of result.transcripts) {
        await this.dedupe.addAndCheck(transcript.text, transcript.hash);
      }
    }
    return result;
  }

  async init(): Promise<void> {
    await fs.mkdir(this.outputDirectory, { recursive: true });
  }
}

export default BatchProcessor;
