/** Speaker diarisation: disabled until a licence-checked model is integrated. No fabricated speakers/timestamps. */
export interface DiarisedSegment { speakerLabel: string; start: number; end: number; text: string }
export class Diarisation {
  async processDiarisation(_text: string): Promise<DiarisedSegment[]> {
    throw new Error("Diarisation is disabled: no licence-checked diarisation model is integrated yet.");
  }
}
