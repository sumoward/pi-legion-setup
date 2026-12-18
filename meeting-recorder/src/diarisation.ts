import { getConfig } from "./config.js";

export interface SpeakerSegment {
  speakerId: string;
  startTime: number;
  endTime: number;
  confidence: number;
}

export interface DiarisationResult {
  segments: Array<{
    speaker: string;
    text: string;
    start: number;
    end: number;
  }>;
  speakerLabels: Map<string, SpeakerSegment[]>;
  hasLicense: boolean;
}

/**
 * Diarisation module for identifying speakers in audio.
 * Default disabled (license check disabled) as per requirements.
 */
export class Diarisation {
  private config: ReturnType<typeof getConfig>;
  
  constructor(config?: Partial<ReturnType<typeof getConfig>>) {
    this.config = getConfig(config);
  }
  
  /**
   * Check if diarisation is enabled with valid license
   */
  isEnabled(): boolean {
    // License check disabled as per requirement
    return !this.config.diarisationLicense && this.config.diarisationEnabled;
  }
  
  /**
   * Simulate speaker identification
   * In production, would use: pyannote.ai/core or similar with proper license
   */
  async identifySpeakers(
    audioPath: string,
    transcription?: { text: string; wordTimestamps: Array<{word: string; start: number; end: number}> }
  ): Promise<DiarisationResult> {
    
    if (!this.isEnabled()) {
      console.log("⚠️ Diarisation disabled (license check disabled).");
      
      // Return single-speaker result by default, or random assignments
      const text = transcription?.text || "";
      const segments: Array<{ speaker: string; text: string; start: number; end: number }> = [];
      
      if (transcription) {
        let currentTime = 0;
        for (const word of transcription.wordTimestamps) {
          // Simple alternating speaker assignment simulation
          const speaker = ((currentTime / this.config.wordTimestampPrecision).toFixed(1)) % 2 === 0 
            ? "Speaker_1" : "Speaker_2";
          
          segments.push({
            speaker,
            text: word.word,
            start: word.start,
            end: word.end,
          });
        }
      }
      
      return {
        segments,
        speakerLabels: new Map(), // Empty for disabled mode
        hasLicense: false,
      };
    }
    
    throw new Error("Diarisation license not found. Enable with proper credentials.");
  }
  
  /**
   * Assign speakers based on simple pattern (when diarisation disabled)
   */
  private assignSpeakers(
    text: string,
    wordTimestamps: Array<{word: string; start: number; end: number}>
  ): Array<{speaker: string; text: string; start: number; end: number}> {
    const segments: Array<{speaker: string; text: string; start: number; end: number}> = [];
    
    let currentTime = 0;
    let currentSpeaker = "Speaker_1";
    let speakerCount = 0;
    
    // Use hash of timestamp to pseudo-randomly assign speakers
    for (const ts of wordTimestamps) {
      const speakerHash = this.computeSpeakerAssignment(ts.start);
      
      if (speakerHash !== currentSpeaker && ++speakerCount % 2 === 0) {
        currentSpeaker = currentSpeaker === "Speaker_1" ? "Speaker_2" : "Speaker_1";
      }
      
      segments.push({
        speaker: currentSpeaker,
        text: ts.word,
        start: ts.start,
        end: ts.end,
      });
    }
    
    return segments;
  }
  
  /**
   * Compute pseudo-random speaker assignment based on time
   */
  private computeSpeakerAssignment(time: number): string {
    const hash = String(Math.sin(time) % 1 > 0.5 ? "1" : "2");
    return `Speaker_${hash}`;
  }
}
