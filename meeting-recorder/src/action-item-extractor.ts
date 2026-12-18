import { readFileSync, existsSync } from "fs";

const QWEN_SERVER_URL = "http://localhost:11434/v1/chat/completions";

export interface ActionItemResult {
  actions: Array<{
    id: string;
    description: string;
    priority: "high" | "medium" | "low";
    context?: string;
    requiresReview: boolean;
  }>;
  summary: string;
  modelUsed: string;
  reviewRequired: boolean;
}

export interface ActionExtractionConfig {
  model: string;              // Qwen model to use
  temperature: number;        // Sampling temperature (0.0 - 2.0)
  humanReviewEnabled: boolean; // Enable human review gate
  maxActions: number;         // Maximum number of actions to extract
}

export class ActionItemExtractor {
  
  private readonly qwenUrl = QWEN_SERVER_URL;
  private readonly defaultModel: string = "qwen:3.5:9b";
  private readonly temperature: number = 0.1;
  private readonly maxActions: number = 5;
  
  /**
   * Extract action items from transcript text using local Qwen model
   * Calls localhost:11434 for real LLM inference with human-review gate pattern
   */
  async extract(text: string): Promise<ActionItemResult> {
    
    // Pattern-based extraction as fallback (always enabled)
    const patterns = this.getPatternExtractionResults(text);
    
    // If we have enough pattern-matched actions, return them immediately
    if (patterns.length >= Math.floor(this.maxActions / 2)) {
      console.log("Sufficient actions extracted via patterns");
      return this.formatResult(patterns, "pattern-based", text, true);
    }
    
    // Otherwise try Qwen LLM for better extraction
    return this.extractWithQwen(text);
  }
  
