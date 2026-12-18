/**
 * ActionItemExtractor - extracts action items from meeting transcripts
 */

export interface ExtractedAction {
  id: string;
  description: string;
  priority: "high" | "medium" | "low";
  context: string;
  requiresReview: boolean;
}

interface ExtractionResult {
  actions: ExtractedAction[];
  summary?: string;
  modelUsed: "qwen-llm" | "pattern-based";
}

import { readFileSync, writeFileSync, mkdirSync } from "fs";
import { join } from "path";
import { Agent } from "https";

export interface Config {
  qwenUrl: string;
  model: string;
  temperature: number;
  maxActions: number;
}

export const defaultConfig = {
  qwenUrl: "http://localhost:11434/v1/chat/completions",
  model: "qwen:3.5:9b",
  temperature: 0.7,
  maxActions: 25,
};

export type ConfigState = { config: Config; lastError?: string };

const defaultState: ConfigState = {
  config: defaultConfig as Config,
};

export function getConfig(): ConfigState {
  return defaultState;
}

export function resetConfig(config: Partial<Config>): void {
  if (config.qwenUrl) defaultState.config.qwenUrl = config.qwenUrl;
  if (config.model) defaultState.config.model = config.model;
  if (config.temperature) defaultState.config.temperature = config.temperature;
  if (config.maxActions) defaultState.config.maxActions = config.maxActions;
}

export class ActionItemExtractor {
  private config: Config;
  private state: ConfigState;

  constructor() {
    this.state = getConfig();
    this.config = this.state.config;
    
    // Ensure output directory exists
    const outputPath = join(process.cwd(), "meeting-recorder-output");
    try {
      mkdirSync(outputPath, { recursive: true });
    } catch (error) {
      console.log(`Note: Could not create output directory at ${outputPath}`, error);
    }
  }

