/**
 * Dictation preemption mode implementation
 * Handles dictation requests with priority over regular batch processing
 */

import crypto from "node:crypto";
import process from "node:process";

export interface DictationResult {
  text: string;
  hash: string;
  preemption: boolean;
}

const STORAGE_DIR = "./outputs/dictations";
const MAX_STORED_ITEMS = 1000;
let storedItems: Array<{text: string; hash: string}> = [];

export class DictationPreemption {
  private storageDir: string = STORAGE_DIR;
  
  constructor() {}
  
  storeDictation(text: string): void {
    const hash = crypto.createHash("md5").update(text).digest("hex");
    
    // Limit stored items to MAX_STORED_ITEMS
    if (storedItems.length >= MAX_STORED_ITEMS) {
      // Remove oldest items
      storedItems.shift();
    }
    
    // Store new item
    storedItems.push({ text, hash });
    
    console.log(`Dictation stored: ${hash.slice(0, 8)}...`);
  }
  
  processDictation(text: string): DictationResult {
    const hash = crypto.createHash("md5").update(text).digest("hex");
    
    // Check if already processed (deduplication)
    const existingIndex = storedItems.findIndex(item => item.hash === hash);
    if (existingIndex !== -1) {
      console.log(`Dictation duplicate detected, skipping: ${hash.slice(0, 8)}...`);
      return { text, hash, preemption: false };
    }
    
    // Store the text first
    this.storeDictation(text);
    
    console.log(`\n=== Dictation Processing ===`);
    console.log(`Text stored with hash: ${hash.slice(0, 16)}...`);
    console.log(`Dictation mode enabled. This takes priority over batch processing.`);
    
    // Return result that can be used for further processing
    return {
      text,
      hash,
      preemption: true,
    };
  }
  
  clearStoredItems(): void {
    storedItems = [];
    console.log("Dictation storage cleared.");
  }
  
  getStoredDictations(): Array<DictationResult> {
    return storedItems.map(item => ({
      text: item.text,
      hash: item.hash,
      preemption: true,
    }));
  }
}

export default DictationPreemption;
