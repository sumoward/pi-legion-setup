import { basename, join } from "node:path";
import fs from "node:fs/promises";
import type { WordTimestamp } from "./whisper-processor.js";

export interface FormatterResult { markdown: string; srt: string; text: string }

function srtTime(seconds: number): string {
  const ms = Math.max(0, Math.round(seconds * 1000));
  const h = Math.floor(ms / 3_600_000);
  const m = Math.floor((ms % 3_600_000) / 60_000);
  const s = Math.floor((ms % 60_000) / 1000);
  const r = ms % 1000;
  const p = (n: number, w = 2) => String(n).padStart(w, "0");
  return `${p(h)}:${p(m)}:${p(s)},${p(r, 3)}`;
}

export class OutputFormatter {
  static generateAll(text: string, _outputPath: string, wordTimestamps: WordTimestamp[] = []): FormatterResult {
    return {
      markdown: OutputFormatter.generateMarkdown(text, wordTimestamps),
      srt: OutputFormatter.generateSRT(text, wordTimestamps),
      text: OutputFormatter.generateText(text),
    };
  }

  /** Proper SRT: numbered cues, HH:MM:SS,mmm --> HH:MM:SS,mmm, blank line between. No WEBVTT header. */
  static generateSRT(text: string, wordTimestamps: WordTimestamp[] = []): string {
    if (wordTimestamps.length === 0) {
      return text.trim() ? `1\n00:00:00,000 --> 00:00:10,000\n${text.trim()}\n` : "";
    }
    const cues: string[] = [];
    const perCue = 7;
    for (let i = 0; i < wordTimestamps.length; i += perCue) {
      const group = wordTimestamps.slice(i, i + perCue);
      const start = group[0].start;
      const end = Math.max(group[group.length - 1].end, start + 0.1);
      cues.push(`${cues.length + 1}\n${srtTime(start)} --> ${srtTime(end)}\n${group.map((w) => w.word.trim()).join(" ")}`);
    }
    return cues.join("\n\n") + "\n";
  }

  static generateText(text: string): string {
    return text.replace(/\s+/g, " ").trim() + "\n";
  }

  static generateMarkdown(text: string, wordTimestamps: WordTimestamp[] = []): string {
    const lines = wordTimestamps.length
      ? wordTimestamps.map((w) => `- [${w.start.toFixed(2)}s–${w.end.toFixed(2)}s] ${w.word.trim()}`).join("\n")
      : "(no word timestamps)";
    return `# Transcript\n\n${text.trim()}\n\n## Word timestamps\n\n${lines}\n`;
  }

  static async saveOutputs(
    results: FormatterResult,
    outputPath: string,
    base = basename(outputPath).replace(/\.[^.]+$/, "") || "transcript",
  ): Promise<void> {
    await fs.mkdir(outputPath, { recursive: true });
    const outputs = [["srt", results.srt], ["md", results.markdown], ["txt", results.text]];
    for (let index = 1; ; index++) {
      const stem = index === 1 ? base : `${base}.${index}`;
      const created: string[] = [];
      try {
        for (const [extension, content] of outputs) {
          const path = join(outputPath, `${stem}.${extension}`);
          const file = await fs.open(path, "wx");
          created.push(path);
          try {
            await file.writeFile(content);
          } finally {
            await file.close();
          }
        }
        return;
      } catch (error) {
        await Promise.all(created.map((path) => fs.unlink(path)));
        if ((error as NodeJS.ErrnoException).code !== "EEXIST") throw error;
      }
    }
  }
}
