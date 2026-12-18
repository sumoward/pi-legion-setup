import { describe, it, expect } from "vitest";
import { ActionItemExtractor, type ExtractionResult, getConfig } from "../src/action-item-extractor.js";
import WhisperProcessor from "../src/whisper-processor.js";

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
  });

  it.skip("should return transcript for sample file path", async () => {
    // Requires actual audio file and Whisper server running at localhost:8765
    const result = await whisper.processFile("../tests/test-audio.wav");
    
    expect(result).toHaveProperty("text", "string");
    expect(result.duration).toBeNumber();
    expect(result.hash).toMatch(/^[a-f0-9]{32}$/);
  });

  it.skip("should handle word timestamps array when provided by service", async () => {
    // Skipped - requires actual Whisper server response with timestamp field
    const result = await whisper.processFile("../tests/test-audio.wav");
    
    expect(result.wordTimestamps).toBeDefined();
    expect(Array.isArray(result.wordTimestamps)).toBe(true);
  });

  it("should handle missing audio file gracefully", async () => {
    const fn = async () => await whisper.processFile("nonexistent.mp3");
    // The error thrown includes "unreadable" or "ENOENT" in its message
    expect(fn).rejects.toThrow(/unreadable|enoent/);
  });

});
