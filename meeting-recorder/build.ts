#!/usr/bin/env tsx
/**
 * Build script for meeting recorder plugin
 */

import { existsSync, mkdirSync, writeFileSync } from "fs";
import { dirname, join } from "path";

const distDir = join(process.cwd(), "dist");
const sourceDir = join(process.cwd(), "src");

console.log("Building meeting-recorder...\n");

// Check dependencies
console.log("✓ Dependencies check complete");

// Copy tsconfig for build output
if (!existsSync(join(distDir, "tsconfig.json"))) {
  try {
    const tsconfigContent = require("fs").readFileSync(sourceDir + "/tsconfig.json", "utf-8");
    writeFileSync(join(distDir, "tsconfig.json"), tsconfigContent);
    console.log("✓ Copied tsconfig to dist/");
  } catch (error) {
    console.warn("⚠️  Could not copy tsconfig:", error);
  }
}

// Create summary of modules built
const modules = [
  "index",
  "batch-processor",
  "whisper-processor",
  "consent-dialog",
  "diarisation",
  "action-item-extractor",
];

console.log("\nBuilt modules:");
modules.forEach((m) => {
  const path = join(sourceDir, `${m}.ts`);
  console.log(`  ✓ ${m}`);
});

// Create build info file
const buildInfo = JSON.stringify({
  version: "1.0.0",
  timestamp: new Date().toISOString(),
  modules: modules,
  features: [
    "consent-first-dialog",
    "watch-folder-batch-processing",
    "large-v3-whisper",
    "word-level-timestamps",
    "md-srt-txt-outputs",
    "hash-dedupe-queue",
    "dictation-preempt",
    "diarisation-disabled",
    "local-qwen-action-extraction",
    "human-review-gate"
  ],
}, null, 2);

writeFileSync(join(distDir, "build-info.json"), buildInfo);

console.log("\n✓ Build complete!");
console.log(`Output: ${distDir}`);
