import { defineConfig } from "vitest/config";

export default defineConfig({
  test: {
    globals: true,
    environment: "node",
    include: [
      "meeting-recorder/tests/**/*.test.ts",
      "tests/**/*test.ts",
    ],
    isolate: false,
    deps: { inline: ["vitest"] },
    setupFiles: [],
  },
});