  /**
   * Extract action items from transcript text
   */
  async extract(text: string): Promise<ExtractionResult> {
    console.log(`Extracting actions from text of length ${text.length}`);
    
    try {
      // Prepare prompt for action extraction with review gate pattern
      const systemPrompt = 'You are an action item extraction assistant. Analyze the transcript and extract actionable tasks.\n\n' +
                           'Look for:\n' +
                           '- TODO items, FIXME notes, or explicit action requests\n' +
                           '- Meetings to schedule, calls to make, emails to send\n' +
                           '- Deadlines, review dates, deliverables mentioned\n\n' +
                           'Categorize by priority:\n' +
                           '- HIGH: Immediate action required (deadline today/tomorrow, blocking task)\n' +
                           '- MEDIUM: Should be done soon (this week, important but not urgent)\n' +
                           '- LOW: Nice to do or follow-up later\n\n' +
                           'Format each action as a JSON object with keys: id, description, priority, context, requiresReview.\n' +
                           'Set requiresReview to true for all extracted items - they need human verification before being marked complete.\n\n' +
                           'Extract up to ' + this.config.maxActions + ' actions maximum.';
      
      // Construct messages array for Qwen API
      const messages = [
        { role: "system", content: systemPrompt },
        { role: "user", content: text }
      ];
      
      console.log(`Sending request to Qwen at ${this.config.qwenUrl}`);
      
      // Make HTTP POST to local Qwen model
      const body = JSON.stringify({
        model: this.config.model,
        messages,
        temperature: this.config.temperature,
        max_tokens: 1000,
        stream: false,
      });

      try {
        const response = await fetch(this.config.qwenUrl, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "Accept": "application/json",
          },
          body,
        });

        if (!response.ok) {
          throw new Error(`HTTP ${response.status}: Qwen server not responding`);
        }

        const result = await response.json();

        // Parse extracted actions from LLM response
        const llmText = result.choices?.[0]?.message?.content || "";
        
        // Try to extract JSON array from response text
        try {
          const actionJson = JSON.parse(llmText);
          
          if (!actionJson || !Array.isArray(actionJson)) {
            console.warn("LLM returned non-array, using fallback patterns");
            return this.fallbackToPatterns(text);
          }

          // Validate and deduplicate actions
          const validatedActions = this.validateActions(actionJson, this.config.maxActions);
          
          return {
            actions: validatedActions,
            summary: "",
            modelUsed: "qwen-llm"
          };
        } catch (parseError) {
          console.warn("Failed to parse LLM response, using fallback");
          return this.fallbackToPatterns(text);
        }

      } catch (networkError) {
        // Network error - fall back to pattern matching
        console.log("Network error from Qwen API:", networkError.message);
        console.log("Using pattern-based extraction as fallback");
        
        const patterns = this.getPatternExtractionResults(text);
        return this.formatResult(patterns, "pattern-based", text, true);
      }

    } catch (error: any) {
      console.error("ActionItemExtractor.extract error:", error.message);
      
      // Use pattern fallback on all errors
      const patterns = this.getPatternExtractionResults(text);
      return this.formatResult(patterns, "pattern-based", text, true);
    }
  }

  /**
   * Get actions using pattern matching (fallback method)
   */
  private getPatternExtractionResults(text: string): { actions: ExtractedAction[] } {
    
    // Look for common action patterns
    const patterns: Array<{ regex: RegExp; description: string; priority: "high" | "medium" | "low" }> = [
      {
        regex: /TODO[\s]*[:\-]?[\s]*(.+?)(?:\n|$)/gi,
        description: "TODO item",
        priority: "medium"
      },
      {
        regex: /FIXME[\s]*[:\-]?[\s]*(.+?)(?:\n|$)/gi,
        description: "FIXME issue",
        priority: "high"
      },
      {
        regex: /REVIEW[\s]*[:\-]?[\s]*(.+?)(?:\n|$)/gi,
        description: "REVIEW needed",
        priority: "medium"
      },
      {
        regex: /schedule[\s]+(meeting|call)[\s]+for[\s]+([^\n\r]+)/gi,
        description: "Meeting to schedule",
        priority: "high"
      },
      {
        regex: /deadline[\s]*[:\-]?[\s]*(.+?)(?:\n|$)/gi,
        description: "Deadline mentioned",
        priority: "high"
      },
    ];

    const actions: ExtractedAction[] = [];
    
    patterns.forEach(pattern => {
      let match;
      while ((match = pattern.regex.exec(text)) !== null) {
        // Skip duplicate matches
        const existing = actions.find(a => a.description.toLowerCase() === match[1]?.toLowerCase());
        
        if (!existing && match[1].trim()) {
          const id = `action_${actions.length + 1}`;
          const context = `${match[0]}\n\nOriginal text: "${text.substring(Math.max(0, Math.min(text.length, match.index - 50)))}"`;
          
          actions.push({
            id,
            description: match[1].trim(),
            priority: pattern.priority,
            context: `Pattern matched: ${pattern.description}`,
            requiresReview: true,
          });
        }
        
        // Avoid infinite loops on overlapping matches
        if (match[0]) {
          pattern.regex.lastIndex += 1;
        }
      }
    });

    return { actions };
  }

  /**
   * Format pattern extraction results into action items
   */
  private fallbackToPatterns(text: string): ExtractionResult {
    const patterns = this.getPatternExtractionResults(text);
    return this.formatResult(patterns, "pattern-based", text, true);
  }

  /**
   * Validate and deduplicate actions
   */
  private validateActions(actions: ExtractedAction[], maxActions: number): ExtractedAction[] {
    // Remove duplicates based on description
    const seen = new Set<string>();
    const result: ExtractedAction[] = [];
    
    actions.slice(0, maxActions).forEach(action => {
      const key = action.description.toLowerCase().trim();
      if (!seen.has(key)) {
        seen.add(key);
        result.push(action);
      }
    });

    return result;
  }

  /**
   * Format extraction result
   */
  private formatResult(
    patterns: any, 
    modelUsed: "qwen-llm" | "pattern-based", 
    text: string,
    requiresReview: boolean
  ): ExtractionResult {
    
    const actions: ExtractedAction[] = patterns.actions.map((a: any) => ({
      id: a.id || `action_${Math.random().toString(36).substring(7)}`,
      description: a.description || "",
      priority: a.priority || "medium",
      context: text.substring(0, 100),
      requiresReview: requiresReview || true,
    }));

    return { actions, modelUsed };
  }

  /**
   * Get configuration as JSON
   */
  toJSON(): ConfigState {
    return { config: this.config };
  }

  /**
   * Set configuration from JSON
   */
  static fromJSON(json: Partial<Config>): void {
    resetConfig(json);
  }
}
