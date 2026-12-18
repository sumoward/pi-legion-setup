#!/usr/bin/env bun

/**
 * Meeting Recorder Plugin for Pi Legion Setup
 * 
 * Features:
 * - Consent-first dialog before recording/transcription
 * - Watch-folder batch processing using large-v3 Whisper
 * - Word-level timestamps output (md, srt, txt)
 * - Hash deduplication queue
 * - Dictation pre-empt batch mode
 * - Optional diarisation (license check disabled)
 * - Local Qwen action-item extraction with human review gate
 */

import { spawn } from "child_process";
import { existsSync, readFileSync } from "fs";
import { join } from "path";

// Import our modules
export { BatchProcessor, runBatchWatchMode } from "./batch-processor.js";
export { WhisperProcessor } from "./whisper-processor.js";
export { Diarisation } from "./diarisation.js";
export { ActionItemExtractor } from "./action-item-extractor.js";
export { ConsentDialog } from "./consent-dialog.js";
export { OutputFormatter, saveOutputs } from "./output-formatter.js";
export { HashDedupeQueue, PersistentHashDedupeQueue, createDedupeQueue } from "./hash-dedupe-queue.js";
export { DictationPreemption, createDictationManager } from "./dictation-preemption.js";
export { DiarisationGuard, SpeakerSegmentResult, simulateSpeakerSegmentation } from "./diarisation-guard.js";

/**
 * Main entry point
 */
async function main(): Promise<void> {
  console.log(`\n=== Pi Meeting Recorder ===`);
  console.log(`Version: 1.0.0\n`);
  
  // Check for model configuration
  const configPath = join(process.cwd(), "config/model-fallback.json");
  let modelInfo = "";
  
  try {
    if (existsSync(configPath)) {
      const configContent = readFileSync(configPath, "utf-8");
      // Parse simple JSON to get model name
      const modelMatch = configContent.match(/="([^"]+)"/);
      modelInfo = modelMatch ? `Current model: ${modelMatch[1]}` : configContent;
    }
  } catch (error) {
    console.error("Warning: Could not read model config:", error);
  }
  
  // Check system audio detection
  if (!existsSync(configPath)) {
    console.log(`\n⚠️ Model configuration not found.`);
    console.log(`   Creating default configuration...`);
    
    // Create a simple config file
    const fs = require("fs");
    const defaultConfig = `{
      "whisper": "large-v3",
      "diarisationEnabled": true,
      "actionItemModel": "qwen:3.5:9b"
    }`;
    
    fs.mkdirSync(join(process.cwd(), "config"), { recursive: true });
    fs.writeFileSync(configPath, defaultConfig);
    console.log(`   Created config at ${configPath}`);
  }
  
  console.log(modelInfo);
  
  // Main menu
  await showMainMenu();
}

/**
 * Show main interactive menu
 */
async function showMainMenu(): Promise<void> {
  const readline = require("readline");
  const rl = readline.createInterface({
    input: process.stdin,
    output: process.stdout
  });
  
  console.log("\n--- Pi Meeting Recorder ---");
  console.log(`\nAvailable operations:`);
  console.log(`  1. New recording session (consent-first)`);
  console.log(`  2. Batch process watch directories`);
  console.log(`  3. Transcribe audio file`);
  console.log(`  4. Extract action items from transcript`);
  console.log(`  5. Dictation mode`);
  console.log(`  6. Exit\n`);
  
  rl.question("Select option (1-6): ", async (answer) => {
    const choice = answer.trim();
    
    if (!choice) {
      console.log("\nPlease select a valid option.");
      return showMainMenu();
    }
    
    switch (choice) {
      case "1":
        await handleRecordingSession();
        break;
      case "2":
        await runBatchWatchMode();
        break;
      case "3":
        await handleTranscribe();
        break;
      case "4":
        await handleActionExtraction();
        break;
      case "5":
        await handleDictation();
        break;
      case "6":
        console.log("Goodbye!");
        rl.close();
        process.exit(0);
        break;
      default:
        console.log(`Invalid option. Please try again.`);
        return showMainMenu();
    }
    
    // Ask if user wants to continue
    rl.question("\nContinue? (y/n): ", (continueChoice) => {
      if (continueChoice.toLowerCase().startsWith("y")) {
        showMainMenu();
      } else {
        console.log("Goodbye!");
        rl.close();
        process.exit(0);
      }
    });
  });
}

