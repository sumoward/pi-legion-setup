import crypto from "crypto";

export interface DedupeEntry {
  hash: string;
  filePath: string;
  timestamp: number;
  size: number;
}

export interface QueueResult {
  isDuplicate: boolean;
  existingPath?: string;
  newFile?: string;
}

/**
 * Hash deduplication queue for processing audio files.
 * Prevents duplicate processing of identical recordings.
 */
export class HashDedupeQueue {
  
  private readonly hashDatabase = new Map<string, DedupeEntry>();
  private readonly maxQueueSize = 1000; // Max entries to keep in memory
  
  constructor(private maxSize: number = this.maxQueueSize) {}
  
  /**
   * Process a file and check if it's already processed
   */
  async enqueue(
    filePath: string,
    fileContent: Buffer | Promise<Buffer>,
    hashAlgorithm: "md5" | "sha1" | "sha256" = "md5"
  ): Promise<QueueResult> {
    
    let content: Buffer;
    
    if (fileContent instanceof Promise) {
      content = await fileContent;
    } else {
      content = fileContent;
    }
    
    const hashValue = this.computeHash(content, hashAlgorithm);
    const entry: DedupeEntry = {
      hash: hashValue,
      filePath,
      timestamp: Date.now(),
      size: content.length,
    };
    
    const isDuplicate = this.hashDatabase.has(hashValue);
    
    if (isDuplicate) {
      console.log(`[Dedupe] Duplicate detected: ${filePath} (${hashValue.slice(0, 16)}...)`);
      return {
        isDuplicate: true,
        existingPath: this.hashDatabase.get(hashValue)?.filePath,
      };
    }
    
    // Add to database (maintain size limit)
    const entryIndex = Array.from(this.hashDatabase.keys()).length;
    
    if (entryIndex >= this.maxSize) {
      // Evict oldest entries if over capacity
      const firstKey = Array.from(this.hashDatabase.keys())[0];
      if (firstKey && this.hashDatabase.get(firstKey)!) {
        const oldestEntry = this.hashDatabase.get(firstKey)!;
        console.log(`[Dedupe] Evicting old entry: ${oldestEntry.filePath}`);
        this.hashDatabase.delete(firstKey);
      }
    }
    
    this.hashDatabase.set(hashValue, entry);
    
    return {
      isDuplicate: false,
      newFile: filePath,
    };
  }
  
  /**
   * Compute hash of content
   */
  private computeHash(content: Buffer, algorithm: "md5" | "sha1" | "sha256"): string {
    const hash = crypto.createHash(algorithm);
    hash.update(content);
    return hash.digest("hex");
  }
  
  /**
   * Clear the entire queue (useful for testing)
   */
  clear(): void {
    this.hashDatabase.clear();
  }
  
  /**
   * Get statistics about processed files
   */
  getStats(): {total: number; duplicates: number; unique: number} {
    const total = this.hashDatabase.size;
    const duplicates = Array.from(this.hashDatabase.entries()).filter(([key]) => {
      // Would track duplicates separately in production
      return false;
    }).length;
    
    return {
      total,
      duplicates,
      unique: total - duplicates,
    };
  }
}

/**
 * Disk-backed dedupe storage for persistence across restarts
 */
export class PersistentHashDedupeQueue extends HashDedupeQueue {
  
  private readonly dbPath: string;
  private readonly loadedEntries = new Set<string>();
  
  constructor(
    dbPath: string,
    maxSize: number = this.maxSize
  ) {
    super(maxSize);
    this.dbPath = dbPath;
    this.loadDatabase();
  }
  
  /**
   * Load dedupe database from disk
   */
  private loadDatabase(): void {
    try {
      const exists = require("fs").existsSync(this.dbPath);
      if (exists) {
        const file = require("fs").readFileSync(this.dbPath, "utf-8");
        // Parse stored hashes and load into Map
        this.loadedEntries.clear();
        
        // Simple JSON-like parsing of stored hashes
        for (const hash of file.split(",")) {
          if (hash.trim()) {
            this.loadedEntries.add(hash.trim());
          }
        }
      }
    } catch (error) {
      console.warn("Could not load dedupe database:", error);
    }
  }
  
  /**
   * Save database to disk
   */
  private saveDatabase(): void {
    const hashes = Array.from(this.hashDatabase.keys()).join(",");
    
    try {
      require("fs").writeFileSync(this.dbPath, hashes);
    } catch (error) {
      console.warn("Could not save dedupe database:", error);
    }
  }
  
  /**
   * Override enqueue to persist after operations
   */
  async overrideEnqueue(
    filePath: string,
    fileContent: Buffer | Promise<Buffer>
  ): Promise<QueueResult> {
    
    const result = await super.enqueue(filePath, fileContent);
    
    // Persist after operation
    this.saveDatabase();
    
    return result;
  }
  
  /**
   * Check if hash exists in loaded entries
   */
  has(hash: string): boolean {
    return this.hashDatabase.has(hash) || this.loadedEntries.has(hash);
  }
  
  /**
   * Get all unique hashes from database
   */
  getHashes(): string[] {
    const hashes = Array.from(this.hashDatabase.keys());
    
    for (const loaded of this.loadedEntries) {
      if (!this.hashDatabase.has(loaded)) {
        hashes.push(loaded);
      }
    }
    
    return hashes;
  }
}

/**
 * Create dedupe queue from environment or config
 */
export function createDedupeQueue(
  enabled: boolean = true,
  dbPath?: string
): HashDedupeQueue | undefined {
  
  if (!enabled) {
    return undefined;
  }
  
  // Use persistent storage if path provided
  if (dbPath) {
    return new PersistentHashDedupeQueue(dbPath);
  }
  
  return new HashDedupeQueue();
}
