import { describe, expect, test } from "bun:test";
import { readFileSync } from "node:fs";
const build = readFileSync(new URL("../build.ts", import.meta.url), "utf8");
const client = readFileSync(new URL("./client.ts", import.meta.url), "utf8");
describe("voice UI honesty + save feedback", () => {
  test("Win+H labelled as reliable fallback in initial HTML", () => {
    expect(build).toContain("Fallback (reliable)");
    expect(build).toContain("Win+H");
    expect(client).toContain("Win+H Dictate (fallback");
  });
  test("save status sits beside the save button and is aria-live", () => {
    expect(build).toContain('id="saveSettingsBtn"');
    expect(build).toContain('id="settingsSaveStatus" role="status" aria-live="polite"');
    expect(client).toContain("Saved at");
    expect(client).toContain("server returned no settings snapshot");
  });
  test("mic refusal switches to Win+H regardless of timing; denied perm too", () => {
    expect(client).toContain('permState === "denied"');
    expect(client).not.toContain("elapsed < 1200");
  });
  test("denied -> granted restores Push to Talk (permission block recomputed)", () => {
    expect(client).toContain('voiceBlockedByPermission = permState === "denied"');
    expect(client).toContain("voiceBlockedByFrame || voiceBlockedByPermission");
    expect(client).not.toContain('permState === "denied") {\n    voiceBlockedByFrame = true');
  });
});
