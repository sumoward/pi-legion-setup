import { basename, join } from "path";
import crypto from "crypto";
import fs from "fs/promises";
import path from "path";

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
   * Generate SRT subtitle format with proper WEBVTT structure
   */
  static generateSRT(
    text: string,
    wordTimestamps: Array<{word: string; start: number; end: number}>
  ): string {
    const lines: string[] = [];
    
    // SRT header line
    lines.push("WEBVTT");
    
    if (wordTimestamps.length === 0) {
      // No timestamps: create single subtitle block covering full text with default timing
      lines.push("1"); // Index
      lines.push("00:00:00,000 --> 00:00:10,000"); // Default timing (10 seconds)
      lines.push(text); // Full text content
      lines.push(""); // Blank line separator
    } else {
      let index = 1;
      
      for (const ts of wordTimestamps) {
        const startSeconds = Math.floor(ts.start);
        const msStart = Math.floor((ts.start - startSeconds) * 1000).toString().padStart(3, "0");
        const endSeconds = Math.floor(ts.end);
        const msEnd = Math.floor((ts.end - endSeconds) * 1000).toString().padStart(3, "0");
        
        lines.push(index.toString()); // Index
        lines.push(`${startSeconds}:${msStart.padStart(2, '0')} --> ${endSeconds}:${msEnd.padStart(2, '0')}`); // Timing line
        lines.push(ts.word); // Text content for this word
        index++;
      }
      
      // Add blank line after last block per SRT standard
      lines.push("");
    }
    
    return lines.join("\n");
  }

  /**
   * Generate plain text format (words on separate lines)
   */
  static generateText(text: string): string {
    const normalized = text.replace(/\s+/g, " ").trim();
    // Words on separate lines for cleaner reading
    return normalized.split(" ").map(w => w).join("\n");
  }

  /**
   * Generate Markdown format with header and content
   */
  static generateMarkdown(text: string, outputDir: string, wordTimestamps?: Array<{word: string; start: number; end: number}>): string {
    const hash = crypto.createHash("md5").update(text).digest("hex").slice(0, 8);
    const tsCount = wordTimestamps?.length || 0;
    
    return `# Transcript Metadata\n\n- **Hash**: ${hash}\n- **Word Count**: ${tsCount} words\n\n${text}`;
  }

  /**
   * Save outputs to filesystem
   */
  static async saveOutputs(results: FormatterResult, outputPath: string): Promise<void> {
    const existsSync = (fs as any).existsSync || (() => false);
    
    // Ensure directory exists
    try {
      if (!existsSync(outputPath)) {
        await fs.mkdir(outputPath, { recursive: true });
      }
    } catch {
      // Ignore filesystem errors
    }
    
    // SRT output
    if (results.srt) {
      const srtFilename = basename(outputPath).replace(/\.(mp3|wav|m4a)/i, ".srt");
      await fs.writeFile(join(outputPath, srtFilename), results.srt + "\n");
    }
    
    // Markdown output
    if (results.markdown) {
      const mdFilename = basename(outputPath).replace(/\.(mp3|wav|m4a)/i, ".md");
      await fs.writeFile(join(outputPath, mdFilename), `# ${basename(outputPath)}\n\n${results.markdown}`);
    }
    
    // Text output
    if (results.text) {
      const txtFilename = basename(outputPath).replace(/\.(mp3|wav|m4a)/i, ".txt");
      await fs.writeFile(join(outputPath, txtFilename), results.text + "\n");
    }
  }

}

export type { FormatterResult };
