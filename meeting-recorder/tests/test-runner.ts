#!/usr/bin/env tsx
/**
 * Test runner script for meeting recorder
 */

import { run } from "bun:test";
import { join, dirname } from "path";

const testDir = join(process.cwd(), ".."); // Go up to plugin root
const relativePath = "./tests/index.test.ts";

console.log("Meeting Recorder - Test Runner\n");
console.log(`Running tests from: ${process.cwd()}`);
console.log(`Test file: ${relativePath}\n`);

run({
  files: [relativePath],
  coverage: {
    include: ["../src/**/*"],
    exclude: ["**/*.test.ts"],
  },
});
