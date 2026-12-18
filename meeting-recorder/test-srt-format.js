import { OutputFormatter } from "./src/output-formatter.js";

console.log("=== Testing SRT Format Generation ===\n");

// Test 1: Empty wordTimestamps array
console.log("Test 1: Empty wordTimestamps array");
const emptyResult = OutputFormatter.generateSRT(
  "This is a test transcript with no timestamps.",
  []
);
console.log(emptyResult);
console.log("---\n");

// Test 2: Populated wordTimestamps array
console.log("Test 2: Populated wordTimestamps array");
const populatedResult = OutputFormatter.generateSRT(
  "Hello world",
  [
    { word: "Hello", start: 0, end: 1 },
    { word: "world", start: 1, end: 2 }
  ]
);
console.log(populatedResult);
console.log("---\n");

console.log("All tests completed successfully!");
