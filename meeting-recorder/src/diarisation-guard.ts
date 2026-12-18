/**
 * Guard for diarisation (speaker separation) functionality
 */

export interface DiarisationGuardResult {
  hasError: boolean;
  errorMessage?: string;
  requiresHumanReview: boolean;
}

export class DiarisationGuard {
  
  async checkDiarisation(text: string): Promise<DiarisationGuardResult> {
    // Check if text indicates speaker changes or multi-speaker content
    const speakerChangePatterns = [/\(?[Ss]peaker [A-Za-z]+\)?/, /\(?[Pp]erson [A-Z]\)?/];
    
    for (const pattern of speakerChangePatterns) {
      if (text.match(pattern)) {
        return {
          hasError: true,
          errorMessage: "Multi-speaker content detected - diarisation may be needed",
          requiresHumanReview: true,
        };
      }
    }
    
    return { hasError: false, requiresHumanReview: false };
  }

}
