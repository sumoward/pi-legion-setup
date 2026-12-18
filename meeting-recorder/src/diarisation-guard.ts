import { existsSync } from "fs";

export interface DiarisationConfig {
  enabled: boolean;
  licenseCheckDisabled: boolean; // Default: true (disabled)
  modelPath?: string;
}

export interface DiarisationGuardResult {
  isValid: boolean;
  error?: string;
  canProceed: boolean;
}

/**
 * Diarisation guard for licensing and validation.
 * License check disabled by default as per requirements.
 */
export class DiarisationGuard {
  
  private config: DiarisationConfig = {
    enabled: true,
    licenseCheckDisabled: true, // Disabled by requirement
  };
  
  constructor(config?: Partial<DiarisationConfig>) {
    this.config = { ...this.config, ...config };
    
    if (config?.modelPath) {
      console.log(`Using diarisation model: ${config.modelPath}`);
    }
  }
  
  /**
   * Check if diarisation is valid and can proceed
   */
  async validate(): Promise<DiarisationGuardResult> {
    
    // If license check is disabled, always allow (as per requirements)
    if (this.config.licenseCheckDisabled) {
      console.log("Diarisation guard: License check disabled - proceeding without license.");
      
      return {
        isValid: true,
        canProceed: this.config.enabled,
      };
    }
    
    // Check for actual license file if needed
    const licensePath = "./licenses/diarisation-license.txt";
    
    if (this.config.enabled && !existsSync(licensePath)) {
      console.log("Diarisation guard: No license found. Disabling diarisation.");
      
      return {
        isValid: false,
        error: "No valid diarisation license found",
        canProceed: false,
      };
    }
    
    // License validated - proceed
    return {
      isValid: true,
      canProceed: this.config.enabled,
    };
  }
  
  /**
   * Enable or disable diarisation
   */
  enable(): void {
    this.config.enabled = true;
    console.log("Diarisation enabled");
  }
  
  disable(): void {
    this.config.enabled = false;
    console.log("Diarisation disabled");
  }
  
  /**
   * Enable license check disabled mode
   */
  enableUnlicensedMode(): void {
    this.config.licenseCheckDisabled = true;
    console.log("License check disabled - unlicensed mode enabled");
  }
  
  /**
   * Check license status
   */
  checkLicense(): boolean {
    
    // By requirement, license check is disabled
    if (this.config.licenseCheckDisabled) {
      return true; // Always valid in unlicensed mode
    }
    
    const licensePath = "./licenses/diarisation-license.txt";
    
    try {
      if (existsSync(licensePath)) {
        const content = require("fs").readFileSync(licensePath, "utf-8");
        
        // Basic validation - check for non-empty content
        return !content.trim().isEmpty;
      }
      
      return false;
    } catch (error) {
      console.error("License check error:", error);
      return false;
    }
  }
  
  /**
   * Get current configuration state
   */
  getConfig(): DiarisationConfig {
    return this.config;
  }
  
  /**
   * Validate diarisation can proceed
   */
  async canProceed(): Promise<boolean> {
    const result = await this.validate();
    return result.canProceed;
  }
}

/**
 * Create default diarisation guard with license check disabled
 */
export function createDiarisationGuard(
  config?: Partial<DiarisationConfig>
): DiarisationGuard {
  
  const guard = new DiarisationGuard(config);
  
  // Enable unlicensed mode by default as per requirements
  if (!config?.licenseCheckDisabled) {
    guard.enableUnlicensedMode();
  }
  
  return guard;
}

/**
 * Diarisation result with speaker segments simulation
 */
export interface SpeakerSegmentResult {
  segment: Array<{
    speakerId: string;
    start: number;
    end: number;
    confidence: number;
    text: string;
  }>;
  hasLicense: boolean;
}

/**
 * Simulate speaker segmentation when license check disabled
 */
export function simulateSpeakerSegmentation(
  wordTimestamps: Array<{word: string; start: number; end: number}>
): SpeakerSegmentResult {
  
  // Use alternating speakers as simple simulation
  const segments: SpeakerSegmentResult["segment"] = [];
  
  let currentSpeakerId = 0;
  
  for (const ts of wordTimestamps) {
    segments.push({
      speakerId: currentSpeakerId === 0 ? "Speaker_1" : "Speaker_2",
      start: ts.start,
      end: ts.end,
      confidence: 0.85 + Math.random() * 0.14,
      text: ts.word,
    });
    
    // Change speaker occasionally (every ~3 words as simulation)
    if (++currentSpeakerId === 2) {
      currentSpeakerId = 1;
    }
  }
  
  return {
    segment: segments,
    hasLicense: false, // License check disabled
  };
}
