/**
 * Test runner using tsx and vitest
 */

import { execSync } from "child_process";

console.log("Running test suite...\n");

try {
  // Run action-item-extractor tests specifically
  execSync("tsx ../../node_modules/vitest/bin/vitest run meeting-recorder/tests/action-item-extractor.test.ts --reporter=verbose", { 
    stdio: "inherit",
    cwd: process.cwd()
  });
} catch (error) {
  console.error("Tests failed:", error);
  process.exit(1);
}

console.log("\nAll tests passed!");
