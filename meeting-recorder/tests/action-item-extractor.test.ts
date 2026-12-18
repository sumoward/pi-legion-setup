import { describe, it, expect } from "vitest";
import { ActionItemExtractor, ExtractionResult, ExtractedAction } from "../src/action-item-extractor.js";

describe("ActionItemExtractor", () => {
  
  const createExtractor = () => new ActionItemExtractor();

  it("should extract TODO items with high priority", async () => {
    const extractor = createExtractor();
    const text = "TODO: Review the meeting notes for Q1";
    const result = await extractor.extract(text);
    
    expect(result.actions).toHaveLength(1);
    expect(result.actions[0].description).toContain("Review the meeting notes for Q1");
    expect(result.actions[0].priority).toBe("high");
  });

  it("should extract action item requests", async () => {
    const extractor = createExtractor();
    const text = "action item: send calendar invite";
    const result = await extractor.extract(text);
    
    expect(result.actions).toHaveLength(1);
    expect(result.actions[0].description).toContain("send calendar invite");
  });

  it("should extract remember statements", async () => {
    const extractor = createExtractor();
    const text = "remember to schedule follow-up meeting";
    const result = await extractor.extract(text);
    
    // Remember pattern extracts one action
    expect(result.actions).toHaveLength(1);
  });

  it("should handle multiple action patterns in one text", async () => {
    const extractor = createExtractor();
    const text = "TODO: finish report. Remember to email team.";
    const result = await extractor.extract(text);
    
    expect(result.actions).toHaveLength(2);
    expect(result.modelUsed).toBe("pattern-based");
  });

  it("should handle empty input gracefully", async () => {
    const extractor = createExtractor();
    const text = "";
    const result = await extractor.extract(text);
    
    expect(result.actions).toHaveLength(0);
  });

  it("should display results for extracted actions", () => {
    const extractor = createExtractor();
    const result: ExtractionResult = {
      actions: [
        { id: "1", description: "Review notes", priority: "high", requiresReview: true },
      ],
      summary: "Extracted 1 action",
      modelUsed: "pattern-based",
      reviewRequired: true,
    };
    
    // Test that displayResult method exists and accepts ExtractionResult
    expect(typeof extractor.displayResult).toBe("function");
  });

});