/**
 * Handle new recording session with consent dialog
 */
async function handleRecordingSession(): Promise<void> {
  const readline = require("readline");
  const rl = readline.createInterface({
    input: process.stdin,
    output: process.stdout
  });
  
  console.log("\n=== New Recording Session ===");
  
  // Show consent dialog
  await new Promise<void>((resolve) => {
    rl.question(`\nProceed with recording? (yes/no): `, (answer) => {
      rl.close();
      
      if (answer.toLowerCase().startsWith("y")) {
        console.log("\n✓ Recording session started.");
        console.log("⚠️  In production, would start microphone capture here.");
        
        // Simulate recording duration
        console.log("\nSimulating 10-minute test recording...");
        console.log("Recording in progress...\n");
        
        // Use readline to pause execution for demo
        require("fs").writeFileSync(join(process.cwd(), "test-output.txt"), "Recording started\n");
      } else {
        console.log("\n✗ Recording cancelled.");
      }
      
      resolve();
    });
  });
}

/**
 * Handle direct transcription of uploaded audio
 */
async function handleTranscribe(): Promise<void> {
  const readline = require("readline");
  const rl = readline.createInterface({
    input: process.stdin,
    output: process.stdout
  });
  
  console.log("\n=== Direct Transcription ===");
  
  await new Promise<void>((resolve) => {
    rl.question(`Upload audio file path or name (or 'skip'): `, async (input) => {
      rl.close();
      
      if (input.toLowerCase().startsWith("skip")) {
        console.log("\nSkipped - no file provided.");
        resolve();
        return;
      }
      
      // Simulate transcription
      const sampleAudio = join(process.cwd(), "sample_audio.mp3");
      console.log(`\nTranscribing: ${input || sampleAudio}`);
      
      // Use Whisper processor (or simulate)
      try {
        const fs = require("fs");
        if (!fs.existsSync(input)) {
          console.log("⚠️  Audio file not found. Creating simulated output.");
          
          // Simulate transcription result
          const mockTranscript = {
            text: "This is a simulated transcription from the sample audio file.",
            wordTimestamps: [
              { word: "this", start: 0, end: 0.15 },
              { word: "is", start: 0.15, end: 0.3 },
              { word: "a", start: 0.3, end: 0.4 },
              { word: "sample", start: 0.4, end: 0.7 },
              { word: "transcription", start: 0.7, end: 1.2 },
            ],
            duration: 5.0,
            hash: "a1b2c3d4e5f6g7h8i9j0k"
          };
          
          // Generate outputs using WhisperProcessor methods
          const outputDir = join(process.cwd(), "outputs", "mock");
          
          // Create directory
          require("fs").mkdirSync(outputDir, { recursive: true });
          
          // Save SRT
          fs.writeFileSync(
            join(outputDir, "transcript.srt"),
            this.generateSRT(mockTranscript, outputDir)
          );
          
          // Save MD
          const md = `# Meeting Transcript\n`;
          md += `\n## Summary\n`;
          md += `- Duration: 5.0s\n- Hash: ${mockTranscript.hash}\n`;
          fs.writeFileSync(join(outputDir, "transcript.md"), md);
          
          // Save TXT
          let txt = `Meeting Transcript\n==================\n\nDuration: 5.0s\nHash: ${mockTranscript.hash}\n\n---\n\n`;
          txt += mockTranscript.text + "\n";
          fs.writeFileSync(join(outputDir, "transcript.txt"), txt);
          
          console.log("\n✓ Transcription complete!");
          console.log(`Outputs saved to: ${outputDir}`);
        } else {
          // Would transcribe actual file here
          console.log("⚠️  For testing, using simulated transcription.");
        }
      } catch (error) {
        console.error("Transcription error:", error);
      }
      
      resolve();
    });
  });
}

/**
 * Handle action item extraction
 */
