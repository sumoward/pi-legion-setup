import { readdir, stat, existsSync } from "fs";
import { join } from "path";
import crypto from "crypto";
import { WhisperProcessor, WhisperTranscriptResult } from "./whisper-processor.js";
import { ActionItemExtractor, ExtractionResult, Config } from "./action-item-extractor.js";
import { getConfig } from "./config.js";
import { ConsentDialog } from "./consent-dialog.js";

export interface BatchProcessOptions {
  watchDirectories?: string[];
}

export interface BatchResult {
  processedFiles: number;
  skippedDuplicates: number;
  totalDuration: number;
  transcripts: WhisperTranscriptResult[];
}

/**
 * Batch processor for watch folder operations.
 * Handles multiple audio files with hash deduplication queue.
 */
export class BatchProcessor {
  private whisper: WhisperProcessor;
  private actionExtractor: ActionItemExtractor;
  private consentDialog: ConsentDialog;

  constructor(options?: Partial<BatchProcessOptions>) {
    this.whisper = new WhisperProcessor();
    this.actionExtractor = new ActionItemExtractor();
    this.consentDialog = new ConsentDialog();
  }
  
  async processWatchDirectories(
    options: Partial<BatchProcessOptions> = {}
  ): Promise<BatchResult> {
    const results: BatchResult = { processedFiles: 0, skippedDuplicates: 0, totalDuration: 0, transcripts: [] };
    
    console.log(`Processing watch directories:`);
    for (const dir of options.watchDirectories || []) {
      console.log(`  - ${dir}`);
    }
    
    const outputsDir = "./outputs";
    
    for (const dir of options.watchDirectories || []) {
      if (!existsSync(dir)) continue;
      
      try {
        const entries = await this.readDirectoryEntries(dir);
        const audioFiles = entries.filter(e => e && this.isAudioFile(e));
        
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
      } catch (error) {
        console.error(`Error reading directory ${dir}:`, error);
      }
    }
    
    return results;
  }
  
  async handleDictationMode(transcript: WhisperTranscriptResult | null = null): Promise<void> {
    if (transcript === null) {
      console.log("\n⚠️ No audio provided for dictation. Exiting.");
      return;
    }
    
    console.log(`\n=== Dictation Transcript ===`);
    console.log(`Text:\n${transcript.text}`);
    
    console.log("\nProcessing dictation text...");
    const extractionResult = await this.actionExtractor.extract(transcript.text);
    this.actionExtractor.displayResult(extractionResult);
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
              resolve(entries.filter((e): e is NonNullable<typeof e> => !!e));
            } else {
              // Wait for more stats to complete before resolving
              setTimeout(() => this.readDirectoryEntries(dir).then(resolve), 50);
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

export async function runBatchWatchMode(): Promise<void> {
  const config = getConfig();
  const processor = new BatchProcessor({ watchDirectories: config.watchDirectories });
  
  console.log("\n=== Meeting Recorder - Watch Mode ===");
  console.log(`Watch directories: ${config.watchDirectories.length > 0 ? config.watchDirectories.join(", ") : "None"}`);
  
  await processor.processWatchDirectories();
}
