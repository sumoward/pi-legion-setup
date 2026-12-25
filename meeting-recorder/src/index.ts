import { ActionItemExtractor, ExtractionResult, ExtractedAction } from "./action-item-extractor.js";
import { WhisperProcessor, WhisperTranscriptResult } from "./whisper-processor.js";
import { ConsentDialog, requireTranscriptionConsent } from "./consent-dialog.js";
import { OutputFormatter } from "./output-formatter.js";
import { BatchProcessor, BatchResult } from "./batch-processor.js";
import { writeFile } from "node:fs/promises";
import { basename, join } from "node:path";
import { defaultConfig as DEFAULT_CONFIG, Config } from "./config.js";

/**
 * Main entry point for the meeting recorder system
 */

export async function runConsentFlow(dialog = getConsentDialog()): Promise<Config> {
  const config = getConfig();
  
  console.log("\n=== Meeting Recorder - Consent Flow ===");
  console.log(`Whisper model: ${config.whisperModel}`);
  console.log(`Action item model: ${config.actionItemModel}`);
  
  await requireTranscriptionConsent(dialog);
  return config;
}

export function getConsentDialog(): ConsentDialog {
  return new ConsentDialog();
}

export function processFileWithTranscription(filePath: string, whisper: WhisperProcessor): Promise<WhisperTranscriptResult | null> {
  console.log(`Processing file: ${filePath}`);
  
  return whisper.processFile(filePath).then((result) => {
    return result;
  }).catch((error) => {
    console.error(`Error processing ${filePath}:`, error);
    return null;
  });
}

export async function processTranscriptForOutput(
  filePath: string,
  transcript: WhisperTranscriptResult,
  _outputFormatter: OutputFormatter,
  outputDirectory = ".",
): Promise<string> {
  
  if (!transcript) {
    throw new Error("No transcript provided");
  }
  
  const outputPath = join(outputDirectory, `${basename(filePath) || "output"}.md`);
  const markdown = OutputFormatter.generateMarkdown(transcript.text, transcript.wordTimestamps);
  await writeFile(outputPath, markdown);
  console.log(`Markdown saved to: ${outputPath}`);
  return markdown;
}

export function processTranscriptForDiarisation(
  transcript: WhisperTranscriptResult | null
): Promise<ExtractionResult> {
  
  if (!transcript) {
    return Promise.resolve({ actions: [], summary: "No text for diarisation", modelUsed: "", reviewRequired: true });
  }
  
  // Simple diarisation guard - check for speaker references in text
  const speakerPattern = /(?<=[.!?])\s+([Ss]peaker [A-Za-z]+|Person [A-Z])/g;
  const match = transcript.text.match(speakerPattern);
  
  if (match) {
    console.log("Diarisation: Speaker references detected");
    return Promise.resolve({
      actions: [],
      summary: "Multi-speaker content detected",
      modelUsed: "",
      reviewRequired: true,
    });
  }
  
  // Return empty extraction result for single-speaker content
  return Promise.resolve({ actions: [], summary: "Single-speaker content", modelUsed: "", reviewRequired: true });
}

export async function extractActionItems(
  text: string,
  actionItemExtractor: ActionItemExtractor
): Promise<ExtractionResult> {
  
  if (!actionItemExtractor) {
    throw new Error("Action item extractor not provided");
  }
  
  return actionItemExtractor.extract(text);
}

export function displayActionItems(result: ExtractionResult): void {
  const extractor = new ActionItemExtractor();
  extractor.displayResult(result);
}

export interface BatchProcessOptions {
  watchDirectories?: string[];
  outputDirectory?: string;
  whisper?: WhisperProcessor;
}

export class MeetingRecorderSystem {
  private readonly batch: BatchProcessor;

  constructor(options: BatchProcessOptions = {}) {
    const config = getConfig();
    this.batch = new BatchProcessor({
      watchDirectories: options.watchDirectories ?? config.watchDirectories,
      outputDirectory: options.outputDirectory ?? config.outputDirectory,
      hashDedupeEnabled: config.hashDedupeEnabled,
      whisper: options.whisper,
    });
  }

  init(): Promise<void> {
    return this.batch.init();
  }

  processWatchDirectories(): Promise<BatchResult> {
    return this.batch.processWatchDirectories();
  }

  async handleDictationMode(): Promise<void> {
    console.log("\n=== Dictation Mode ===");
    // In actual implementation, would await transcription first
  }
}

export function getConfig(): Config {
  const config = { ...DEFAULT_CONFIG };
  if (process.env.MEETING_WHISPER_MODEL) {
    config.whisperModel = process.env.MEETING_WHISPER_MODEL;
  }
  if (process.env.MEETING_HASH_DEDUPE_ENABLED !== undefined) {
    config.hashDedupeEnabled = process.env.MEETING_HASH_DEDUPE_ENABLED === "true";
  }
  return config;
}

export default MeetingRecorderSystem;
