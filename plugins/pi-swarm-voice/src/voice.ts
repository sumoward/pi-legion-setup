// Deterministic spoken-command parsing + local Whisper upload for Pi Swarm Voice.
// Parsed before any Pi/model call. No cloud: Whisper endpoint must be localhost.

export type VoiceTargetRole = "lead" | "worker1" | "worker2" | "worker3" | "shell" | "ops";

export interface VoiceCommandResult {
  kind: "dispatch" | "free-mode" | "stop" | "none";
  target: VoiceTargetRole;
  task: string | null;
  matchedPrefix: boolean;
  rawInput: string;
  currentFreeMode: boolean;
  freeMode: boolean | null;
}

const ROLE_ALIASES: Record<string, VoiceTargetRole> = {
  "worker 1": "worker1",
  "worker one": "worker1",
  worker1: "worker1",
  w1: "worker1",
  "worker 2": "worker2",
  "worker two": "worker2",
  worker2: "worker2",
  w2: "worker2",
  "worker 3": "worker3",
  "worker three": "worker3",
  worker3: "worker3",
  w3: "worker3",
  lead: "lead",
  leader: "lead",
  architect: "lead",
  main: "lead",
  shell: "shell",
  bash: "shell",
  terminal: "shell",
  ops: "ops",
};

// Longest aliases first so "worker one" wins over any shorter prefix.
const ROLE_PATTERN = Object.keys(ROLE_ALIASES)
  .sort((a, b) => b.length - a.length)
  .map((a) => a.replace(/ /g, "\\s+"))
  .join("|");

function normaliseRole(raw: string): VoiceTargetRole {
  return ROLE_ALIASES[raw.toLowerCase().replace(/\s+/g, " ").trim()];
}

export function parseVoiceCommand(
  rawInput: string,
  opts: { fallbackTarget?: VoiceTargetRole; currentFreeMode?: boolean } = {}
): VoiceCommandResult {
  const fallbackTarget = opts.fallbackTarget ?? "lead";
  const currentFreeMode = opts.currentFreeMode ?? false;
  const trimmed = rawInput.trim();
  const base = { rawInput, currentFreeMode, freeMode: null as boolean | null };
  if (!trimmed) {
    return { ...base, kind: "none", target: fallbackTarget, task: null, matchedPrefix: false };
  }

  // Pattern 1: free mode on/off (deterministic, blocks cloud when on)
  const free = trimmed.match(
    /^(?:turn\s+|switch\s+|set\s+)?free\s*mode\s*(on|off|enable|disable|enabled|disabled)?[.!]?$/i
  );
  if (free) {
    const word = (free[1] ?? "").toLowerCase();
    const freeMode = word === "" ? !currentFreeMode : ["on", "enable", "enabled"].includes(word);
    return { ...base, kind: "free-mode", target: fallbackTarget, task: null, matchedPrefix: true, freeMode };
  }

  // Pattern 2: stop
  if (/^(?:stop|cancel|halt)(?:\s+(?:dispatch|listening|recording))?[.!]?$/i.test(trimmed)) {
    return { ...base, kind: "stop", target: fallbackTarget, task: null, matchedPrefix: true };
  }

  // Pattern 3: send/pass/route/tell/ask [to] <role> [,|:] <task>
  const routed = trimmed.match(
    new RegExp(
      `^(?:send|pass|route|tell|ask)(?:\\s+to)?\\s+(${ROLE_PATTERN})\\s*[,:\\-–]?\\s+(.+)$`,
      "i"
    )
  );
  if (routed && routed[2].trim()) {
    return {
      ...base,
      kind: "dispatch",
      target: normaliseRole(routed[1]),
      task: routed[2].trim(),
      matchedPrefix: true,
    };
  }

  // Pattern 4: direct prefix "<role>[,|:] <task>" (also "to/hey <role> <task>")
  const direct = trimmed.match(
    new RegExp(`^(?:to\\s+|hey\\s+)?(${ROLE_PATTERN})\\s*[,:\\-–]?\\s+(.+)$`, "i")
  );
  if (direct && direct[2].trim()) {
    return {
      ...base,
      kind: "dispatch",
      target: normaliseRole(direct[1]),
      task: direct[2].trim(),
      matchedPrefix: true,
    };
  }

  return { ...base, kind: "dispatch", target: fallbackTarget, task: trimmed, matchedPrefix: false };
}

/** GPU Whisper first, then the CPU copy that runs beside Basalt. */
export const LOCAL_WHISPER_URLS = [8765, 8766].map((port) => `http://127.0.0.1:${port}/v1/audio/transcriptions`);

export async function postAudioToTranscription(
  audio: Blob,
  opts: {
    endpoint?: string;
    model?: string;
    filename?: string;
    fetchFn?: typeof fetch;
    basaltServing?: boolean;
  } = {}
): Promise<string> {
  if (opts.basaltServing) {
    throw new Error("Whisper disabled while Basalt Qwen4 is serving (VRAM guard; use Win+H or typing)");
  }
  const endpoints = opts.endpoint ? [opts.endpoint] : LOCAL_WHISPER_URLS;
  for (const { hostname } of endpoints.map((endpoint) => new URL(endpoint))) {
    if (!["127.0.0.1", "localhost", "::1"].includes(hostname)) {
      throw new Error(`Refusing non-localhost Whisper endpoint: ${hostname}`);
    }
  }
  const form = new FormData();
  form.append("file", audio, opts.filename ?? "audio.webm");
  form.append("model", opts.model ?? "large-v3-turbo");
  const doFetch = opts.fetchFn ?? fetch;
  const post = (endpoint: string) => doFetch(endpoint, { method: "POST", body: form });
  const res = await post(endpoints[0]!).catch((err) => {
    if (!endpoints[1]) throw err;
    return post(endpoints[1]);
  });
  if (!res.ok) throw new Error(`Whisper transcription failed: HTTP ${res.status}`);
  const data = (await res.json()) as { text?: unknown };
  if (typeof data.text !== "string") throw new Error("Whisper response missing text field");
  return data.text.trim();
}

/** Typing fallback: typed text always wins; Whisper failure never loses input. */
export async function transcribeOrTyping(
  audio: Blob | null,
  typed: string,
  opts: Parameters<typeof postAudioToTranscription>[1] = {}
): Promise<string> {
  if (typed.trim()) return typed.trim();
  if (!audio) return "";
  try {
    return await postAudioToTranscription(audio, opts);
  } catch {
    return "";
  }
}
