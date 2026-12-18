import { ActionItemExtractor, ExtractionResult, type Config } from "./action-item-extractor.js";
import { WhisperProcessor, WhisperTranscriptResult } from "./whisper-processor.js";
import { ConsentDialog } from "./consent-dialog.js";
import { OutputFormatter } from "./output-formatter.js";
import { BatchProcessor, BatchResult } from "./batch-processor.js";
import { HashDedupeQueue } from "./hash-dedupe-queue.js";
import { existsSync, readdir, stat } from "fs";
import { join } from "path";

/**
 * Main entry point for the meeting recorder system
 */
export function runConsentFlow(): Config {
  const config = getConfig();
  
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
  
  return outputFormatter.formatMarkdown(transcript.text).then((outputPath) => {
    console.log(`Markdown saved to: ${outputPath}`);
    return outputPath;
  });
}

export function processTranscriptForDiarisation(
  transcript: WhisperTranscriptResult
): Promise<{ hasError?: boolean; errorMessage?: string; requiresHumanReview?: boolean }> {
  
  if (!transcript) {
    return Promise.resolve({});
  }
  
  // Simple diarisation guard - check for speaker references in text
  const speakerPattern = /(?<=[.!?])\s+([Ss]peaker [A-Za-z]+|Person [A-Z])/g;
  const match = transcript.text.match(speakerPattern);
  
  if (match) {
    console.log("Diarisation: Speaker references detected");
    return {
      hasError: true,
      errorMessage: "Multi-speaker content detected",
      requiresHumanReview: true,
    };
  }
  
  return Promise.resolve({});
}

export function extractActionItems(
  text: string,
  actionItemExtractor: ActionItemExtractor
): ExtractionResult {
  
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
  
  private config: Config;
  private whisper: WhisperProcessor;
  private actionItemExtractor: ActionItemExtractor;
  private consentDialog: ConsentDialog;
  private outputFormatter: OutputFormatter;
  private hashDedupeQueue: HashDedupeQueue | null;
  
  constructor(options?: Partial<BatchProcessOptions>) {
    this.config = getConfig();
    this.whisper = new WhisperProcessor();
    this.actionItemExtractor = new ActionItemExtractor();
    this.consentDialog = new ConsentDialog();
    this.outputFormatter = new OutputFormatter();
    this.hashDedupeQueue = null;
    
    if (options && options.watchDirectories) {
      this.config.watchDirectories = options.watchDirectories || [];
    }
  }
  
  async init(): Promise<void> {
    console.log("Initializing Meeting Recorder System...");
    
    // Initialize hash dedupe queue if enabled
    if ((this.config as any).hashDedupeEnabled) {
      this.hashDedupeQueue = new HashDedupeQueue(1000);
    }
    
    console.log("System initialized.");
  }

  async processWatchDirectories(): Promise<BatchResult> {
    const results: BatchResult = { processedFiles: 0, skippedDuplicates: 0, totalDuration: 0, transcripts: [] };
    
    console.log(`Processing watch directories:`);
    for (const dir of (this.config as any).watchDirectories || []) {
      console.log(`  - ${dir}`);
    }
    
    for (const dir of (this.config as any).watchDirectories || []) {
      if (!existsSync(dir)) continue;
      
      const entries = await this.readDirectoryEntries(dir);
      const audioFiles = entries.filter((e: any) => e && this.isAudioFile(e));
      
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

  private async readDirectoryEntries(dir: string): Promise<Array<{name: string; stats?: ReturnType<typeof stat>} | null>> {
    const entries: Array<{name: string; stats?: ReturnType<typeof stat>} | null> = [];
    
    return new Promise((resolve) => {
      readdir(dir, (error, filenames) => {
        if (error) {
          resolve(entries);
          return;
        }
        
        for (const file of filenames) {
          stat(join(dir, file), (err, stats) => {
            if (!err) entries.push({ name: file, stats });
            
            if (entries.length === filenames.length) {
              resolve(entries.filter((e: any): e is NonNullable<typeof e> => !!e));
            }
          });
        }
      });
    });
  }

  private isAudioFile(entry: {name: string; stats?: ReturnType<typeof stat>} | null): boolean {
    if (!entry) return false;
    
    const name = entry.name.toLowerCase();
    const validExtensions = [".mp3", ".m4a", ".wav", ".flac", ".ogg", ".opus", ".aac", ".wma", ".webm", ".mka"];
    
    if (name.endsWith(".mkv") || name.endsWith(".avi")) return false;
    
    return validExtensions.some(ext => name.endsWith(ext)) || 
           name.startsWith("audio") || 
           entry.stats?.size < 10 * 1024 * 1024;
  }

}

export function getConfig(): Config {
  const config: Config = {
    whisperModel: "large-v3",
    diarisationEnabled: false,
    diarisationLicense: false,
    actionItemModel: "qwen3.5:9b",
    wordTimestampPrecision: 2,
    outputDirectory: "./outputs",
    watchDirectories: [],
    hashDedupeEnabled: false,
    dictationPreemptMode: false,
  };
  
  if (process.env.MEETING_WHISPER_MODEL) {
    config.whisperModel = process.env.MEETING_WHISPER_MODEL as string;
  }
  
  if (process.env.MEETING_HASH_DEDUPE_ENABLED !== undefined) {
    config.hashDedupeEnabled = process.env.MEETING_HASH_DEDUPE_ENABLED === "true";
  }
  
  return config;
}
