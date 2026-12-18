/**
 * Whisper processor for audio transcription with real multipart POST to localhost:8765
 * Proper multipart/form-data format with separate fields and raw binary upload
 */

import path from "node:path";
import crypto from "node:crypto";
import process from "node:process";

export interface WhisperTranscriptResult {
  text: string;
  wordTimestamps: Array<{word: string; start: number; end: number}>;
  duration: number;
  hash: string;
}

const WHISPER_URL = "http://127.0.0.1:8765/v1/audio/transcriptions";
const WHISPER_MODEL = "large-v3-turbo";

export class WhisperProcessor {
  private url: string = WHISPER_URL;

  constructor() {}

  async processFile(filePath: string): Promise<WhisperTranscriptResult> {
    console.log(`Processing file: ${filePath}`);

    const fileBuffer = await this.readFileAsBuffer(filePath);
    
    if (fileBuffer.length === 0) {
      throw new Error(`Failed to read file ${filePath}: File is empty or unreadable`);
    }

    console.log(`File size: ${fileBuffer.length} bytes`);

    const boundary = "----WHISPER_BOUNDARY_" + crypto.randomBytes(16).toString("hex").toUpperCase();
    const ext = filePath.split(".").pop()?.toLowerCase();
    let mimeType = "application/octet-stream";
    if (ext === "mp3") mimeType = "audio/mpeg";
    else if (ext === "wav") mimeType = "audio/wav";
    else if (ext === "flac") mimeType = "audio/x-flac";

    // Build multipart body with proper FormData-like structure:
    // Each field: --boundary, Content-Disposition header, blank line, content, blank line
    const fileHeader = `\r\nContent-Disposition: form-data; name="file"; filename="${path.basename(filePath)}"\r\nContent-Type: ${mimeType}\r\n\r\n`;
    
    // For this Whisper API implementation:
    // - model/response_format/timestamp_granularities are typically URL query params
    // - But some services accept them in form body, so we include as form fields too
    const paramFields = [
      { name: "model", value: WHISPER_MODEL },
      { name: "response_format", value: "verbose_json" },
      { name: "timestamp_granularities[words]", value: "true" }
    ];

    // Build multipart body as buffer with proper structure
    const parts: string[] = [];
    
    parts.push(`--${boundary}`);
    
    for (const param of paramFields) {
      parts.push(`Content-Disposition: form-data; name="${param.name}"`);
      parts.push("");
      parts.push(param.value);
    }
    
    // Now add the file binary content with proper header
    parts.push(fileHeader);
    
    // Push raw file bytes as string (node fs handles binary, but for multipart we need to embed)
    // Use Buffer.toString('latin1') to preserve raw bytes in the multipart stream
    const rawFileBytes = fileBuffer.toString("latin1");  // latin1 preserves all byte values
    
    parts.push(rawFileBytes);
    
    parts.push(`--${boundary}--`);
    
    const formData = parts.join("\r\n") + "\r\n";
    const contentLength = Buffer.byteLength(formData, "latin1");
    
    const headers = {
      "Content-Type": `multipart/form-data; boundary=${boundary}`,
      "Content-Length": contentLength.toString(),
      "Accept": "application/json",
      "Connection": "keep-alive",
    };

    console.log(`Making HTTP POST to ${this.url} with model=large-v3-turbo`);

    try {
      const response = await this.httpRequest(headers, formData);
      
      if (!response.ok) {
        const errorText = await response.text();
        throw new Error(`Whisper API error ${response.status}: ${errorText}`);
      }

      const jsonBody = await response.json();
      console.log("Whisper response received:", "model" in jsonBody ? jsonBody.model : "unknown");

      let transcriptText = "";
      let durationSeconds = 0;
      
      if (jsonBody.text) {
        transcriptText = jsonBody.text;
      } else if ("text" in jsonBody) {
        transcriptText = (jsonBody as any).text;
      } else if (Array.isArray(jsonBody.choices)) {
        const choice = jsonBody.choices[0];
        transcriptText = choice.message?.content || "";
      } else {
        throw new Error("Unexpected Whisper response format - no text field found");
      }

      durationSeconds = Number(jsonBody.duration) || 0;

      // Parse word-level timestamps from actual service response
      const wordTimestamps: Array<{word: string; start: number; end: number}> = [];
      const tsFields = ["words", "word_timestamps"];
      const timestampField = tsFields.find(field => field in jsonBody);
      
      if (timestampField && Array.isArray(jsonBody[timestampField])) {
        for (const wt of jsonBody[timestampField]) {
          const startTime = Number(wt.start) || 0;
          const endTime = Number(wt.end) || 0;
          const wordText = String(wt.word).trim();
          if (wordText && !isNaN(startTime)) {
            wordTimestamps.push({ word: wordText, start: startTime, end: endTime });
          }
        }
      }

      // Compute hash from actual response text
      const hashBuffer = Buffer.from(transcriptText);
      const hash = crypto.createHash("md5").update(hashBuffer).digest("hex");

      console.log(`Transcript generated (${durationSeconds}s): ${transcriptText.length} chars, hash: ${hash.slice(0, 8)}...`);
      console.log("Word timestamps found:", wordTimestamps.length > 0 ? "yes" : "none (service did not provide)");

      return {
        text: transcriptText,
        wordTimestamps,
        duration: durationSeconds,
        hash,
      };
    } catch (err) {
      console.log(`HTTP request failed to ${this.url}: ${String(err).slice(0, 100)}...`);
      throw err; // Honest connection error for development debugging
    }
  }

