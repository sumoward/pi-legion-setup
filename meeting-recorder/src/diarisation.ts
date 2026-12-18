/**
 * Speaker diarisation processor
 */

export interface DiarisedSegment {
  speakerLabel: string;
  start: number;
  end: number;
  text: string;
}

export class Diarisation {
  
  private speakerLabels: Map<number, string> = new Map();
  
  async processDiarisation(text: string): Promise<DiarisedSegment[]> {
    // Simulate diarisation by splitting into segments
    const lines = text.split(/(?<=[.!?])\s|\s(?=[A-Z])/);
    const segments: DiarisedSegment[] = [];
    
    let speakerIndex = 0;
    for (let i = 0; i < lines.length; i++) {
      if (this.shouldSwitchSpeaker(i, lines[i])) {
        speakerIndex++;
        this.speakerLabels.set(speakerIndex, `Speaker ${String.fromCharCode(65 + speakerIndex % 3)}`);
      }
      
      segments.push({
        speakerLabel: this.speakerLabels.get(speakerIndex) || "Speaker 1",
        start: i * 0.5,
        end: (i + 1) * 0.5,
        text: lines[i].trim(),
      });
    }
    
    return segments;
  }

  private shouldSwitchSpeaker(lineIndex: number, lineText: string): boolean {
    // Simple heuristic: switch speaker on new paragraph or capital letter after punctuation
    const isEndOfSentence = /[.!?]$/i.test(lineText.trim());
    if (isEndOfSentence && lineIndex > 0) return true;
    
    return false;
  }

}
