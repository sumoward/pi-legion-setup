/**
 * Hash-based deduplication queue for transcripts
 */

export class HashDedupeQueue {
  private readonly maxSize: number;
  private readonly hashDatabase: Map<string, string>;
  private itemsInDb: Set<string> = new Set();

  constructor(maxSize?: number) {
    this.maxSize = maxSize || 1000;
    this.hashDatabase = new Map();
  }

  async isDuplicate(hash: string): Promise<boolean> {
    return this.itemsInDb.has(hash);
  }

  async addAndCheck(newText: string, hash: string): Promise<{isDuplicate?: boolean; text?: string}> {
    if (await this.isDuplicate(hash)) {
      return { isDuplicate: true };
    }
    
    this.hashDatabase.set(hash, newText);
    this.itemsInDb.add(hash);
    
    // Prune old items if exceeding max size
    if (this.itemsInDb.size > this.maxSize) {
      const firstHash = Array.from(this.hashDatabase.keys())[0];
      this.hashDatabase.delete(firstHash);
      this.itemsInDb.delete(firstHash);
    }
    
    return { text: newText };
  }

}
