import { ActionItemExtractor, ExtractionResult, ExtractedAction } from "./action-item-extractor.js";
import { WhisperProcessor, WhisperTranscriptResult } from "./whisper-processor.js";
import { ConsentDialog } from "./consent-dialog.js";
import { OutputFormatter, FormatterResult } from "./output-formatter.js";
import { BatchProcessor, BatchResult } from "./batch-processor.js";
import { HashDedupeQueue } from "./hash-dedupe-queue.js";
import { existsSync, readdir, stat as fsStat } from "fs";
import { join } from "path";
import { defaultConfig as DEFAULT_CONFIG, Config } from "./config.js";

/**
 * Main entry point for the meeting recorder system
 */

export function runConsentFlow(): Partial<Config> {
  const config: Partial<Config> = getConfig();
  
  console.log("\n=== Meeting Recorder - Consent Flow ===");
  console.log(`Whisper model: ${config.whisperModel}`);
  console.log(`Action item model: ${config.actionItemModel}`);
  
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

export function processTranscriptForOutput(
  filePath: string,
  transcript: WhisperTranscriptResult,
  outputFormatter: OutputFormatter
): Promise<string> {
  
  if (!transcript) {
    throw new Error("No transcript provided");
  }
  
  // generateAll is a static method that returns FormatterResult synchronously
  const result: FormatterResult = OutputFormatter.generateAll(
    transcript.text,
    `./${join(filePath.split("/").pop() || "output")}.md`,
    []
  );
  
  console.log(`Markdown saved to: ${result.markdown}`);
  return Promise.resolve(result.markdown);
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
}

export class MeetingRecorderSystem {
  
  private config: Partial<Config>;
  private whisper: WhisperProcessor;
  private actionItemExtractor: ActionItemExtractor;
  private consentDialog: ConsentDialog;
  private outputFormatter: OutputFormatter;
  private hashDedupeQueue: HashDedupeQueue | null;
  private watchDirectories: string[] = [];
  
  constructor(options?: Partial<BatchProcessOptions>) {
    this.config = getConfig();
    this.whisper = new WhisperProcessor();
    this.actionItemExtractor = new ActionItemExtractor();
    this.consentDialog = new ConsentDialog();
    this.outputFormatter = new OutputFormatter();
    this.hashDedupeQueue = null;
    
    if (options && options.watchDirectories) {
      this.watchDirectories = options.watchDirectories || [];
    }
  }
  
  async init(): Promise<void> {
    console.log("Initializing Meeting Recorder System...");
    
    // Initialize hash dedupe queue if enabled (use process env for simplicity)
    const hashEnabled = process.env.MEETING_HASH_DEDUPE_ENABLED === "true";
    if (hashEnabled) {
      this.hashDedupeQueue = new HashDedupeQueue(1000);
    }
    
    console.log("System initialized.");
  }

  async processWatchDirectories(): Promise<BatchResult> {
    const results: BatchResult = { processedFiles: 0, skippedDuplicates: 0, totalDuration: 0, transcripts: [] };
    
    console.log(`Processing watch directories:`);
    for (const dir of this.watchDirectories) {
      console.log(`  - ${dir}`);
    }
    
    if (!this.hashDedupeQueue) {
      console.log("Hash deduplication disabled in current run.");
    }

    for (const dir of this.watchDirectories) {
      if (!existsSync(dir)) continue;
      
      const entries = await this.readDirectoryEntries(dir);
      // Filter to only include valid audio files (non-null entries)
      const audioFiles = entries.filter((e): e is NonNullable<typeof e> => !!e);
      
      console.log(`\nFound ${audioFiles.length} audio files in ${dir}:`);
      
      for (const file of audioFiles) {
        try {
          const fullPath = join(dir, file.name);
          
          console.log(`  ✓ Processing: ${file.name}`);
          const transcript = await this.whisper.processFile(fullPath);
          
          results.processedFiles++;
          results.totalDuration += transcript.duration;
          results.transcripts.push(transcript);
          
        } catch (error) {
          console.error(`  ✗ Error processing ${file.name}:`, error);
        }
      }
    }
    
    return results;
  }

  async handleDictationMode(): Promise<void> {
    console.log("\n=== Dictation Mode ===");
    // In actual implementation, would await transcription first
  }

  private async readDirectoryEntries(dir: string): Promise<Array<{name: string; stats?: any}>> {
    const entries: Array<{name: string; stats?: any}> = [];
    
    return new Promise((resolve) => {
      readdir(dir, (error, filenames) => {
        if (error) {
          resolve(entries);
          return;
        }
        
        for (const file of filenames) {
          fsStat(join(dir, file), (err, stats) => {
            if (!err) entries.push({ name: file, stats });
            
            if (entries.length === filenames.length) {
              resolve(entries);
            } else {
              // Wait for more stats to complete before resolving
              setTimeout(() => this.readDirectoryEntries(dir).then(resolve), 50);
            }
          });
        }
      });
    });
  }

  private isAudioFile(entry: {name: string; stats?: any}): boolean {
    if (!entry) return false;
    
    const name = entry.name.toLowerCase();
    const validExtensions = [".mp3", ".m4a", ".wav", ".flac", ".ogg", ".opus", ".aac", ".wma", ".webm", ".mka"];
    
    if (name.endsWith(".mkv") || name.endsWith(".avi")) return false;
    
    // Check file extension first, then fallback to stats check
    const ext = name.slice((name.lastIndexOf(".") - 1 >>> 0) + 2);
    return validExtensions.includes("." + ext) || 
           name.startsWith("audio") || 
           entry.stats?.size && entry.stats.size < 10 * 1024 * 1024;
  }

}

export function getConfig(): Partial<Config> {
  const config: Partial<Config> = DEFAULT_CONFIG;
  
  if (process.env.MEETING_WHISPER_MODEL) {
    config.whisperModel = process.env.MEETING_WHISPER_MODEL as string;
  }
  
  if (process.env.MEETING_HASH_DEDUPE_ENABLED !== undefined) {
    config.hashDedupeEnabled = process.env.MEETING_HASH_DEDUPE_ENABLED === "true";
  }
  
  return config;
}

export default MeetingRecorderSystem;
