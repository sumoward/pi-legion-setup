import { basename, join } from "path";
import crypto from "crypto";
import fs from "fs";

/**
 * Output formatter for generating md/srt/txt outputs.
 */
export interface OutputOptions {
  outputPath: string;
  content: string;
  fileName?: string;
}

export interface FormatterResult {
  markdown: string;
  srt: string;
  text: string;
}

/**
 * Format transcript into multiple output formats.
 */
export class OutputFormatter {
  
  /**
   * Generate all output formats from transcript
   */
  static generateAll(
    transcriptContent: string,
    outputPath: string,
    wordTimestamps?: Array<{word: string; start: number; end: number}>
  ): FormatterResult {
    
    // Create SRT content
    const srtContent = OutputFormatter.generateSRT(transcriptContent, wordTimestamps || []);
    
    // Create Markdown content
    const mdContent = OutputFormatter.generateMarkdown(
      transcriptContent,
      outputPath,
      wordTimestamps || []
    );
    
    // Create plain text content
    const txtContent = OutputFormatter.generateText(transcriptContent);
    
    return {
      markdown: mdContent,
      srt: srtContent,
      text: txtContent,
    };
  }
  
  /**
   * Generate SRT subtitle format
   */
  private static generateSRT(
    text: string,
    wordTimestamps: Array<{word: string; start: number; end: number}>
  ): string {
    
    const lines = ["WEBVTT"];
    
    for (const ts of wordTimestamps) {
      const startSeconds = Math.floor(ts.start);
      const msStart = Math.floor((ts.start - startSeconds) * 1000).toString().padStart(2, "0");
      const endSeconds = Math.floor(ts.end);
      const msEnd = Math.floor((ts.end - endSeconds) * 1000).toString().padStart(2, "0");
      
      lines.push(`${startSeconds}:${msStart} --> ${endSeconds}:${msEnd}`);
      lines.push(ts.word);
    }
    
    // Add summary header
    const hash = crypto.createHash("md5").update(text).digest("hex").slice(0, 8);
    lines.unshift(`# Meeting Transcript (${hash})\n`);
    
    return lines.join("\n");
  }
  
  /**
   * Generate Markdown output
   */
  private static generateMarkdown(
    text: string,
    outputPath: string,
    wordTimestamps: Array<{word: string; start: number; end: number}>
  ): string {
    
    const title = this.generateTitle(text);
    let markdown = `# ${title}\n\n`;
    markdown += "---\n";
    
    // Add metadata
    const hash = crypto.createHash("md5").update(text + outputPath).digest("hex").slice(0, 16);
    markdown += `\n## Metadata\n`;
    markdown += `- **Timestamp**: ${new Date().toISOString()}\n`;
    markdown += `- **File Hash**: ${hash}\n`;
    
    // Add word-level timestamps section
    if (wordTimestamps.length > 0) {
      markdown += `\n\n---\n\n## Word-Level Timestamps\n`;
      
      // Group by line for readability (every ~10 words or newline)
      let currentTime = 0;
      const linesByTime: string[] = [];
      
      wordTimestamps.forEach((ts, index) => {
        if (index > 0 && index % 10 === 0 && ts.start >= (wordTimestamps[index - 1].start + 2)) {
          linesByTime.push(linesByTime.join(" | "));
          linesByTime.length = 0;
        }
        
        const startTime = new Date(ts.start).toISOString().substr(11, 8);
        const endTime = new Date(ts.end).toISOString().substr(11, 8);
        
        linesByTime.push(`[${startTime}-${endTime}] \`${ts.word}\``);
      });
      
      linesByTime.push(linesByTime.join(" | "));
      markdown += `\n${linesByTime[0] || ""}`;
    }
    
    // Add plain text transcript
    markdown += `\n\n---\n\n## Plain Text Transcript\n`;
    const simpleText = this.cleanForMarkdown(text);
    markdown += simpleText.split(" ").join("\n ");
    
    return markdown;
  }
  
  /**
   * Generate plain text output
   */
  private static generateText(text: string): string {
    let result = "Meeting Transcript\n";
    result += "====================\n\n";
    result += "---\n\n";
    
    // Add word-level timing information
    const hash = crypto.createHash("md5").update(text).digest("hex");
    result += `Hash: ${hash}\n`;
    result += "\n---\n\n";
    
    // Simple word-based formatting with minimal timestamps
    const words = text.split(" ");
    let line = "";
    
    for (const word of words) {
      line += word + " ";
      
      // Newline every ~50 chars or at sentence boundary
      if (line.length >= 80 || /^[.!?]$/.test(word)) {
        result += line.trim() + "\n";
        line = "";
      }
    }
    
    if (line) {
      result += line.trim();
    }
    
    return result;
  }
  
  /**
   * Generate clean title from transcript
   */
  private static generateTitle(text: string): string {
    const shortText = text.split(" ")[0] || "Transcript";
    // Sanitize for filename/title
    return shortText.replace(/["<>\'?:&]/g, "").slice(0, 50);
  }
  
  /**
   * Clean text for markdown output
   */
  private static cleanForMarkdown(text: string): string {
    let cleaned = text
      .replace(/[\u2019\u2018]/g, "'") // Smart quotes to apostrophes
      .replace(/[*`_^~\n]/g, "")       // Remove markdown special chars
      .replace(/</g, "&lt;")            // HTML entities
      .replace(/>/g, "&gt;");
    
    return cleaned;
  }
}

/**
 * Save outputs to filesystem
 */
export function saveOutputs(
  results: FormatterResult,
  outputPath: string
): void {
  
  mkdirs(outputPath); // Ensure directory exists
  
  // SRT output
  if (results.srt) {
    const srtFilename = basename(outputPath).replace(/\.(mp3|wav|m4a)/, ".srt");
    fs.writeFileSync(join(outputPath, srtFilename), results.srt + "\n");
  }
  
  // Markdown output
  if (results.markdown) {
    const mdFilename = basename(outputPath).replace(/\.(mp3|wav|m4a)/, ".md");
    fs.writeFileSync(join(outputPath, mdFilename), `# ${basename(outputPath)}\n\n${results.markdown}`);
  }
  
  // Text output
  if (results.text) {
    const txtFilename = basename(outputPath).replace(/\.(mp3|wav|m4a)/, ".txt");
    fs.writeFileSync(join(outputPath, txtFilename), results.text + "\n");
  }
}

/**
 * Exported utility function for SRT generation (for testing and standalone use)
 */
export function generateSRT(
  text: string,
  wordTimestamps: Array<{word: string; start: number; end: number}>
): string {
  const lines = ["WEBVTT"];
  
  for (const ts of wordTimestamps) {
    const startSeconds = Math.floor(ts.start);
    const msStart = Math.floor((ts.start - startSeconds) * 1000).toString().padStart(2, "0");
    const endSeconds = Math.floor(ts.end);
    const msEnd = Math.floor((ts.end - ts.end) * 1000).toString().padStart(2, "0");
    
    lines.push(`${startSeconds}:${msStart} --> ${endSeconds}:${msEnd}`);
    lines.push(ts.word);
  }
  
  const hash = crypto.createHash("md5").update(text).digest("hex").slice(0, 8);
  lines.unshift(`# Meeting Transcript (${hash})\n`);
  
  return lines.join("\n");
}

/**
 * Create directories recursively
 */
function mkdirs(path: string): void {
  if (!fs.existsSync(path)) {
    fs.mkdirSync(path, { recursive: true });
  }
}
