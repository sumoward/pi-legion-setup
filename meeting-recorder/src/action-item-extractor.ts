/**
 * Action item extractor using pattern-based detection with optional LLM enhancement.
 */

const QWEN_SERVER_URL = "http://127.0.0.1:11434/v1/chat/completions";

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
    this.config = { actionItemModel: "qwen3.5:9b", ...config || {} };
  }
  
  /**
   * Extract action items from transcript text using pattern-based detection
   */
  async extract(text: string): Promise<ExtractionResult> {
    const model = this.config.actionItemModel || "qwen3.5:9b";
    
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
    
    // TODO is highest priority, extracted first
    const todoMatch = text.match(/TODO[:\s]+(.+?)(?:\.|$)/i);
    if (todoMatch) {
      actions.push({
        id: `action_${Date.now()}_${actions.length}`,
        description: this.cleanMatch(todoMatch[1]),
        priority: "high",
        requiresReview: true,
      });
    }
    
    // Action item keyword pattern
    const actionItemMatch = text.match(/action[:\s]+item[:\s]+(.+?)(?:\.|$)/i);
    if (actionItemMatch) {
      actions.push({
        id: `action_${Date.now()}_${actions.length}`,
        description: this.cleanMatch(actionItemMatch[1]),
        priority: "high",
        requiresReview: true,
      });
    }
    
    // Remember statements - handle both simple and complex forms
    const rememberMatch = text.match(/remember[:\s]+(.+?)(?:\.|$)/i);
    if (rememberMatch) {
      actions.push({
        id: `action_${Date.now()}_${actions.length}`,
        description: this.cleanMatch(rememberMatch[1]),
        priority: "medium",
        requiresReview: true,
      });
    }
    
    // Call patterns (lower priority to avoid matching TODO calls)
    const callMatch = text.match(/call[^T][^o][^D][^U]:(?:[^a-zA-Z]|$)\s*([^,\n]+)/i);
    if (callMatch) {
      actions.push({
        id: `action_${Date.now()}_${actions.length}`,
        description: this.cleanMatch(callMatch[1]),
        priority: "low",
        requiresReview: true,
      });
    }
    
    // Limit total actions to avoid flooding output
    return actions.slice(0, 5);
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
    actionItemModel: "qwen3.5:9b",
  };
}
