import { readdir, stat, existsSync } from "fs";
import { join, dirname, basename } from "path";
import crypto from "crypto";
import { WhisperProcessor, TranscriptionResult } from "./whisper-processor.js";
import { Diarisation, DiarisationResult } from "./diarisation.js";
import { ActionItemExtractor, ExtractionResult } from "./action-item-extractor.js";
import { getConfig } from "./config.js";
import { ConsentDialog } from "./consent-dialog.js";

export interface BatchProcessOptions {
  watchDirectories: string[];
  outputDirectory: string;
  hashDedupeEnabled: boolean;
}

export interface BatchResult {
  processedFiles: number;
  skippedDuplicates: number;
  totalDuration: number;
  transcripts: TranscriptionResult[];
}

/**
 * Batch processor for watch folder operations.
 * Handles multiple audio files with hash deduplication queue.
 */
export class BatchProcessor {
  private whisper: WhisperProcessor;
  private diarisation: Diarisation;
  private actionExtractor: ActionItemExtractor;
  private consentDialog: ConsentDialog;
  private config: ReturnType<typeof getConfig>;
  
  constructor(options?: Partial<BatchProcessOptions>) {
    this.config = getConfig();
    
    // Check if Whisper model is specified, otherwise use system or mock
    let whisperPath = options?.model || process.cwd();
    try {
      const modelConfig = join(process.cwd(), "config/model-fallback.json");
      if (existsSync(modelConfig)) {
        require("fs").readFileSync(modelConfig);
      }
    } catch {}
    
    this.whisper = new WhisperProcessor(whisperPath);
    this.diarisation = new Diarisation();
    this.actionExtractor = new ActionItemExtractor();
    this.consentDialog = new ConsentDialog();
  }
  
  /**
   * Process watch directories with hash deduplication
   */
  async processWatchDirectories(
    options: Partial<BatchProcessOptions> = {}
  ): Promise<BatchResult> {
    
    const {
      watchDirectories = [],
      outputDirectory,
      hashDedupeEnabled,
    } = {
      ...this.config,
      ...options,
    };
    
    if (watchDirectories.length === 0) {
      console.log("No watch directories specified.");
      return this.processDirectAudio();
    }
    
    // Add default output directory if not provided
    const outputsDir = outputDirectory || join(process.cwd(), "outputs");
    const hashSet = new Set<string>();
    const results: BatchResult = {
      processedFiles: 0,
      skippedDuplicates: 0,
      totalDuration: 0,
      transcripts: [],
    };
    
    console.log(`Processing watch directories:`);
    for (const dir of watchDirectories) {
      console.log(`  - ${dir}`);
    }
    
    // Process each directory
    for (const dir of watchDirectories) {
      if (!existsSync(dir)) {
        console.log(`⚠️ Directory not found: ${dir}`);
        continue;
      }
      
      try {
        const entries = await this.readDirectoryEntries(dir);
        const audioFiles = entries.filter(e => this.isAudioFile(e));
        
        console.log(`\nFound ${audioFiles.length} audio files in ${dir}:`);
        
        for (const file of audioFiles) {
          try {
            const fullPath = join(dir, file.name);
            
            // Check hash for deduplication
            if (hashDedupeEnabled && hashSet.has(fullPath)) {
              console.log(`  ⚠️ Duplicate detected: ${file.name} (skipped)`);
              results.skippedDuplicates++;
              continue;
            }
            
            const fileHash = await this.computeFileHash(fullPath);
            if (hashDedupeEnabled) hashSet.add(fullPath);
            
            // Transcribe the audio
            console.log(`  ✓ Processing: ${file.name}`);
            const transcript = await this.whisper.transcribe(fullPath);
            
            // Run diarisation if enabled
            if (this.diarisation.isEnabled()) {
              await this.diarisation.identifySpeakers(fullPath, transcript);
            }
            
            // Add to results
            results.processedFiles++;
            results.totalDuration += transcript.duration;
            results.transcripts.push(transcript);
            
            // Generate outputs
            await this.generateOutputs(
              { ...transcript, hash: fileHash },
              join(outputsDir, dirname(file.name))
            );
            
          } catch (error) {
            console.error(`  ✗ Error processing ${file.name}:`, error);
          }
        }
        
      } catch (error) {
        console.error(`Error reading directory ${dir}:`, error);
      }
    }
    
    // Generate summary report
    await this.generateSummaryReport(results, outputsDir);
    
    return results;
  }
  
  /**
   * Handle dictation mode - pre-empt batch processing
   */
  async handleDictationMode(
    transcript: TranscriptionResult | null = null
  ): Promise<void> {
    
    if (transcript === null) {
      console.log("\n⚠️ No audio provided for dictation. Exiting.");
      return;
    }
    
    const hash = crypto.createHash("md5").update(transcript.text).digest("hex");
    console.log(`\n=== Dictation Transcript ===`);
    console.log(`Hash: ${hash}`);
    console.log(`Text:\n${transcript.text}`);
    
    // Ask for consent before extracting actions
    const approve = await this.consentDialog.waitForConfirmation(
      `Proceed with action item extraction from dictation?`,
      30000
    );
    
    if (approve) {
      const extractionResult = await this.actionExtractor.extract(transcript.text);
      this.actionExtractor.displayResult(extractionResult);
    } else {
      console.log("Dictation processing cancelled.");
    }
  }
  
