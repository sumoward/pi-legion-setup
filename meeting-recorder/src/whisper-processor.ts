/**
 * Whisper processor: real binary FormData POST to the local Whisper service.
 * No simulation fallback: connection or HTTP errors throw.
 */
import path from "node:path";
import fs from "node:fs/promises";
import crypto from "node:crypto";
import { defaultConfig } from "./config.js";
import { ConsentDialog, requireTranscriptionConsent } from "./consent-dialog.js";

export const WHISPER_URL = "http://127.0.0.1:8765/v1/audio/transcriptions";
/** The CPU copy that runs beside Basalt, tried when nothing answers on the default address. */
export const WHISPER_CPU_URL = "http://127.0.0.1:8766/v1/audio/transcriptions";
export const WHISPER_MODEL = defaultConfig.whisperModel;

export interface WordTimestamp { word: string; start: number; end: number }
export interface WhisperSegment { start: number; end: number; text?: string; words?: WordTimestamp[] }

export interface WhisperTranscriptResult {
  ok: boolean;
  status: number;
  text: string;
  json: () => Promise<unknown>;
  duration: number;
  language?: string;
  segments: WhisperSegment[] | null;
  hash: string;
  wordTimestamps: WordTimestamp[];
}

type FetchFn = typeof fetch;

export class WhisperProcessor {
  private url: string;
  private timeoutMs: number;
  private fetchFn: FetchFn;
  private model: string;
  private consentDialog?: ConsentDialog;

  constructor(options: { url?: string; timeoutMs?: number; fetchFn?: FetchFn; consentDialog?: ConsentDialog } = {}) {
    this.url = options.url ?? process.env.WHISPER_URL ?? WHISPER_URL;
    this.timeoutMs = options.timeoutMs ?? Number(process.env.WHISPER_TIMEOUT_MS ?? 600_000);
    this.fetchFn = options.fetchFn ?? fetch;
    this.model = process.env.MEETING_WHISPER_MODEL || WHISPER_MODEL;
    this.consentDialog = options.consentDialog;
  }

  async processFile(filePath: string): Promise<WhisperTranscriptResult> {
    const { fileBuffer, hash } = await this.readAndHashFile(filePath);
    return this.processBuffer(fileBuffer, path.basename(filePath), hash);
  }

  async readAndHashFile(filePath: string) {
    const fileBuffer = await fs.readFile(filePath);
    if (fileBuffer.length === 0) throw new Error(`File is empty: ${filePath}`);
    const hash = crypto.createHash("md5").update(fileBuffer).digest("hex");
    return { fileBuffer, hash };
  }

  async processBuffer(fileBuffer: Buffer<ArrayBuffer>, filename: string, hash: string): Promise<WhisperTranscriptResult> {
    await requireTranscriptionConsent(this.consentDialog, filename);
    const form = new FormData();
    form.append("file", new Blob([fileBuffer]), filename);
    form.append("model", this.model);
    form.append("response_format", "verbose_json");
    form.append("timestamp_granularities[]", "word");

    let url = this.url;
    const post = () => this.fetchFn(url, {
      method: "POST",
      body: form,
      redirect: "error",
      signal: AbortSignal.timeout(this.timeoutMs),
    });
    let response: Response;
    try {
      response = await post().catch((err) => {
        if (url !== WHISPER_URL || err?.name === "TimeoutError") throw err;
        url = WHISPER_CPU_URL;
        return post();
      });
    } catch (err) {
      throw new Error(`Whisper request to ${url} failed: ${err instanceof Error ? err.message : String(err)}`);
    }

    const raw = await response.text();
    if (!response.ok) {
      throw new Error(`Whisper HTTP ${response.status} from ${url}: ${raw.slice(0, 300)}`);
    }
    let parsed: any;
    try { parsed = JSON.parse(raw); }
    catch { throw new Error(`Whisper returned non-JSON response: ${raw.slice(0, 200)}`); }

    const segments: WhisperSegment[] | null = Array.isArray(parsed.segments) ? parsed.segments : null;
    const wordTimestamps: WordTimestamp[] =
      (Array.isArray(parsed.words) ? parsed.words : segments?.flatMap((s) => s.words ?? []) ?? [])
        .map((w: any) => ({ word: String(w.word), start: Number(w.start), end: Number(w.end) }));

    return {
      ok: true,
      status: response.status,
      text: typeof parsed.text === "string" ? parsed.text : "",
      json: () => Promise.resolve(parsed),
      duration: Number(parsed.duration ?? 0),
      language: parsed.language,
      segments,
      hash,
      wordTimestamps,
    };
  }
}

export default WhisperProcessor;
