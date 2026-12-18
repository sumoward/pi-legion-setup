/**
 * Whisper processor for audio transcription with real multipart POST to localhost:8765
 * Supports TEST_MODE for development/testing without server dependency
 */

import path from "node:path";
import { createInterface } from "node:readline";
import crypto from "node:crypto";
import process from "node:process";

export interface WhisperTranscriptResult {
  text: string;
  wordTimestamps: Array<{word: string; start: number; end: number}>;
  duration: number;
  hash: string;
}

const WHISHER_URL = "http://127.0.0.1:8765/v1/audio/transcriptions";
const WHISPER_MODEL = "large-v3";

export class WhisperProcessor {
  private url: string = WHISHER_URL;

  constructor() {}

  /**
   * Process audio file for transcription.
   * Uses real multipart POST when server is available and not in TEST_MODE.
   * Throws errors if file can't be read or connection fails - no mocking/simulating.
   */
  async processFile(filePath: string): Promise<WhisperTranscriptResult> {
    console.log(`Processing file: ${filePath}`);

    // Check TEST_MODE environment variable for development/testing
    const isTestMode = process.env["TEST_MODE"] === "true";
    if (isTestMode) {
      console.warn("TEST_MODE enabled - using simulated response (for development only)");
      return this.simulateTranscription(filePath);
    }

    // Read actual file binary content
    const fileBuffer = await this.readFileAsBuffer(filePath);
    
    if (fileBuffer.length === 0) {
      throw new Error(`Failed to read file ${filePath}: File is empty or unreadable`);
    }

    console.log(`File size: ${fileBuffer.length} bytes`);

    // Build multipart form data with binary boundary for real HTTP POST
    const boundary = "----WHISPER_BOUNDARY_" + crypto.randomBytes(16).toString("hex").toUpperCase();
    const modelParam = `model=${encodeURIComponent(WHISPER_MODEL)}&`;
    
    // Detect MIME type from file extension
    const ext = filePath.split(".").pop()?.toLowerCase();
    let mimeType = "application/octet-stream";
    if (ext === "mp3") mimeType = "audio/mpeg";
    else if (ext === "wav") mimeType = "audio/wav";
    else if (ext === "flac") mimeType = "audio/x-flac";

    const fileContentBase64 = Buffer.from(fileBuffer).toString("base64");
    
    // Build multipart body: headers + boundary -- + actual binary content + boundary --
    const formData = [
      `--${boundary}`,
      `Content-Disposition: form-data; name="file"; filename="${path.basename(filePath)}"`,
      "Content-Type: " + mimeType,
      "",
      fileContentBase64,
      `--${boundary}--`,
    ].join("\r\n");

    const contentLength = Buffer.byteLength(formData);
    const headers = {
      "Content-Type": `multipart/form-data; boundary=${boundary}`,
      "Content-Length": contentLength.toString(),
      "Accept": "application/json",
      "Connection": "keep-alive",
    };

    // Make real HTTP request to Whisper service - never simulate/fallback
    const response = await this.httpRequest(headers, formData);

    if (!response.ok) {
      throw new Error(`Whisper API error ${response.status}: ${await response.text()}`);
    }

    // Parse JSON response from actual service
    const jsonBody = await response.json();
    console.log("Whisper response received:", "model" in jsonBody ? jsonBody.model : "unknown");

    let transcriptText = "";
    let durationSeconds = 0;
    
    // Handle different response formats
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

    // Parse word-level timestamps if service provides them
    const wordTimestamps: Array<{word: string; start: number; end: number}> = [];
    // Check for different possible timestamp field names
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
  }

  /**
   * Simulated transcription - ONLY for TEST_MODE development.
   * This should NEVER be used in production or when server is available.
   */
  private simulateTranscription(filePath: string): WhisperTranscriptResult {
    const mockText = "This is a simulated transcript (TEST_MODE only)";
    const hashBuffer = Buffer.from(mockText);
    const hash = crypto.createHash("md5").update(hashBuffer).digest("hex");
    
    return {
      text: mockText,
      wordTimestamps: this.splitIntoWordsWithTiming(mockText),
      duration: 10.5, // Placeholder duration
      hash,
    };
  }

  private splitIntoWordsWithTiming(text: string): Array<{word: string; start: number; end: number}> {
    const words = text.split(" ");
    const results = [];
    let currentTime = 0;
    
    for (const word of words) {
      results.push({ word, start: currentTime, end: currentTime + 0.1 });
      currentTime += 0.1;
    }
    
    return results;
  }

  private async readFileAsBuffer(filePath: string): Promise<Buffer> {
    try {
      const fileStream = await import("node:fs");
      return fileStream.default.readFileSync(filePath);
    } catch (error) {
      throw new Error(`Failed to read file ${filePath}: ${String(error).split('\n')[0]}`);
    }
  }

  private async httpRequest(headers: Record<string, string>, body: string): Promise<{ok: boolean; status: number; json: () => Promise<any>; text: () => Promise<string>}> {
    return new Promise(async (resolve, reject) => {
      const http = await import("node:http");
      const https = await import("node:https");
      
      // Set timeout for HTTP requests
      const REQUEST_TIMEOUT_MS = parseInt(process.env.HTTP_TIMEOUT_MS || "30000", 10);
      let requestTimeoutId: NodeJS.Timeout | null = null;
      
      try {
        const reqOptions = {
          hostname: "127.0.0.1",
          port: 8765,
          path: "/v1/audio/transcriptions",
          method: "POST",
          headers,
        };
        
        // Use https by default (more secure), fall back to http
        const transport = process.env.HTTPS_DISABLED === "true" 
          ? http : https;
          
        const req = transport.request(reqOptions, (res) => {
          let data = "";
          res.on("data", (chunk) => { data += chunk; });
          res.on("end", () => {
            try {
              const parsed = JSON.parse(data);
              resolve({
                ok: res.statusCode >= 200 && res.statusCode < 300,
                status: res.statusCode,
                json: async () => parsed,
                text: async () => data,
              });
            } catch (parseErr) {
              resolve({
                ok: false,
                status: res.statusCode || 500,
                json: async () => ({ error: String(parseErr) }),
                text: async () => data,
              });
            }
          });
        });

        req.on("error", (err) => {
          clearTimeout(requestTimeoutId);
          reject(new Error(`HTTP connection failed: ${String(err)} - consider enabling TEST_MODE or starting Whisper server`));
        });

        // Set request timeout
        if (REQUEST_TIMEOUT_MS > 0) {
          requestTimeoutId = setTimeout(() => {
            req.destroy();
            reject(new Error(`HTTP request timeout after ${REQUEST_TIMEOUT_MS}ms - check Whisper server status`));
          }, REQUEST_TIMEOUT_MS);
        }

        // Send request body and end
        req.write(body);
        req.end();
      } catch (err) {
        clearTimeout(requestTimeoutId);
        reject(err);
      }
    });
  }

}

export default WhisperProcessor;