  /**
   * Read directory entries and filter audio files
   */
  private async readDirectoryEntries(dir: string): Promise<
    Array<{name: string; stats: ReturnType<typeof stat>}>
  > {
    const entries = [];
    
    return new Promise((resolve) => {
      readdir(dir, (error, filenames) => {
        if (error) {
          resolve([]);
          return;
        }
        
        for (const file of filenames) {
          stat(join(dir, file), (err, stats) => {
            if (!err) entries.push({ name: file, stats });
            
            if (entries.length === filenames.length) {
              resolve(entries);
            }
          });
        }
      });
    });
  }
  
  /**
   * Check if file is an audio format
   */
  private isAudioFile(entry: {name: string; stats?: ReturnType<typeof stat>}): boolean {
    const name = entry.name.toLowerCase();
    const validExtensions = [
      ".mp3", ".m4a", ".wav", ".flac", ".ogg", ".opus", ".aac", 
      ".wma", ".webm", ".mka"
    ];
    
    // Also check for common audio containers
    if (name.endsWith(".mkv") || name.endsWith(".avi")) return false; // video
    
    return validExtensions.some(ext => name.endsWith(ext)) ||
           name.startsWith("audio") ||
           entry?.stats?.size < 10 * 1024 * 1024; // Reasonable size for audio file
  }
  
  /**
   * Compute MD5 hash of file
   */
  private async computeFileHash(filePath: string): Promise<string> {
    return new Promise((resolve) => {
      const hash = crypto.createHash("md5");
      const stream = require("fs").createReadStream(filePath);
      
      stream.on("data", (chunk: Buffer) => hash.update(chunk));
      stream.on("end", () => resolve(hash.digest("hex")));
    });
  }
  
  /**
   * Generate outputs for a single transcript
   */
  private async generateOutputs(
    transcript: TranscriptionResult,
    outputDirectory: string
  ): Promise<void> {
    
    // Create output directory if it doesn't exist
    const fs = require("fs");
    if (!fs.existsSync(outputDirectory)) {
      fs.mkdirSync(outputDirectory, { recursive: true });
    }
    
    // Generate SRT subtitles
    const srtContent = this.whisper.generateSRT(transcript, outputDirectory);
    const srtPath = join(outputDirectory, `${basename(transcript.text.slice(0, 20))}.srt`);
    fs.writeFileSync(srtPath, srtContent + "\n");
    
    // Generate Markdown transcript
    const mdContent = this.whisper.generateMarkdown(transcript, outputDirectory);
    const mdPath = join(outputDirectory, `${basename(transcript.text.slice(0, 20))}.md`);
    fs.writeFileSync(mdPath, `# ${transcript.hash}\n\n${mdContent}`);
    
    // Generate plain text transcript  
    const txtContent = this.whisper.generateText(transcript);
    const txtPath = join(outputDirectory, `${basename(transcript.text.slice(0, 20))}.txt`);
    fs.writeFileSync(txtPath, txtContent);
    
    console.log(`  Outputs generated in: ${outputDirectory}`);
  }
  
  /**
   * Generate summary report for batch processing
   */
  private async generateSummaryReport(
    results: BatchResult,
    outputDirectory: string
  ): Promise<void> {
    
    const timestamp = new Date().toISOString();
    let report = `# Meeting Recorder - Batch Processing Summary\n`;
    report += `\n## ${timestamp}\n`;
    report += `- Files processed: ${results.processedFiles}\n`;
    report += `- Duplicates skipped: ${results.skippedDuplicates}\n`;
    report += `- Total duration: ${results.totalDuration.toFixed(2)}s\n`;
    report += `- Hash deduplication: ${this.config.hashDedupeEnabled ? "enabled" : "disabled"}\n`;
    report += `\n## Output Files\n`;
    
    for (const transcript of results.transcripts) {
      // Extract filename from text
      const safeName = this.safeFilename(transcript.text.slice(0, 30));
      report += `- ${safeName}.srt, .md, .txt generated\n`;
    }
    
    // Write to outputs directory
    require("fs").writeFileSync(
      join(outputDirectory, "batch-summary.md"),
      `# Batch Processing Report\n\n${report}`
    );
    
    console.log("\n✓ Summary report generated");
  }
  
  /**
   * Process single audio file (fallback)
   */
  private async processDirectAudio(): Promise<BatchResult> {
    return {
      processedFiles: 0,
      skippedDuplicates: 0,
      totalDuration: 0,
      transcripts: [],
    };
  }
  
  /**
   * Safe filename from text (truncation and sanitization)
   */
  private safeFilename(text: string): string {
    return text.replace(/[<>:"/\\|?*]/g, "").slice(0, 40);
  }
}

/**
 * Main entry point for watch-mode batch processing
 */
export async function runBatchWatchMode(): Promise<void> {
  const config = getConfig();
  const processor = new BatchProcessor({ watchDirectories: config.watchDirectories });
  
  console.log("\n=== Meeting Recorder - Watch Mode ===");
  
  // Check consent before starting
  await processor.consentDialog.waitForConfirmation(
    "Meeting Recorder - Watch Mode\n" +
    `Watch directories: ${config.watchDirectories.length > 0 ? config.watchDirectories.join(", ") : "None"}\n` +
    "Type 'yes' to start watching for audio files.",
    30000
  );
  
  const results = await processor.processWatchDirectories();
  
  console.log(`\n=== Batch Complete ===`);
  console.log(`Processed: ${results.processedFiles} files`);
  console.log(`Duplicates: ${results.skippedDuplicates}`);
}
