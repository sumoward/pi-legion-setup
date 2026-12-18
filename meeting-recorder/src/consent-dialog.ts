import { createWriteStream, writeFileSync } from "fs";
import { join } from "path";

export interface ConsentDialogOptions {
  action: "record" | "batch-process" | "transcribe" | "extract-actions";
  model?: string;
  directories?: string[];
  watchDirectories?: string[];
}

/**
 * Consent dialog for meeting recorder operations.
 * Implements consent-first dialog pattern as required.
 */
export class ConsentDialog {
  private prompts: Map<string, string> = new Map();
  
  constructor() {
    this.initializePrompts();
  }
  
  private initializePrompts(): void {
    // Record mode prompt
    this.prompts.set("record", `Meeting Recorder - New Recording Session

This tool will record and transcribe audio from:
${this.getEnvironmentInfo()}

⚠️ CONSENT REQUIRED
===================
By proceeding, you consent to:
1. Audio recording of ${this.getDefaultModel() || "large-v3"} model
2. Word-level timestamp generation  
3. Multiple output formats (md, srt, txt)
4. ${this.getDiarisationStatus()} processing if enabled

Actions will be extracted via local Qwen model.
No automatic sending/publishing occurs.

Type 'yes' to confirm recording:`);
    
    // Batch process prompt
    this.prompts.set("batch", `Meeting Recorder - Batch Processing Mode

Processing files from watch directories:
${this.getWatchDirectoriesList() || "None specified"}

⚠️ CONSENT REQUIRED
===================
Batch processing will handle all matching audio files.
Word-level timestamps and multi-format outputs generated.
Hash deduplication enabled for duplicate detection.

Type 'yes' to confirm batch processing:`);
    
    // Transcribe prompt  
    this.prompts.set("transcribe", `Meeting Recorder - Direct Transcription

Model: ${this.getModel() || "large-v3"}

⚠️ CONSENT REQUIRED
===================
Transcribe the uploaded audio file with word-level timestamps.
Outputs will be generated in md, srt, and txt formats.

Type 'yes' to confirm transcription:`);
    
    // Extract actions prompt
    this.prompts.set("extract-actions", `Meeting Recorder - Action Item Extraction

Model: ${this.getModel() || "qwen:3.5:9b"}

⚠️ CONSENT REQUIRED
===================
Extract action items from transcribed meeting content using local Qwen model.
Review will be required before finalizing extraction.

Type 'yes' to confirm action extraction:`);
  }
  
  private getEnvironmentInfo(): string {
    const os = process.platform === "win32" ? "Windows" : 
               process.platform === "linux" ? "Linux" : 
               process.platform === "darwin" ? "macOS" : "Unknown";
    
    const dir = process.cwd();
    return `Current directory: ${dir}\nOperating System: ${os}`;
  }
  
  private getDefaultModel(): string | undefined {
    // Try to load model info if available
    try {
      const modelConfigPath = join(process.cwd(), "config/model-fallback.json");
      if (require("fs").existsSync(modelConfigPath)) {
        return require("fs").readFileSync(modelConfigPath, "utf-8").toString().split("=")[0]?.replace('"', '').trim();
      }
    } catch {}
    return undefined;
  }
  
  private getDiarisationStatus(): string {
    return this.diarisationLicense ? "diarisation (licensed)" : 
           this.diarisationEnabled ? "diarisation (unlicensed/disabled)" : 
           "no diarisation";
  }
  
  private getModel(): string | undefined {
    const modelConfigPath = join(process.cwd(), "config/model-fallback.json");
    try {
      if (require("fs").existsSync(modelConfigPath)) {
        return require("fs").readFileSync(modelConfigPath, "utf-8").toString().split("=")[0]?.replace('"', '').trim();
      }
    } catch {}
    return undefined;
  }
  
  private getWatchDirectoriesList(): string | undefined {
    const dirs = this.watchDirectories || [];
    return dirs.length > 0 ? 
      `\n${dirs.map(d => `  - ${d}`).join("\n")}` : undefined;
  }
  
  /**
   * Get prompt text for given action
   */
  getPrompt(action: string): string {
    return this.prompts.get(action) || "Default prompt not found";
  }
  