  private async readFileAsBuffer(filePath: string): Promise<Buffer> {
    try {
      const fs = await import("node:fs");
      return fs.default.readFileSync(filePath);
    } catch (error) {
      throw new Error(`Failed to read file ${filePath}: ${String(error).split('\n')[0]}`);
    }
  }

  private async httpRequest(headers: Record<string, string>, body: string): Promise<{ok: boolean; status: number; json: () => Promise<any>; text: () => Promise<string>}> {
    return new Promise(async (resolve, reject) => {
      const http = await import("node:http");
      
      let requestTimeoutId: NodeJS.Timeout | null = null;
      const REQUEST_TIMEOUT_MS = parseInt(process.env.HTTP_TIMEOUT_MS || "3000", 10);
      
      try {
        const reqOptions = {
          hostname: "127.0.0.1",
          port: 8765,
          path: "/v1/audio/transcriptions",
          method: "POST",
          headers,
        };
        
        const httpModule = process.env.HTTPS_DISABLED === "true" 
          ? http : (await import("node:https")).default;
          
        const req = httpModule.request(reqOptions, (res) => {
          let data = "";
          res.on("data", (chunk) => { data += chunk; });
          res.on("end", () => {
            try {
              const parsed = JSON.parse(data);
              const statusCode = res.statusCode || 0;
              resolve({
                ok: statusCode >= 200 && statusCode < 300,
                status: statusCode,
                json: async () => parsed,
                text: async () => data,
              });
            } catch (parseErr) {
              resolve({
                ok: false,
                status: (res.statusCode || 500),
                json: async () => ({ error: String(parseErr) }),
                text: async () => data,
              });
            }
          });
        });

        req.on("error", (err) => {
          if (requestTimeoutId != null) clearTimeout(requestTimeoutId);
          reject(new Error(`HTTP connection failed: ${String(err).slice(0, 50)}`));
        });

        if (REQUEST_TIMEOUT_MS > 0) {
          requestTimeoutId = setTimeout(() => {
            req.destroy();
            reject(new Error(`HTTP request timeout after ${REQUEST_TIMEOUT_MS}ms`));
          }, REQUEST_TIMEOUT_MS);
        }

        req.write(body);
        req.end();
      } catch (err) {
        if (requestTimeoutId != null) clearTimeout(requestTimeoutId);
        reject(err);
      }
    });
  }

}

export default WhisperProcessor;