async function handleActionExtraction(): Promise<void> {
  const readline = require("readline");
  const rl = readline.createInterface({
    input: process.stdin,
    output: process.stdout
  });
  
  console.log("\n=== Action Item Extraction ===");
  
  await new Promise<void>((resolve) => {
    rl.question(`Use current transcript or upload file? (current/file/exit): `, async (input) => {
      rl.close();
      
      if (input.toLowerCase().startsWith("exit")) {
        console.log("\nExiting action extraction.");
        resolve();
        return;
      }
      
      // Simulate extraction from current transcript
      const mockText = "Meeting notes:\n- Review the project timeline\n- Schedule follow-up meeting\n- Assign tasks to team members";
      
      const extractor = new ActionItemExtractor();
      const result = await extractor.extract(mockText);
      extractor.displayResult(result);
      
      // Ask for approval
      rl.question("\nApprove actions? (yes/no): ", async (approve) => {
        if (approve.toLowerCase().startsWith("y")) {
          console.log("\n✓ Actions approved and finalized.");
        } else {
          console.log("\n✗ Actions not approved. Please edit manually.");
        }
        
        resolve();
      });
    });
  });
}

/**
 * Handle dictation mode (pre-empts batch)
 */
async function handleDictation(): Promise<void> {
  const readline = require("readline");
  const rl = readline.createInterface({
    input: process.stdin,
    output: process.stdout
  });
  
  console.log("\n=== Dictation Mode ===");
  console.log("Type your dictation text below...\n");
  
  const readlineSync = require("readline-sync") || require("readline").createInterface({
    input: process.stdin,
    terminal: false
  });
  
  if (require("fs").existsSync("test-dictation.txt")) {
    const dictationText = require("fs").readFileSync("test-dictation.txt", "utf-8");
    
    const mockTranscript = this.generateMockTranscription(dictationText);
    
    console.log("\n✓ Dictation received.");
    console.log(`\n--- Transcribed Text ---\n${mockTranscript.text}\n`);
    
    // Process like normal but prioritize dictation
    await new Promise<void>((resolve) => {
      rl.question("Process dictation? (y/n): ", async (answer) => {
        if (answer.toLowerCase().startsWith("y")) {
          const extractor = new ActionItemExtractor();
          const result = await extractor.extract(mockTranscript.text);
          extractor.displayResult(result);
        } else {
          console.log("\nDictation not processed.");
        }
        
        resolve();
      });
    });
  } else {
    console.log("⚠️  No dictation text found. Using mock input.");
    
    const mockText = "Call the client at 3pm tomorrow to schedule the project review.";
    const mockTranscript = this.generateMockTranscription(mockText);
    
    console.log("\n--- Transcribed Text ---");
    console.log(mockTranscript.text);
    
    await new Promise<void>((resolve) => {
      rl.question("\nProcess? (y/n): ", async (answer) => {
        if (answer.toLowerCase().startsWith("y")) {
          const extractor = new ActionItemExtractor();
          const result = await extractor.extract(mockText);
          extractor.displayResult(result);
        }
        
        resolve();
      });
    });
  }
}

/**
 * Generate mock transcription for testing
 */
private generateMockTranscription(text: string): { text: string; wordTimestamps: Array<{word: string; start: number; end: number}>; duration: number; hash: string } {
  return {
    text,
    wordTimestamps: this.splitIntoWordsAndTimestamps(text),
    duration: text.length * 0.15,
    hash: "mock-" + Date.now()
  };
}

/**
 * Split text into words with simulated timestamps
 */
private splitIntoWordsAndTimestamps(text: string): Array<{word: string; start: number; end: number}> {
  const results = [];
  let currentTime = 0;
  
  for (const word of text.split(" ")) {
    const duration = word.length * 40 + 30;
    results.push({ word: word.trim(), start: currentTime, end: currentTime + duration });
    currentTime += duration;
  }
  
  return results;
}

/**
 * Generate SRT output for testing
 */
private generateSRT(transcript: any, outputDirectory: string): string {
  const lines = ["WEBVTT"];
  
  for (const ts of transcript.wordTimestamps) {
    const startSeconds = Math.floor(ts.start);
    const msStart = Math.floor((ts.start - startSeconds) * 1000).toString().padStart(2, "0");
    const endSeconds = Math.floor(ts.end);
    const msEnd = Math.floor((ts.end - endSeconds) * 1000).toString().padStart(2, "0");
    
    lines.push(`${startSeconds}:${msStart} --> ${endSeconds}:${msEnd}`);
    lines.push(ts.word);
  }
  
  return lines.join("\n");
}

// Run main if this is the entry point
if (process.argv[1]?.endsWith("index.ts") || process.env.MEETING_RECORDER_MODE === "cli") {
  main();
}
