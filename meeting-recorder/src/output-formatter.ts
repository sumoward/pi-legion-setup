import { basename, join } from "path";
import crypto from "crypto";
import fs from "fs/promises";

export interface FormatterResult {
  markdown: string;
  srt: string;
  text: string;
}

/**
 * Format transcript into multiple output formats.
 */
export class OutputFormatter {
  
  static generateAll(
    transcriptContent: string,
    outputPath: string,
    wordTimestamps?: Array<{word: string; start: number; end: number}>
  ): FormatterResult {
    
    const srtContent = OutputFormatter.generateSRT(transcriptContent, wordTimestamps || []);
    const mdContent = OutputFormatter.generateMarkdown(
      transcriptContent,
      outputPath,
      wordTimestamps || []
    );
    const txtContent = OutputFormatter.generateText(transcriptContent);
    
    return { markdown: mdContent, srt: srtContent, text: txtContent };
  }

  /**
   * Generate SRT subtitle format (NOT WEBVTT)
   * Format: index number, timing line, text, blank line per block
   */
  static generateSRT(
    text: string,
    wordTimestamps: Array<{word: string; start: number; end: number}>
  ): string {
    const lines: string[] = [];
    
    // NO WEBVTT header - SRT uses numbered blocks only
    
    if (wordTimestamps.length === 0) {
      // No timestamps: single subtitle block covering full text with default timing
      lines.push("1");                    // Index number
      lines.push("00:00:00,000 --> 00:00:10,000"); // Default timing
      lines.push(text);                  // Full text content
    } else {
      let index = 1;
      
      for (const ts of wordTimestamps) {
        const startSeconds = Math.floor(ts.start);
        const msStart = Math.floor((ts.start - startSeconds) * 1000).toString().padStart(3, "0");
        const endSeconds = Math.floor(ts.end);
        const msEnd = Math.floor((ts.end - endSeconds) * 1000).toString().padStart(3, "0");
        
        lines.push(index.toString());     // Index number (required by SRT)
        lines.push(`${startSeconds}:${msStart.padStart(2, '0')} --> ${endSeconds}:${msEnd.padStart(2, '0')}`);
        lines.push(ts.word);              // Text content for this word/time block
        index++;
      }
    }
    
    // Add blank line separator after last block (SRT standard)
    lines.push("");
    
    return lines.join("\n");
  }

  static generateText(text: string): string {
    const normalized = text.replace(/\s+/g, " ").trim();
    return normalized.split(" ").map(w => w).join("\n");
  }

  static generateMarkdown(text: string, outputDir: string, wordTimestamps?: Array<{word: string; start: number; end: number}>): string {
    const hash = crypto.createHash("md5").update(text).digest("hex").slice(0, 8);
    const tsCount = wordTimestamps?.length || 0;
    
    return `# Transcript Metadata\n\n- **Hash**: ${hash}\n- **Word Count**: ${tsCount} words\n\n${text}`;
  }

  static async saveOutputs(results: FormatterResult, outputPath: string): Promise<void> {
    // Ensure directory exists
    await fs.mkdir(outputPath, { recursive: true });
    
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
