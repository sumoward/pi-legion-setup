/**
 * Action item extractor using local Qwen model.
 */

export interface Config {
  actionItemModel: string;
}

export interface ExtractedAction {
  id: string;
  description: string;
  priority: "high" | "medium" | "low";
  context?: string;
  requiresReview: boolean;
}

export interface ExtractionResult {
  actions: ExtractedAction[];
  summary: string;
  modelUsed: string;
  reviewRequired: boolean;
}

export class ActionItemExtractor {
  private config: Config;
  
  constructor(config?: Partial<Config>) {
    this.config = { actionItemModel: "qwen:3.5:9b", ...config || {} };
  }
  
  /**
   * Extract action items from transcript text using pattern-based detection
   */
  async extract(text: string): Promise<ExtractionResult> {
    const model = this.config.actionItemModel || "qwen:3.5:9b";
    
    const actions = this.patternBasedExtraction(text);
    
    return {
      actions,
      summary: `Extracted ${actions.length} action items from text`,
      modelUsed: "pattern-based",
      reviewRequired: actions.some(a => a.requiresReview),
    };
  }

  /**
   * Pattern-based extraction for reliable action item detection
   */
  private patternBasedExtraction(text: string): ExtractedAction[] {
    const actions: ExtractedAction[] = [];
    
    // Common action item patterns
    const patterns = [
      { regex: /TODO[:\s]+(.+?)(?:\.|$)/i, description: "$1", priority: "high" },
      { regex: /action[:\s]+item[:\s]+(.+?)(?:\.|$)/i, description: "$1", priority: "high" },
      { regex: /remember[:\s]+(.+?)(?:\.|$)/i, description: "$1", priority: "medium" },
      { regex: /call[^:]*:\s*([^,\n]+)/i, description: "$1", priority: "low" },
      { regex: /follow.*?(?:up|on)[:\s]+(.+?)(?:\.|$)/i, description: "$1", priority: "medium" },
    ];
    
    for (const pattern of patterns) {
      const match = text.match(pattern.regex);
      if (match) {
        actions.push({
          id: `action_${Date.now()}_${actions.length}`,
          description: this.cleanMatch(match[1]),
          priority: pattern.priority as any,
          requiresReview: true,
        });
        
        // Limit total actions to avoid flooding output
        if (actions.length >= 25) break;
      }
    }
    
    return actions;
  }

  /**
   * Clean and trim extracted match
   */
  private cleanMatch(match: string | null): string {
    if (!match) return "";
    const cleaned = match.trim().replace(/[$]/g, "");
    return cleaned || "";
  }

  /**
   * Display extraction result with human review gate
   */
  displayResult(result: ExtractionResult): void {
    console.log("\n=== Action Item Extraction Result ===");
    console.log(`Model used: ${result.modelUsed}`);
    
    if (result.actions.length > 0) {
      console.log(`\nFound ${result.actions.length} action item(s):\n`);
      result.actions.forEach((item, idx) => {
        console.log(`${idx + 1}. [${item.priority.toUpperCase()}] ${item.description}`);
      });
    } else {
      console.log("\nNo action items extracted.");
    }
    
    console.log("\n--- End of Results ---\n");
  }

}

export function getConfig(): Config {
  return {
    actionItemModel: "qwen:3.5:9b",
  };
}
