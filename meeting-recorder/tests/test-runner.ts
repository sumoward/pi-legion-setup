#!/usr/bin/env tsx
/** Test runner for meeting-recorder plugin - standalone test script */

import { writeFileSync, mkdirSync } from "fs";
import { join } from "path";

const testDir = join(process.cwd(), "test-temp");

// Mock fetch for standalone tests
(global as any).fetch = async (_url: string) => ({ ok: false, status: 404 });

function setupTestDir(): void {
  try {
    mkdirSync(testDir, { recursive: true });
    writeFileSync(testDir + "/.keep", "", "utf8");
  } catch (error) {
    console.log("Note: Test directory may not exist");
  }
}

async function runTests(): Promise<void> {
  setupTestDir();
  
  console.log("============================================================");
  console.log("RUNNING MEETING RECORDER UNIT TESTS");
  console.log("============================================================\n");
  
  const results: Array<{name: string; passed: boolean}> = [];
  
  // Test imports
  console.log("[TEST] Importing modules...");
  
  try {
    const mod = await import("../src/whisper-processor.js");
    if (mod && typeof mod.WhisperProcessor === "function") {
      results.push({ name: "WhisperProcessor import", passed: true });
      console.log("OK WhisperProcessor imported");
    } else {
      results.push({ name: "WhisperProcessor import", passed: false });
    }
  } catch (e: any) {
    console.log("ERR WhisperProcessor:", e.message?.slice(0, 50));
    results.push({ name: "WhisperProcessor import", passed: false });
  }
  
  try {
    const mod = await import("../src/action-item-extractor.js");
    if (mod && typeof mod.ActionItemExtractor === "function") {
      results.push({ name: "ActionItemExtractor import", passed: true });
      console.log("OK ActionItemExtractor imported");
    } else {
      results.push({ name: "ActionItemExtractor import", passed: false });
    }
  } catch (e: any) {
    console.log("ERR ActionItemExtractor:", e.message?.slice(0, 50));
    results.push({ name: "ActionItemExtractor import", passed: false });
  }
  
  try {
    const mod = await import("../src/output-formatter.js");
    // Check for class instance and static method
    if (mod.OutputFormatter && typeof mod.OutputFormatter.generateAll === "function") {
      results.push({ name: "OutputFormatter module", passed: true });
      console.log("OK OutputFormatter imported");
    } else {
      results.push({ name: "OutputFormatter module", passed: false });
    }
  } catch (e: any) {
    console.log("ERR OutputFormatter:", e.message?.slice(0, 50));
    results.push({ name: "OutputFormatter module", passed: false });
  }
  
  try {
    const mod = await import("../src/hash-dedupe-queue.js");
    if (mod && typeof mod.HashDedupeQueue === "function") {
      results.push({ name: "HashDedupeQueue class", passed: true });
      console.log("OK HashDedupeQueue imported");
    } else {
      results.push({ name: "HashDedupeQueue class", passed: false });
    }
  } catch (e: any) {
    console.log("ERR HashDedupeQueue:", e.message?.slice(0, 50));
    results.push({ name: "HashDedupeQueue class", passed: false });
  }
  
  try {
    const mod = await import("../src/consent-dialog.js");
    if (mod && typeof mod.ConsentDialog === "function") {
      results.push({ name: "ConsentDialog class", passed: true });
      console.log("OK ConsentDialog imported");
    } else {
      results.push({ name: "ConsentDialog class", passed: false });
    }
  } catch (e: any) {
    console.log("ERR ConsentDialog:", e.message?.slice(0, 50));
    results.push({ name: "ConsentDialog class", passed: false });
  }
  
  // Summary
  const passed = results.filter(r => r.passed).length;
  const failed = results.length - passed;
  const total = results.length;
  
  console.log("\n[SUMMARY]");
  console.log("Total tests:", total, "| Passed:", passed, "| Failed:", failed);
  console.log("Success rate:", ((passed / Math.max(1, total)) * 100).toFixed(1) + "%\n");
  
  if (failed > 0) {
    console.log("Failed tests:");
    results.filter(r => !r.passed).forEach(({ name }) => {
      console.log("  - " + name);
    });
  } else {
    console.log("\nAll tests passed!\n");
  }
  
  try {
    const report = JSON.stringify({ timestamp: new Date().toISOString(), results, summary: { total, passed, failed } }, null, 2);
    writeFileSync(testDir + "/test-report.json", report + "\n", "utf8");
    console.log("Report saved to test-temp/test-report.json\n");
  } catch (e) {
    // Skip if no filesystem access
  }
  
  console.log("============================================================");
  process.exit(failed > 0 ? 1 : 0);
}

runTests().catch((err) => {
  console.error("Error:", err.message);
  process.exit(1);
});
