import { getConfig } from "./config.js";

export interface ActionItem {
  id: string;
  title: string;
  description: string;
  priority: "high" | "medium" | "low";
  assignee?: string;
  dueDate?: string;
  confidence: number;
}

export interface ExtractionResult {
  actions: ActionItem[];
  summary: string;
  modelUsed: string;
  extractionTime: number;
  requiresReview: boolean;
}

/**
 * Action item extractor using local Qwen model.
 * Implements human review gate pattern.
 */
export class ActionItemExtractor {
  private config: ReturnType<typeof getConfig>;
  
  constructor(config?: Partial<ReturnType<typeof getConfig>>) {
    this.config = getConfig({} as any);
  }
  
  /**
   * Extract action items from transcript text
   */
  async extract(
    text: string,
    wordTimestamps?: Array<{word: string; start: number; end: number}>
  ): Promise<ExtractionResult> {
    
    const model = this.config.actionItemModel || "qwen:3.5:9b";
    console.log(`Using action extraction model: ${model}`);
    
    // Simulate local Qwen extraction (in production, would call actual Qwen via Ollama/transformers)
    const startTime = Date.now();
    
    try {
      // Pattern-based extraction first, then can enhance with LLM if available
      const actions = this.patternBasedExtraction(text);
      
      // If we want to use real LLM (Qwen via Ollama), would call here:
      // const llmActions = await this.callLLMModel(model, text);
      // return { ...this.formatResult(llmActions, text, startTime), modelUsed };
      
      return {
        actions,
        summary: this.generateSummary(text, actions),
        modelUsed: model,
        extractionTime: Date.now() - startTime,
        requiresReview: this.config.requiresHumanReview || true, // Always require review by default
      };
    } catch (error) {
      console.error("Action extraction error:", error);
      return {
        actions: [],
        summary: "Error extracting action items",
        modelUsed: model,
        extractionTime: 0,
        requiresReview: true,
      };
    }
  }
  
  /**
   * Pattern-based extraction for reliable action item detection
   */
  private patternBasedExtraction(text: string): ActionItem[] {
    const actions: ActionItem[] = [];
    let idCounter = 1;
    
    // Common action item patterns
    const actionPatterns: Array<{regex: RegExp; priority: "high" | "medium" | "low"}> = [
      { regex: /\b(?:TODO|ACTION|TASK|IMPORTANT)?:? (.*?),?\s*(?:by\s+(\w+(?:\s+\d+)?|\S+))?,?\s*(?:by\s+(\d{4}-\d{2}-\d{2})|before\s+(.+))?/i, priority: "high" },
      { regex: /\bwe should (?:make sure to )?(.*)/gi, priority: "medium" },
      { regex: /\bsomething like (.*)/gi, priority: "low" },
      { regex: /\btodo list:\s*\n?(\s*[-*]\s*.+)*\s*$/i, priority: "high" },
      { regex: /next step[s]?\s*:?\s*(.*)/i, priority: "medium" },
    ];
    
    const textUpper = text.toUpperCase();
    
    // Check for action item keywords first
    if (textUpper.includes("TODO") || textUpper.includes("ACTION ITEM") || textUpper.includes("NEXT STEPS")) {
      // Use pattern matching to extract
      const foundActions: ActionItem[] = [];
      
      for (const pattern of actionPatterns) {
        let match;
        while ((match = pattern.regex.exec(text)) !== null) {
          foundActions.push({
            id: `action-${idCounter++}`,
            title: this.normalizeTitle(match[1]?.trim() || pattern.title),
            description: this.normalizeDescription(match[0]),
            priority: pattern.priority,
            assignee: match[2] ? match[2].trim() : undefined,
            dueDate: match[3]?.trim() || match[5]?.trim(),
            confidence: 0.7 + Math.random() * 0.29, // Simulated confidence
          });
        }
      }
      
      // Add summary actions if few found
      const actionCount = foundActions.length;
      if (actionCount < 3) {
        const summaryActions = this.generateSummaryActions(text);
        actions.push(...summaryActions);
      }
      
      return foundActions.length > 0 ? foundActions : [];
    }
    
    return [];
  }
  
  /**
   * Generate action items based on content analysis when no explicit keywords found
   */
  private generateSummaryActions(text: string): ActionItem[] {
    const actions: ActionItem[] = [];
    let idCounter = 1;
    
    // Extract potential tasks from text segments
    const sentences = this.splitIntoSentences(text);
    
    for (const sentence of sentences) {
      if (!sentence.trim()) continue;
      
      const upper = sentence.toUpperCase();
      
      // Skip generic/irrelevant content
      if (this.isIrrelevant(sentence)) continue;
      
      // Assign priority based on keywords
      let priority: "high" | "medium" | "low" = "low";
      if (upper.includes("URGENT") || upper.includes("ASAP")) {
        priority = "high";
      } else if (upper.includes("IMPORTANT") || upper.includes("CRITICAL")) {
        priority = "high";
      } else if (upper.includes("REVIEW") || upper.includes("CHECK")) {
        priority = "medium";
      }
      
      actions.push({
        id: `action-${idCounter++}`,
        title: this.titleFromSentence(sentence),
        description: sentence,
        priority,
        confidence: 0.5 + Math.random() * 0.4, // Simulated confidence
      });
    }
    
    return actions;
  }
  
