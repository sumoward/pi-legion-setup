/**
 * Test runner - simple script to run vitest directly with tsx for compilation
 */

import { execSync } from "child_process";
import path from "path";
import process from "process";

const cwd = process.cwd();
const meetingRecorderPath = path.join(cwd, "meeting-recorder");
const vitestScript = path.join(cwd, "node_modules/.bin/vitest");

console.log("Running test suite...\n");

try {
  // Run vitest directly with tsx for compilation support
  execSync(`tsx node_modules/.bin/vitest run --reporter=verbose`, { 
    stdio: "inherit",
    cwd,
    env: { ...process.env, NODE_OPTIONS: "--no-warnings" },
  });
} catch (error) {
  console.error("\nTests failed:", String(error));
  process.exit(1);
}

console.log("\n✓ All tests passed!");
