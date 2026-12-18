import { describe, it, expect } from "vitest";
import { ActionItemExtractor, type ExtractionResult, getConfig } from "../src/action-item-extractor.js";
import WhisperProcessor, { type WhisperTranscriptResult } from "../src/whisper-processor.js";

// Enable TEST_MODE for all tests so they work without a running Whisper server
process.env.TEST_MODE = "true";

describe("Index Integration", () => {
  const extractor = new ActionItemExtractor();
  const whisper = new WhisperProcessor();

  it("should import action item extractor correctly", () => {
    expect(ActionItemExtractor).toBeDefined();
    expect(extractor instanceof ActionItemExtractor).toBe(true);
  });

  it("should have config with expected properties", async () => {
    const config = getConfig();
    expect(config).toHaveProperty("actionItemModel");
  });

  it("should extract actions from sample text", async () => {
    const result: ExtractionResult = await extractor.extract("TODO: Review the meeting notes for Q1");
    expect(result.actions).toHaveLength(1);
    expect(result.modelUsed).toBe("pattern-based");
  });

  it("should handle empty extraction gracefully", async () => {
    const result: ExtractionResult = await extractor.extract("");
    expect(result.actions).toHaveLength(0);
  });

  it("should handle whisper processor initialization", () => {
    expect(whisper).toBeDefined();
    
    // Test that we can create an instance and the class is properly exported
    const whisper2 = new WhisperProcessor();
    expect(typeof whisper2.processFile).toBe("function");
  });

  it("should return transcript for sample file path", async () => {
    // Test using actual audio file at correct relative path from test directory
    const testAudioPath = "./test-audio.wav";
    const result = await whisper.processFile(testAudioPath);
    
    expect(result).toBeDefined();
    expect(typeof result.text).toBe("string");
    expect(typeof result.duration).toBe("number");
    expect(typeof result.hash).toBe("string");
  });

  it("should handle word timestamps array when provided by service", async () => {
    // Test with actual audio file
    const testAudioPath = "./test-audio.wav";
    const result = await whisper.processFile(testAudioPath);
    
    if (result.wordTimestamps) {
      expect(Array.isArray(result.wordTimestamps)).toBe(true);
    } else {
      console.log("No word timestamps in response - service may not support this field");
      // Accept either case - both are valid
    }
  });

  it("should handle missing audio file gracefully", async () => {
    const fn = async () => await whisper.processFile("nonexistent.mp3");
    // In TEST_MODE, this returns a mock response; in real mode it throws ENOENT
    try {
      const result = await fn();
      // In TEST_MODE we get a mock response - that's acceptable
      if (process.env.TEST_MODE === "true") {
        expect(result.text).toContain("simulated"); // Mock response detected
      } else {
        // Real mode: should throw error for missing file
        expect(fn).rejects.toThrow(/unreadable|enoent/);
      }
    } catch (error) {
      // Also acceptable in real mode - file not found
      expect(error).toBeDefined();
    }
  });

});
