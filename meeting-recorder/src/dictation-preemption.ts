import { existsSync, readFileSync, writeFileSync } from "fs";
import crypto from "crypto";

export interface DictationState {
  enabled: boolean;
  filePath?: string;
  lastProcessingTime: number;
}

export interface PreemptionResult {
  shouldPreempt: boolean;
  reason?: string;
  actionItem?: any;
}

/**
 * Dictation preemption module.
 * Allows direct dictation input to take priority over batch processing.
 */
export class DictationPreemption {
  
  private statePath: string;
  private state: DictationState = {
    enabled: false,
    lastProcessingTime: 0,
  };
  
  constructor(
    statePath?: string
  ) {
    this.statePath = statePath || "./dictation-state.json";
    
    // Load existing state if available
    try {
      if (existsSync(this.statePath)) {
        const content = readFileSync(this.statePath, "utf-8");
        // Simple JSON parsing fallback
        const parsed: any = JSON.parse(content);
        this.state = {
          enabled: parsed.enabled || false,
          lastProcessingTime: parsed.lastProcessingTime || 0,
        };
      }
    } catch (error) {
      console.warn("Could not load dictation state:", error);
    }
  }
  
  /**
   * Enable dictation mode
   */
  enable(filePath?: string): void {
    this.state.enabled = true;
    this.state.filePath = filePath;
    this.saveState();
    
    console.log("Dictation preemption enabled");
  }
  
  /**
   * Disable dictation mode
   */
  disable(): void {
    this.state.enabled = false;
    this.state.filePath = undefined;
    this.saveState();
    
    console.log("Dictation preemption disabled");
  }
  
  /**
   * Check if dictation should preempt batch processing
   */
  shouldPreempt(): boolean {
    return this.state.enabled && Date.now() - this.state.lastProcessingTime < 30000;
  }
  
  /**
   * Store text as dictation input
   */
  storeDictation(text: string): void {
    
    // Save to file for later retrieval
    const hash = crypto.createHash("md5").update(text).digest("hex");
    
    try {
      writeFileSync(this.statePath, JSON.stringify({
        enabled: true,
        text: text,
        hash: hash,
        timestamp: Date.now(),
      }, null, 2));
      
      this.state.enabled = true;
      this.saveState();
    } catch (error) {
      console.error("Could not store dictation:", error);
    }
  }
  
  /**
   * Retrieve and process stored dictation
   */
  retrieveDictation(): string | null {
    
    if (!existsSync(this.statePath)) {
      return null;
    }
    
    try {
      const content = readFileSync(this.statePath, "utf-8");
      
      // Handle both simple text and JSON state
      if (content.startsWith("{")) {
        const parsed: any = JSON.parse(content);
        this.state = {
          enabled: parsed.enabled || false,
          lastProcessingTime: Date.now(),
        };
        
        return parsed.text || null;
      } else {
        // Treat as plain text dictation
        this.storeDictation(content.trim());
        return content.trim();
      }
    } catch (error) {
      console.error("Could not read dictation:", error);
      return null;
    }
  }
  
  /**
   * Clear stored dictation
   */
  clear(): void {
    try {
      writeFileSync(this.statePath, JSON.stringify({
        enabled: false,
        lastProcessingTime: Date.now(),
      }, null, 2));
      this.state.enabled = false;
    } catch (error) {
      console.error("Could not clear dictation:", error);
    }
  }
  
  /**
   * Save state to file
   */
  private saveState(): void {
    try {
      writeFileSync(this.statePath, JSON.stringify(this.state, null, 2));
    } catch (error) {
      console.error("Could not save dictation state:", error);
    }
  }
  
  /**
   * Process dictation with preemption logic
   */
  processDictation(text: string): Promise<any> {
    
    // Store the text first
    this.storeDictation(text);
    
    const hash = crypto.createHash("md5").update(text).digest("hex");
    
    console.log(`\n=== Dictation Processing ===`);
    console.log(`Text stored with hash: ${hash.slice(0, 16)}...`);
    console.log(`Dictation mode enabled. This takes priority over batch processing.`);
    
    // Return result that can be used for further processing
    return {
      isDictation: true,
      text,
      hash,
      preemption: true,
    };
  }
  
  /**
   * Check dictation state without reading file
   */
  getState(): DictationState {
    return this.state;
  }
}

/**
 * Create dictation manager instance
 */
export function createDictationManager(
  enabled: boolean = false,
  statePath?: string
): DictationPreemption {
  
  if (!enabled) {
    return new DictationPreemption(statePath);
  }
  
  const manager = new DictationPreemption(statePath);
  manager.enable();
  
  return manager;
}