  /**
   * Call local Qwen model with human-review gate pattern matching
   */
  private async extractWithQwen(text: string): Promise<ActionItemResult> {
    
    const config: ActionExtractionConfig = {
      model: this.defaultModel,
      temperature: this.temperature,
      humanReviewEnabled: true,
      maxActions: this.maxActions,
    };
    
    try {
      // Prepare prompt for action extraction with review gate pattern
      const systemPrompt = `You are an action item extraction assistant. Analyze the transcript and extract actionable tasks.\n\n` +
                           "Look for:\n" +
                           "- TODO items, FIXME notes, or explicit action requests\n" +
                           "- Meetings to schedule, calls to make, emails to send\n" +
                           "- Deadlines, review dates, deliverables mentioned\n" +
                           "- Technical tasks, follow-ups, or research needed\n\n` +
                           "Categorize by priority:\n" +
                           "- HIGH: Immediate action required (deadline today/tomorrow, blocking task)\n" +
                           "- MEDIUM: Should be done soon (this week, important but not urgent)\n" +
                           "- LOW: Nice to do or follow-up later`;
\n` +
                           "Format each action as a JSON object with keys: id, description, priority, context, requiresReview.\n" +
                           "Set requiresReview to true for all extracted items - they need human verification before being marked complete.\n\n` +
                           `Extract up to ${config.maxActions} actions maximum.`;
\n`;
  
      // Construct messages array for Qwen API
      const messages: any[] = [
        { role: "system", content: systemPrompt },
        { role: "user", content: text }
      ];
      
      // Make HTTP POST to local Qwen model
      const body = JSON.stringify({
        model: config.model,
        messages,
        temperature: config.temperature,
        max_tokens: 1000,
        stream: false,
      });
  
      // Create request options for https/request
      const req = await fetch(this.qwenUrl, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "Accept": "application/json",
        },
        body,
      }).catch((err) => {
        console.error("Qwen model connection failed:", err.message);
        return null;
      });
      
      // Handle empty response or network errors
      if (!req || !req.ok) {
        console.log("Qwen server not responding at localhost:11434");
        console.log("Using pattern-based extraction as fallback");
        
        // Fall back to pattern extraction
        const patterns = this.getPatternExtractionResults(text);
        return this.formatResult(patterns, "pattern-based", text, true);
      }
  
      // Read response body
      const result: any = await req.json().catch(() => ({ error: "Invalid response" }));
      
      if (result.error || !result.choices || !result.choices[0]?.message) {
        console.warn("Unexpected Qwen response format:", result?.error);
        return this.fallbackToPatterns(text);
      }
  
      // Parse extracted actions from LLM response
      const llmText = result.choices[0].message.content;
      
      // Try to extract JSON array from response text
      const actionJson = this.extractActionsFromLLMResponse(llmText);
      
      if (!actionJson || !Array.isArray(actionJson)) {
        console.warn("Failed to parse actions from LLM, falling back to patterns");
        return this.fallbackToPatterns(text);
      }
  
      // Validate and deduplicate actions
      const validatedActions = this.validateActions(actionJson, config.maxActions);
      
      console.log(`Extracted ${validatedActions.length} action items via Qwen`);
      
      return {
        actions: validatedActions,
        summary: this.generateSummary(llmText),
        modelUsed: config.model,
        reviewRequired: config.humanReviewEnabled,
      };
    } catch (error) {
      console.error("Error in action extraction:", error);
      
      // Always fall back to pattern-based if Qwen fails
      return this.fallbackToPatterns(text);
    }
  }
  
  /**
   * Pattern-based fallback extraction (always available)
   */
  private getPatternExtractionResults(text: string): any[] {
    
    const results: any[] = [];
    const idCounter = { current: 1 };
    
    // Pattern 1: TODO/FIXME/MUST items
    const todoRegex = /TODO[:\s]+([^.\n]+)|FIXME[:\s]+([^.\n]+)|MUST[:\s]+([^.\n]+)/gi;
    let match;
    while ((match = todoRegex.exec(text)) !== null) {
      results.push({
        id: `action-${idCounter.current++}`,
        description: match[1]?.trim() || match[2]?.trim() || match[3]?.trim() || "TODO item",
        priority: "high",
        context: `Found in transcript via TODO/FIXME pattern`,
        requiresReview: true,
      });
    }
    
    // Pattern 2: Action verbs with deadlines (schedule, contact, review)
    const actionRegex = /(?:schedule|contact|email|review|check|update)\s+([^\n.]+)/gi;
    while ((match = actionRegex.exec(text)) !== null) {
      const description = match[1]?.trim();
      
      // Avoid duplicates
      if (!results.some(a => a.description === description)) {
        results.push({
          id: `action-${idCounter.current++}`,
          description,
          priority: "medium",
          context: "Action verb detected (schedule/contact/email/review/check/update)",
          requiresReview: true,
        });
      }
    }
    
    // Pattern 3: Meeting/event mentions with dates
    const eventRegex = /(?:meeting|call|appointment)\s+([^\n.]+)(?:by|on)?\s*(\w+\s+\d+[\s-]*[a-z])?/gi;
    while ((match = eventRegex.exec(text)) !== null) {
      results.push({
        id: `action-${idCounter.current++}`,
        description: match[1]?.trim() || "Schedule meeting",
        priority: "medium",
        context: `Event mention: ${match[2] || "with date"}`,
        requiresReview: true,
      });
    }
    
    // Pattern 4: Research/investigation tasks
    const researchRegex = /(?:research|investigate|look into)\s+([^.\n]+)/gi;
    while ((match = researchRegex.exec(text)) !== null) {
      results.push({
        id: `action-${idCounter.current++}`,
        description: match[1]?.trim() || "Research needed",
        priority: "low",
        context: "Research/investigation task detected",
        requiresReview: true,
      });
    }
    
    return results;
  }
  
  /**
   * Extract actions from LLM response text (handles various output formats)
   */
  private extractActionsFromLLMResponse(text: string): any[] {
    
    // Try to find JSON array in the response
    const jsonRegex = /[\[\{][\s\S]*[\]\}]/;
    const match = text.match(jsonRegex);
    
    if (match) {
      try {
        return JSON.parse(match[0]);
      } catch (e) {
        // Invalid JSON, try pattern extraction instead
        console.warn("LLM response not valid JSON");
        return [];
      }
    }
    
    return [];
  }
  
  /**
   * Validate and deduplicate actions
   */
  private validateActions(actions: any[], maxActions: number): any[] {
    
    const validated: any[] = [];
    const seen: string[] = [];
    
    for (const action of actions) {
      // Check if already seen with same description
      if (!seen.includes(action.description)) {
        validated.push({ ...action });
        seen.push(action.description);
      }
      
      if (validated.length >= maxActions) {
        break;
      }
    }
    
    return validated;
  }
  
  /**
   * Generate summary from LLM response
   */
  private generateSummary(llmText: string): string {
    
    // Simple extraction - in production might use another model for this
    const summaryLines = llmText.split("\n").filter((line) => line.startsWith("-") || line.includes("Summary"));
    
    return summaryLines.join("\n").slice(0, 500) || "Extracted action items from transcript.";
  }
  
  /**
   * Fallback to pattern extraction if LLM response fails
   */
  private fallbackToPatterns(text: string): ActionItemResult {
    
    const patterns = this.getPatternExtractionResults(text);
    return this.formatResult(patterns, "pattern-based", text, true);
  }
  
  /**
   * Format result object with required fields
   */
  private formatResult(
    actions: any[],
    method: string,
    sourceText: string,
    reviewRequired: boolean
  ): ActionItemResult {
    
    return {
      actions,
      summary: `Action items extracted via ${method}. Source text length: ${sourceText.length} chars.`,
      modelUsed: "pattern-based" as const, // or config.model if LLM used
      reviewRequired,
    };
  }
}

/**
 * Extract action items from text (convenience function)
 */
export async function extractActionItems(text: string): Promise<ActionItemResult> {
  
  const extractor = new ActionItemExtractor();
  return extractor.extract(text);
}