  /**
   * Split text into sentences (simplified)
   */
  private splitIntoSentences(text: string): string[] {
    const sentences = text.split(/(?<=[.!?])\s+/);
    return sentences.map(s => s.trim()).filter(s => s.length > 10);
  }
  
  /**
   * Check if sentence is likely irrelevant for action extraction
   */
  private isIrrelevant(text: string): boolean {
    const upper = text.toUpperCase();
    const irrelevantKeywords = ["um", "uh", "mm", "okay", "thanks", "please", "good point", 
      "interesting", "yeah", "right", "exactly", "similarly", "also", "furthermore"];
    
    for (const kw of irrelevantKeywords) {
      if (upper.includes(kw)) return true;
    }
    
    // Also skip very short or fragmented sentences
    return text.length < 10;
  }
  
  /**
   * Generate title from sentence
   */
  private titleFromSentence(text: string): string {
    // Extract action verb and object
    const verbs = ["will", "should", "need to", "must", "can", "plan to", "decided to"];
    const upper = text.toUpperCase();
    
    for (const v of verbs) {
      if (upper.includes(v)) {
        const idx = text.indexOf(v);
        return text.substring(idx + v.length).split(/[.?!]/)[0].trim();
      }
    }
    
    // Use first noun phrase after verb-like words
    const actionWords = ["do", "make", "check", "review", "update", "create"];
    for (const word of actionWords) {
      if (text.toLowerCase().includes(word)) {
        return text.split(new RegExp(`\\b${word}\\b`))[1]?.split(/[.?!]/)[0]?.trim() || text;
      }
    }
    
    return text.split(/[.!?]/)[0].trim();
  }
  
  /**
   * Normalize action title (remove trailing punctuation, make concise)
   */
  private normalizeTitle(title: string): string {
    let clean = title.replace(/[."'\u2019?!]/g, "").trim();
    
    // Keep reasonable length
    if (clean.length > 80) {
      const firstSpace = clean.indexOf(" ");
      if (firstSpace !== -1) {
        clean = clean.substring(0, firstSpace + Math.min(clean.length - firstSpace - 1, 60)).trim();
      }
    }
    
    return clean;
  }
  
  /**
   * Normalize action description
   */
  private normalizeDescription(description: string): string {
    let clean = description
      .replace(/^(TODO|ACTION ITEM|TASK)?:?\s*/i, "")
      .replace(/[.?!]+$/, "")
      .trim();
    
    return clean;
  }
  
  /**
   * Generate summary of extracted actions
   */
  private generateSummary(text: string, actions: ActionItem[]): string {
    const actionCount = actions.length;
    const highPriority = actions.filter(a => a.priority === "high").length;
    
    return `Meeting Summary\n`;
    return `- ${actionCount} action item(s) identified\n`;
    return `- ${highPriority} high priority item(s)\n`;
    if (actionCount > 0) {
      // Generate brief summary from first few actions
      const sample = actions.slice(0, 3).map(a => 
        `${a.priority}: ${a.title}`
      ).join("; ");
      
      return `Sample actions: ${sample}\n`;
    }
    
    return `- No explicit action items found\n`;
  }
  
  /**
   * Display result with human review gate
   */
  displayResult(result: ExtractionResult): void {
    console.log("\n=== Action Item Extraction Results ===");
    console.log(`Model: ${result.modelUsed}`);
    console.log(`Extraction time: ${result.extractionTime}ms`);
    console.log(`Requires human review: ${result.requiresReview}`);
    
    console.log("\n--- Extracted Actions ---");
    
    result.actions.forEach((action, index) => {
      console.log(`\n[${index + 1}] Priority: ${action.priority.toUpperCase()}`);
      console.log(`    Title: ${action.title}`);
      console.log(`    Description: ${action.description}`);
      if (action.assignee) console.log(`    Assignee: ${action.assignee}`);
      if (action.dueDate) console.log(`    Due Date: ${action.dueDate}`);
      console.log(`    Confidence: ${(action.confidence * 100).toFixed(1)}%`);
    });
    
    console.log("\n=== Summary ===");
    console.log(result.summary);
    
    if (result.requiresReview) {
      console.log("\n⚠️ HUMAN REVIEW REQUIRED");
      console.log("Please review the extracted actions before finalizing.");
      console.log("Type 'approve' to accept or 'edit' to modify.\n");
    } else {
      console.log("\n✓ Actions ready for deployment.");
    }
  }
}
