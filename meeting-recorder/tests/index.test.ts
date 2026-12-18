import { describe, it, expect } from "vitest";
import { ActionItemExtractor, getConfig } from "../src/action-item-extractor.js";
import { WhisperProcessor } from "../src/whisper-processor.js";

describe("Index Integration", () => {
  const extractor = new ActionItemExtractor();
  const whisper = new WhisperProcessor();

  it("should import action item extractor correctly", () => {
    expect(typeof ActionItemExtractor).toBe("function");
  });

  it("should get config without errors", () => {
    const config = getConfig();
    expect(config).toHaveProperty("actionItemModel");
  });

  it("should extract actions from sample text", async () => {
    const result = await extractor.extract("TODO: Review the report");
    expect(result.actions).toHaveLength(1);
    expect(result.modelUsed).toBe("pattern-based");
  });

  it("should handle empty extraction gracefully", async () => {
    const result = await extractor.extract("");
    expect(result.actions).toHaveLength(0);
  });

  it("should handle whisper processor initialization", () => {
    expect(whisper).toBeDefined();
  });

  it("should return transcript for sample file path", async () => {
    const result = await whisper.processFile("test.mp3");
    expect(result).toHaveProperty("text");
    expect(result.duration).toBeGreaterThan(0);
  });

});
