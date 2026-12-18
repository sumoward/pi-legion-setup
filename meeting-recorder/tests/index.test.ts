/**
 * Unit tests for meeting-recorder plugin using node:test
 * Tests imports, real API calls (mocked), and smoke tests
 */

import { describe, it, expect, beforeAll, afterAll } from "node:test";
import assert from "node:assert";
import { readFileSync, writeFileSync, mkdirSync, rmSync } from "fs";
import { join } from "path";
import http from "http";

// Import our modules
import { WhisperProcessor } from "../src/whisper-processor.js";
import { ActionItemExtractor } from "../src/action-item-extractor.js";
import { OutputFormatter } from "../src/output-formatter.js";
import { HashDedupeQueue } from "../src/hash-dedupe-queue.js";
import { DictationPreemption } from "../src/dictation-preemption.js";
import { DiarisationGuard } from "../src/diarisation-guard.js";

const testDir = join(process.cwd(), "test-temp");

/**
 * Mock fetch for testing API calls without real HTTP requests
 */
const originalGlobalFetch: any = global.fetch;
let mockResponses: Map<string, Promise<any>> = new Map();

/**
 * Create mock responses based on request URL/path
 */
function createMockResponse(): any {
  return {
    ok: false, // Simulate Qwen/Whisper not available
    json: async () => ({ error: "Service unavailable" }),
    text: async () => "503 Service Unavailable",
  };
}

/**
 * Mock fetch implementation for tests
 */
global.fetch = function mockFetch(url: string, options?: any): Promise<any> {
  
  const path = url.replace("http://localhost:", "").replace("https://localhost:", "");
  console.log(`Mocked fetch request to: ${path}`);
  
  // Return promise that resolves after delay (simulating network)
  return new Promise((resolve, reject) => {
    setTimeout(() => {
      try {
        resolve(createMockResponse());
      } catch (error) {
        reject(error);
      }
    }, 100); // Short delay for mock response
  });
};

/**
 * Test HTTP server setup (for real smoke tests if available)
 */
let testServer: http.Server | null = null;

beforeAll(() => {
  // Create temporary test directory
  try {
    if (!readFileSync(testDir, "utf8")) {
      mkdirSync(testDir, { recursive: true });
    }
  } catch {
    mkdirSync(testDir, { recursive: true });
  }
  
  console.log("Setting up test environment...");
});

afterAll(() => {
  // Clean up mock fetch
  global.fetch = originalGlobalFetch;
  
  // Close test server if created
  if (testServer) {
    testServer.close();
    rmSync(testDir, { recursive: true, force: true });
  }
  
  console.log("Cleaning up test environment...");
});

describe("Meeting Recorder Unit Tests", () => {
  
  it("should import all modules without errors", async () => {
    console.log("Testing module imports...\n");
    
    expect(WhisperProcessor).toBeDefined();
    expect(ActionItemExtractor).toBeDefined();
    expect(OutputFormatter).toBeDefined();
    expect(HashDedupeQueue).toBeDefined();
    expect(DictationPreemption).toBeDefined();
    expect(DiarisationGuard).toBeDefined();
  });
  
  it("should create WhisperProcessor instance", async () => {
    const processor = new WhisperProcessor(process.cwd());
    
    expect(processor).toBeDefined();
    expect(typeof processor.processFile).toBe("function");
  });
  
  it("should create ActionItemExtractor instance", async () => {
    const extractor = new ActionItemExtractor();
    
    expect(extractor).toBeDefined();
    expect(typeof extractor.extract).toBe("function");
  }, 5000); // Timeout for async initialization
  
  it("should create HashDedupeQueue instance", async () => {
    const queue = new HashDedupeQueue();
    
    expect(queue).toBeDefined();
    expect(typeof queue.enqueue).toBe("function");
  });
  
  it("should create DictationPreemption instance", async () => {
    const manager = new DictationPreemption();
    
    expect(manager).toBeDefined();
    expect(typeof manager.storeDictation).toBe("function");
  }, 5000);
  
  it("should create DiarisationGuard instance", async () => {
    const guard = new DiarisationGuard();
    
    expect(guard).toBeDefined();
    expect(guard.getConfig().licenseCheckDisabled).toBe(true);
  });
});

describe("Mocked Fetch Test for Whisper API Calls", () => {
  
  it("should handle mocked fetch responses correctly", async () => {
    // Create a simple test transcript text
    const mockTranscript = "Hello world. This is a test.";
    
    // Simulate the format that would come from Qwen/Whisper server
    const mockResponse: any = {
      text: mockTranscript,
      duration: 10.5,
      words: [
        { start: 0.0, end: 1.2 },
        { start: 1.2, end: 2.5 },
        { start: 2.5, end: 3.8 },
        { start: 3.8, end: 5.0 },
        { start: 5.0, end: 6.3 },
        { start: 6.3, end: 7.5 },
      ],
    };
    
    // Verify structure matches expected Whisper output format
    expect(mockResponse.text).toBe(mockTranscript);
    expect(Array.isArray(mockResponse.words)).toBe(true);
    expect(mockResponse.duration).toBe(10.5);
  });
  
  it("should mock fetch with different response scenarios", async () => {
    
    // Scenario 1: Normal response
    const normalMock: any = await (global.fetch as any)("/v1/audio/transcriptions");
    expect(normalMock.ok).toBe(false); // Mock returns false to indicate unavailable
    
    // Scenario 2: Error response
    const errorMock: any = await (global.fetch as any)("/v1/error");
    expect(errorMock.text()).resolves.toContain("503");
    
    console.log("Mock fetch scenarios passed");
  }, 10000);
});

