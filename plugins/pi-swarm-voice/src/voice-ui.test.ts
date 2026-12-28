import { describe, expect, test } from "bun:test";
import { readFileSync } from "node:fs";
import { structuredSwarmCommands } from "./server.ts";
import { deriveRepoSlugFromSpec, sanitizeSlug } from "./slug.ts";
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

// Behavioral harness: extract the real blocker state, classification,
// diagnostics, button-mode and mic-test code from client.ts and run it
// against mocked browser APIs, so the denied -> granted -> retest sequence
// is exercised rather than pattern-matched.
function sliceBetween(start: string, end: string): string {
  const a = client.indexOf(start);
  const b = client.indexOf(end, a);
  if (a < 0 || b < 0) throw new Error(`slice markers not found: ${start} .. ${end}`);
  return client.slice(a, b);
}

function makeVoiceHarness() {
  const elements = new Map<string, any>();
  const $ = (id: string) => {
    if (!elements.has(id)) elements.set(id, { textContent: "", innerHTML: "", className: "", style: {} });
    return elements.get(id);
  };
  const env = { frameAllowsMic: true, permState: "denied", micError: null as Error | null };
  const windowObj: any = {
    isSecureContext: true,
    SpeechRecognition: class {},
    AudioContext: class {
      createMediaStreamSource() { return { connect() {} }; }
      createAnalyser() {
        return { fftSize: 0, frequencyBinCount: 128, getByteTimeDomainData(arr: Uint8Array) { arr.fill(128); } };
      }
      async close() {}
    },
  };
  windowObj.self = windowObj;
  windowObj.top = {};
  const documentObj: any = {
    permissionsPolicy: { allowsFeature: () => env.frameAllowsMic },
  };
  const navigatorObj: any = {
    permissions: { query: async () => ({ state: env.permState }) },
    mediaDevices: {
      getUserMedia: async () => {
        if (env.micError) throw env.micError;
        return { getTracks: () => [{ stop() {} }] };
      },
    },
  };
  const code = [
    sliceBetween("let voiceBlockedByFrame", "let isListening"),
    "let isListening = false; let activeRecognition: any = null;",
    'const SPEECH_LOCALES = ["en-IE", "en-GB", "en-US"]; let localeIndex = 0;',
    "let micStream: any = null; let audioCtx: any = null; let meterRaf: any = null;",
    sliceBetween("function detectFrameMicPolicy", "async function transcribeRecordingOrTyping"),
    sliceBetween("async function toggleMicTest", "// --- Server Tool Calls ---"),
    "return { voiceBlocked, refreshMicDiagnostics, toggleMicTest, recordNotAllowedBlock,",
    "  flags: () => ({ frame: voiceBlockedByFrame, permission: voiceBlockedByPermission,",
    "    refusal: voiceBlockedByRefusal, speech: voiceBlockedBySpeechService,",
    "    micFailure: voiceBlockedByMicTestFailure }) };",
  ].join("\n");
  const transformed = new (globalThis as any).Bun.Transpiler({ loader: "ts" }).transformSync(code);
  const transpiled = typeof transformed === "string" ? transformed : transformed.code;
  const factory = new Function("window", "document", "navigator", "$", "requestAnimationFrame", "cancelAnimationFrame", transpiled);
  const api = factory(windowObj, documentObj, navigatorObj, $, () => 1, () => {});
  return { ...api, env, elements };
}

const flush = () => new Promise((r) => setTimeout(r, 0));
const notAllowed = () => Object.assign(new Error("Permission denied"), { name: "NotAllowedError" });

describe("mic test failure classification (behavioral)", () => {
  test("failed test while denied, then grant + successful retest restores Push to Talk", async () => {
    const h = makeVoiceHarness(); // frame allows mic, permission denied
    h.env.micError = notAllowed();
    await h.toggleMicTest();
    await flush(); // let the diagnostics refresh settle
    expect(h.flags()).toEqual({ frame: false, permission: true, refusal: false, speech: false, micFailure: false });
    expect(h.voiceBlocked()).toBe(true);
    expect(h.elements.get("voiceBtn").innerHTML).toContain("Win+H");

    h.env.permState = "granted";
    h.env.micError = null;
    await h.toggleMicTest(); // successful retest, no diagnostics re-check first
    await flush();
    expect(h.flags()).toEqual({ frame: false, permission: false, refusal: false, speech: false, micFailure: false });
    expect(h.voiceBlocked()).toBe(false);
    expect(h.elements.get("voiceBtn").innerHTML).toContain("Push to Talk");
  });

  test("successful mic test retains an independent speech-service block", async () => {
    const h = makeVoiceHarness();
    h.env.permState = "granted";
    await h.recordNotAllowedBlock("speech"); // frame allows + granted => speech service
    expect(h.flags().speech).toBe(true);
    await h.toggleMicTest(); // meter works
    await flush();
    expect(h.flags()).toEqual({ frame: false, permission: false, refusal: false, speech: true, micFailure: false });
    expect(h.voiceBlocked()).toBe(true);
    expect(h.elements.get("voiceBtn").innerHTML).toContain("Win+H");
  });

  test("confirmed frame policy block latches frame, not permission", async () => {
    const h = makeVoiceHarness();
    h.env.frameAllowsMic = false;
    h.env.permState = "prompt";
    h.env.micError = notAllowed();
    await h.toggleMicTest();
    await flush();
    expect(h.flags().frame).toBe(true);
    expect(h.flags().permission).toBe(false);
    expect(h.voiceBlocked()).toBe(true);
  });

  test("non-permission mic failure clears only on a successful retest", async () => {
    const h = makeVoiceHarness();
    h.env.permState = "granted";
    h.env.micError = Object.assign(new Error("no device"), { name: "NotFoundError" });
    await h.toggleMicTest();
    await flush();
    expect(h.flags()).toEqual({ frame: false, permission: false, refusal: false, speech: false, micFailure: true });
    await h.refreshMicDiagnostics(); // diagnostics alone must not clear it
    expect(h.voiceBlocked()).toBe(true);
    h.env.micError = null;
    await h.toggleMicTest();
    await flush();
    expect(h.voiceBlocked()).toBe(false);
    expect(h.elements.get("voiceBtn").innerHTML).toContain("Push to Talk");
  });
});