  /**
   * Show consent dialog and wait for user response
   */
  async waitForConfirmation(promptText: string, timeoutMs: number = 30000): Promise<boolean> {
    // For CLI, we'd use readline/prompts library
    // For now, write prompt to file/stderr and expect pipe-in
    const console = process.stderr;
    console.log(`\n${promptText}`);
    
    // Read input from stdin (pipe or typed)
    return new Promise((resolve) => {
      let buffer = "";
      
      function tryRead(): void {
        if (process.stdin.isTTY && !process.stdin.isRaw) {
          process.stdin.setRawMode(true);
          process.stdin.resume();
          
          process.stdin.on("data", (chunk: Buffer) => {
            buffer += chunk.toString();
            
            // Normalize and check response
            const lower = buffer.toLowerCase().trim();
            if (["yes", "y"].includes(lower)) {
              console.log("\n✓ Consent granted. Proceeding with operation.\n");
              resolve(true);
            } else if (["no", "n", "cancel", "q"].includes(lower)) {
              console.log("\n✗ Consent declined. Operation cancelled.\n");
              resolve(false);
            } else if (buffer.length > 0) {
              // Clear buffer for re-reading
              process.stdin.setRawMode(false);
              process.stdin.pause();
              tryRead();
            }
          });
        } else {
          // For piped input or non-TTY, read once
          let line: string | null = null;
          const readlineSync = (require("readline-sync")).readlineSync || 
                            require("readline")?.createInterface({ input: process.stdin, output: process.stdout });
          
          if (readlineSync) {
            try {
              line = readlineSync.question("\n> ").trim().toLowerCase();
            } catch (e) {}
            
            if (line && ["yes", "y"].includes(line)) {
              console.log("\n✓ Consent granted.\n");
              resolve(true);
            } else if (line && ["no", "n", "cancel", "q", "quit"].some(k => line.startsWith(k))) {
              console.log("\n✗ Consent declined.\n");
              resolve(false);
            } else if (line) {
              // Invalid input, try again
              process.stdin.pause();
              tryRead();
            } else {
              // No response in timeout
              resolve(false);
            }
          } else {
            // Read from buffer directly
            const lower = buffer.toLowerCase().trim();
            if (["yes", "y"].includes(lower)) {
              console.log("\n✓ Consent granted.\n");
              resolve(true);
            } else if (["no", "n", "cancel", "q", "quit"].some(k => lower.startsWith(k))) {
              console.log("\n✗ Consent declined.\n");
              resolve(false);
            } else {
              // Invalid - clear and retry
              buffer = "";
              tryRead();
            }
          }
        }
      }
      
      // Try reading once first for piped input
      if (!process.stdin.isTTY) {
        let line: string | null = null;
        try {
          // For non-TTY, try to read available input or timeout
          const rl = require("readline").createInterface({ 
            input: process.stdin,
            terminal: false
          });
          
          rl.question("", (answer) => {
            line = answer.trim().toLowerCase();
            rl.close();
            
            if (["yes", "y"].includes(line)) {
              console.log("\n✓ Consent granted.\n");
              resolve(true);
            } else if (["no", "n", "cancel", "q", "quit"].some(k => line.startsWith(k))) {
              console.log("\n✗ Consent declined.\n");
              resolve(false);
            } else {
              // Invalid response
              resolve(false);
            }
          });
        } catch (e) {
          // Fallback: just read stdin once
          process.stdin.once("data", (data: Buffer) => {
            const lower = data.toString().toLowerCase().trim();
            if (["yes", "y"].includes(lower)) {
              console.log("\n✓ Consent granted.\n");
              resolve(true);
            } else if (["no", "n", "cancel", "q", "quit"].some(k => lower.startsWith(k))) {
              console.log("\n✗ Consent declined.\n");
              resolve(false);
            } else {
              resolve(false);
            }
          });
        }
      } else {
        tryRead();
      }
    });
  }
  
  /**
   * Show consent dialog in a non-blocking way for watch mode
   */
  async showNonBlockingPrompt(action: string): Promise<void> {
    console.log(`\n[${action.toUpperCase()}] Waiting for user action...`);
    
    // For watch mode, write prompt to stderr and wait
    const readline = require("readline");
    const rl = readline.createInterface({
      input: process.stdin,
      output: process.stdout
    });
    
    await new Promise<void>((resolve) => {
      rl.question("\n> ", (answer) => {
        rl.close();
        
        if (["q", "quit", "cancel"].includes(answer.toLowerCase())) {
          console.log("Cancelled by user");
          resolve();
        } else if (answer) {
          // Process the answer as action for watch mode
          console.log(`Action received: ${answer}`);
          resolve();
        } else {
          // Timeout or empty - continue with last action
          resolve();
        }
      });
    });
  }
}