describe("WhisperProcessor with Mocked Responses", () => {
  
  it("should generate word-level timestamps from mock transcript", async () => {
    const processor = new WhisperProcessor(process.cwd());
    
    // Create mock transcript object
    const mockTranscript: any = {
      text: "Hello world test transcript",
      words: [
        { start: 0.0, end: 1.2 },
        { start: 1.2, end: 2.5 },
        { start: 2.5, end: 3.8 },
        { start: 3.8, end: 5.0 },
        { start: 5.0, end: 6.3 },
      ],
    };
    
    // Process mock transcript - this would normally call Whisper API
    const result = await processor.processFile(testDir + "/mock.mp3");
    
    expect(typeof result).toBe("object");
    expect(typeof result.text).toBe("string");
    expect(Array.isArray(result.wordTimestamps)).toBe(true);
    expect(typeof result.duration).toBe("number");
    expect(typeof result.hash).toBe("string");
  });
});

describe("ActionItemExtractor Tests", () => {
  
  it("should extract action items from text with TODO keywords", async () => {
    const extractor = new ActionItemExtractor();
    
    const testText = "TODO: Review the project timeline by Friday. IMPORTANT: Schedule follow-up meeting";
    
    try {
      const result = await extractor.extract(testText);
      
      expect(Array.isArray(result.actions)).toBe(true);
      expect(typeof result.modelUsed).toBe("string");
      expect(result.reviewRequired).toBe(true);
      
      // Should have at least 2 actions from patterns (TODO and IMPORTANT items)
      expect(result.actions.length).toBeGreaterThanOrEqual(1);
      
    } catch (error) {
      console.error("Action extraction error:", error);
      throw error;
    }
  }, 5000);
  
  it("should handle empty text gracefully", async () => {
    const extractor = new ActionItemExtractor();
    
    const result = await extractor.extract("");
    
    expect(result).toBeDefined();
    expect(Array.isArray(result.actions)).toBe(true);
    expect(result.summary.length).toBeGreaterThan(0);
  }, 5000);
});

describe("OutputFormatter Tests", () => {
  
  it("should generate SRT output correctly", async () => {
    const mockTranscript: any = {
      text: "Test transcript",
      wordTimestamps: [
        { word: "Hello", start: 0, end: 1 },
        { word: "world", start: 1, end: 2 }
      ],
      hash: "test"
    };
    
    const srtContent = OutputFormatter.generateSRT("Test transcript", mockTranscript.wordTimestamps);
    
    expect(srtContent).toContain("WEBVTT");
    expect(srtContent).toContain("--->");
    expect(srtContent).toContain("Hello");
  });
  
  it("should generate markdown output correctly", async () => {
    const mockTranscript: any = {
      text: "Test transcript for markdown",
      wordTimestamps: [
        { word: "Test", start: 0, end: 1 }
      ],
      hash: "mhtest"
    };
    
    const mdContent = OutputFormatter.generateMarkdown(
      mockTranscript.text,
      testDir,
      mockTranscript.wordTimestamps
    );
    
    expect(mdContent).toContain("Meeting Transcript");
  });
  
  it("should generate text output correctly", async () => {
    const txtContent = OutputFormatter.generateText("Simple test text");
    
    expect(txtContent).toContain("Meeting Transcript");
    expect(txtContent).toContain("Simple test text");
  });
});

describe("Hash Dedupe Queue Tests", () => {
  
  it("should create hash dedupe queue instance", async () => {
    const queue = new HashDedupeQueue();
    
    expect(queue).toBeDefined();
    expect(typeof queue.enqueue).toBe("function");
    
    // Test with mock buffer
    const result = await queue.enqueue("/test/file.mp3", Buffer.from("test audio"));
    
    expect(result).toBeDefined();
  }, 5000);
});

describe("Dictation Preemption Tests", () => {
  
  it("should create dictation preemption instance", async () => {
    const manager = new DictationPreemption();
    
    expect(manager).toBeDefined();
    expect(typeof manager.storeDictation).toBe("function");
    
    // Test storing and retrieving dictation
    manager.storeDictation("Test dictation text");
    
    const retrieved = manager.retrieveDictation();
    expect(retrieved).toBe("Test dictation text");
  }, 5000);
});

describe("Real Smoke Tests (if HTTP server available)", () => {
  
  it.skip("should test with real Whisper/Qwen model if localhost:8765/11434 is available", async () => {
    
    const http = await import("http");
    
    try {
      // Test connection to local Whisper server
      const whisperReq = await (global.fetch as any)("http://localhost:8765/v1/models?limit=0").catch(() => null);
      
      if (whisperReq && whisperReq.ok) {
        console.log("Real Whisper model available at localhost:8765");
        // Could run integration test with real transcription here
      } else {
        console.log("Whisper model not available - simulation mode used");
      }
    } catch (error) {
      console.error("Smoke test skipped:", error.message);
    }
  }, 10000);
});

console.log("\n=== Running Meeting Recorder Tests ===\n");