describe("refusal while permission stays prompt (behavioral)", () => {
  test("dismissed mic-test prompt keeps Win+H through the automatic refresh; grant recovers", async () => {
    const h = makeVoiceHarness(); // frame allows mic
    h.env.permState = "prompt"; // prompt dismissed, site not blocked
    h.env.micError = notAllowed();
    await h.toggleMicTest();
    await flush(); // automatic diagnostics refresh, still "prompt"
    expect(h.flags()).toEqual({ frame: false, permission: false, refusal: true, speech: false, micFailure: false });
    expect(h.voiceBlocked()).toBe(true);
    expect(h.elements.get("voiceBtn").innerHTML).toContain("Win+H");

    await h.refreshMicDiagnostics(); // unchanged prompt is not a recovery
    expect(h.voiceBlocked()).toBe(true);
    expect(h.elements.get("voiceBtn").innerHTML).toContain("Win+H");

    h.env.permState = "granted"; // confirmed permission recovery
    await h.refreshMicDiagnostics();
    expect(h.flags().refusal).toBe(false);
    expect(h.voiceBlocked()).toBe(false);
    expect(h.elements.get("voiceBtn").innerHTML).toContain("Push to Talk");
  });

  test("speech refusal at prompt survives prompt/unreadable refresh; successful retest clears it, speech block retained", async () => {
    const h = makeVoiceHarness();
    h.env.permState = "granted";
    await h.recordNotAllowedBlock("speech"); // independent speech-service block
    expect(h.flags().speech).toBe(true);

    h.env.permState = "prompt";
    await h.recordNotAllowedBlock("speech"); // refusal the snapshot cannot show
    await h.refreshMicDiagnostics(); // automatic refresh, still prompt
    expect(h.flags().refusal).toBe(true);
    expect(h.voiceBlocked()).toBe(true);
    expect(h.elements.get("voiceBtn").innerHTML).toContain("Win+H");

    h.env.permState = "unknown"; // unreadable result is not a recovery either
    await h.refreshMicDiagnostics();
    expect(h.flags().refusal).toBe(true);
    expect(h.voiceBlocked()).toBe(true);

    h.env.permState = "granted";
    h.env.micError = null;
    await h.toggleMicTest(); // successful retest clears refusal only
    await flush();
    expect(h.flags()).toEqual({ frame: false, permission: false, refusal: false, speech: true, micFailure: false });
    expect(h.voiceBlocked()).toBe(true);
    expect(h.elements.get("voiceBtn").innerHTML).toContain("Win+H");
  });

  test("mic-test refusal despite a grant is not cleared by an unchanged granted refresh", async () => {
    const h = makeVoiceHarness();
    h.env.permState = "granted";
    h.env.micError = notAllowed();
    await h.toggleMicTest();
    await flush(); // automatic refresh still reports granted
    expect(h.flags().refusal).toBe(true);
    expect(h.voiceBlocked()).toBe(true);
    expect(h.elements.get("voiceBtn").innerHTML).toContain("Win+H");

    h.env.micError = null;
    await h.toggleMicTest(); // only a successful retest recovers this one
    await flush();
    expect(h.voiceBlocked()).toBe(false);
    expect(h.elements.get("voiceBtn").innerHTML).toContain("Push to Talk");
  });
});

describe("swarm preview", () => {
  function preview(repo: string, spec: string) {
    const elements: Record<string, any> = { dispatchInput: { value: spec }, swarmRepoInput: { value: repo } };
    const $ = (id: string) => (elements[id] ??= { value: "", textContent: "", innerHTML: "", style: {} });
    const code = new (globalThis as any).Bun.Transpiler({ loader: "ts" })
      .transformSync(sliceBetween("function updateParserPreview", "const parsed = parseNatural(input") + "}");
    new Function("$", "consoleMode", "snap", "escapeHtml", "hasDestructiveVerb", "sanitizeSlug",
      "deriveRepoSlugFromSpec", `${code}; updateParserPreview();`)(
      $, "swarm", null, (s: string) => s, () => null, sanitizeSlug, deriveRepoSlugFromSpec);
    return { html: $("parserPreview").innerHTML as string, tmux: $("fbTmuxPreview").textContent as string };
  }

  test.each([["", "Build a markdown word counter"], ["My App!", "Add tests"], ["x".repeat(45), "Add tests"]])(
    "names the same plan file and task as dispatch for repo %p", (repo, spec) => {
      const slug = repo ? sanitizeSlug(repo) : deriveRepoSlugFromSpec(spec);
      const { html, tmux } = preview(repo, spec);
      const { init, taskId } = structuredSwarmCommands(slug, spec);
      expect(html).toContain(`~/code/${slug}.plan.json`);
      expect(tmux).toContain(init.slice(0, init.indexOf(" free 0")).replace(`'${taskId}'`, `"${taskId}"`));
    });
});
