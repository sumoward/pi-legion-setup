#!/usr/bin/env tsx
/** Test runner for meeting-recorder plugin - standalone test script */

import { writeFileSync, mkdirSync } from "fs";
import { join } from "path";

const testDir = join(process.cwd(), "test-temp");

// Mock fetch for standalone tests
(global as any).fetch = async (_url: string) => ({ ok: false, status: 404 });

function setupTestDir(): void {
  try {
    if (!writeFileSync(testDir + "/.keep", "", "utf8")) {
      mkdirSync(testDir, { recursive: true });
    }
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
    if (mod) {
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
    if (mod) {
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
    // Check for main class (exported differently)
    if (typeof mod.OutputFormatter === "function" || typeof mod.generateAll === "function") {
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
    const mod = await import("../src/dictation-preemption.js");
    if (mod && typeof mod.DictationPreemption === "function") {
      results.push({ name: "DictationPreemption class", passed: true });
      console.log("OK DictationPreemption imported");
    } else {
      results.push({ name: "DictationPreemption class", passed: false });
    }
  } catch (e: any) {
    console.log("ERR DictationPreemption:", e.message?.slice(0, 50));
    results.push({ name: "DictationPreemption class", passed: false });
  }
  
  try {
    const mod = await import("../src/diarisation-guard.js");
    if (mod && typeof mod.DiarisationGuard === "function") {
      results.push({ name: "DiarisationGuard class", passed: true });
      console.log("OK DiarisationGuard imported");
    } else {
      results.push({ name: "DiarisationGuard class", passed: false });
    }
  } catch (e: any) {
    console.log("ERR DiarisationGuard:", e.message?.slice(0, 50));
    results.push({ name: "DiarisationGuard class", passed: false });
  }
  
  try {
    const mod = await import("../src/whisper-processor.js");
    new (mod as any).WhisperProcessor(process.cwd());
    results.push({ name: "WhisperProcessor instantiation", passed: true });
    console.log("OK WhisperProcessor instantiated");
  } catch (e: any) {
    console.log("ERR WhisperProcessor instantiation:", e.message?.slice(0, 50));
    results.push({ name: "WhisperProcessor instantiation", passed: false });
  }
  
  try {
    const mod = await import("../src/action-item-extractor.js");
    new (mod as any).ActionItemExtractor();
    if (typeof (mod as any).ActionItemExtractor.prototype.extract === "function") {
      results.push({ name: "ActionItemExtractor instantiation", passed: true });
      console.log("OK ActionItemExtractor instantiated");
    } else {
      results.push({ name: "ActionItemExtractor instantiation", passed: false });
    }
  } catch (e: any) {
    console.log("ERR ActionItemExtractor:", e.message?.slice(0, 50));
    results.push({ name: "ActionItemExtractor instantiation", passed: false });
  }
  
  try {
    await global.fetch("http://localhost:8765/test");
    results.push({ name: "Mock fetch implementation", passed: true });
    console.log("OK Mock fetch works");
  } catch (e) {
    // Expected for mocked environment
    results.push({ name: "Mock fetch implementation", passed: false });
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
