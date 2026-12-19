import { defineConfig } from "vitest/config";

export default defineConfig({
  test: {
    globals: true,
    environment: "node",
    include: [
      "tests/**/*.test.ts",
      "config/**/*.test.ts",
    ],
    isolate: false,
    deps: { inline: ["vitest"] },
    setupFiles: [],
    testTimeout: 10000, // Give integration tests enough time
  },
});
