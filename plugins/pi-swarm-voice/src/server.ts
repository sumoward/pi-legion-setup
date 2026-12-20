import { Server } from "@modelcontextprotocol/sdk/server/index.js";
import { StdioServerTransport } from "@modelcontextprotocol/sdk/server/stdio.js";
import {
  CallToolRequestSchema,
  ListResourcesRequestSchema,
  ListToolsRequestSchema,
  ReadResourceRequestSchema,
} from "@modelcontextprotocol/sdk/types.js";
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import * as crypto from "node:crypto";
import { RefreshCache } from "./refresh-cache.ts";
import { parseVoiceCommand } from "./voice.ts";
export { parseVoiceCommand, postAudioToTranscription } from "./voice.ts";

const APP_URI = "ui://pi-swarm-voice/app.html";
const RESOURCE_MIME = "text/html;profile=mcp-app";

export type TargetRole = "lead" | "worker1" | "worker2" | "shell" | "ops";
export type ConnectionMode = "local-wsl" | "ssh-tailscale";
export type DispatchStatus = "queued" | "sent" | "confirmed" | "sent_unconfirmed" | "failed";
export type PaneActivityStatus = "busy" | "idle" | "error" | "offline" | "unknown";

export interface ConnectionSettings {
  mode: ConnectionMode;
  wslDistro: string;
  wslUser: string;
  sshHost: string;
  tmuxSession: string;
  autoRefreshSec: number;
  defaultRepo: string;
  budgetCapUsd: number;
  ollamaUrl: string;
  freeMode: boolean;
  speakReplies: boolean;
}

export interface PaneSnapshot {
  role: TargetRole;
  label: string;
  roleHint: string;
  defaultModel: string;
  found: boolean;
  paneId: string;
  windowName: string;
  currentCommand: string;
  currentPath: string;
  active: boolean;
  content: string;
  capturedAt: string;
  lineCount: number;
  busyStatus: PaneActivityStatus;
  contextPct: number | null;
  contextLabel: string;
  parsedModel: string;
  parsedCostUsd: number | null;
  hasSpinner: boolean;
  hasError: boolean;
  errorSnippet: string;
  lastChangeAt: string;
  swarmAssignment: string;
  swarmBranch: string;
  swarmStatus: string;
  swarmCommit: string;
  swarmCostUsd: number;
}

export interface OllamaModelLoaded {
  name: string;
  sizeVramGb: number;
  sizeTotalGb: number;
  expiresAt: string;
}

export interface OllamaStatus {
  reachable: boolean;
  url: string;
  loaded: OllamaModelLoaded[];
  available: string[];
  error: string;
}

export interface SwarmWorkerState {
  model: string;
  branch: string;
  worktree: string;
  status: string;
  assignment: string;
  commit: string;
  cost: number;
  tokensIn?: number;
  cachedTokensIn?: number;
  tokensOut?: number;
  testsPassed: boolean | null;
  updatedAt: string;
}

export interface SwarmTaskState {
  id: string;
  version: number;
  purpose: string;
  repo: string;
  branch: string;
  branches: { worker1: string; worker2: string };
  worktrees: { worker1: string; worker2: string };
  checkpoint: string;
  mode: string;
  model: string;
  status: string;
  cost: number;
  budget: number;
  mergeApproved: boolean;
  mergeRecommendation: string;
  mergeCommands: string;
  isActive: boolean;
  workers: Record<string, SwarmWorkerState>;
  createdAt: string;
  updatedAt: string;
}

export interface DispatchEntry {
  id: string;
  createdAt: string;
  updatedAt: string;
  rawInput: string;
  target: TargetRole;
  task: string;
  model: string;
  status: DispatchStatus;
  confirmedDetail: string;
  error: string;
  fallbackPowershell: string;
  fallbackTmux: string;
  modeUsed: ConnectionMode;
  dispatchKind?: "single" | "swarm";
  swarmTaskId?: string;
}

interface PersistedState {
  version: number;
  settings: ConnectionSettings;
  dispatches: DispatchEntry[];
}

export interface ModelOption {
  id: string;
  label: string;
  tier: "keep" | "chain" | "cloud" | "local-heavy" | "local-fast";
  costHint: string;
  vramHint: string;
}

export const MODEL_OPTIONS: ModelOption[] = [
  {
    id: "keep",
    label: "Keep current pane model",
    tier: "keep",
    costHint: "No /model switch",
    vramHint: "Uses active pane setting",
  },
  {
    id: "fallback/builder",
    label: "Fallback Chain: Kimi K3.1 Pro -> Qwen 27B -> Qwen 9B",
    tier: "chain",
    costHint: "Cloud advisor -> free local fallback (30m cooldown)",
    vramHint: "Auto-degrades on 429/quota",
  },
  {
    id: "moonshot/kimi-k3.1-pro",
    label: "Kimi K3.1 Pro (Moonshot API)",
    tier: "cloud",
    costHint: "Paid cloud — best for lead/review gates",
    vramHint: "0 GB local VRAM",
  },
  {
    id: "ollama/qwen3.8:27b",
    label: "Qwen 27B (Windows Ollama — Heavy Local)",
    tier: "local-heavy",
    costHint: "Free local / offline",
    vramHint: "~11 GB VRAM + ~6 GB RAM (queue, don't parallel w/ 9B)",
  },
  {
    id: "ollama/qwen3.5:9b",
    label: "Qwen 9B (Windows Ollama — Fast Local)",
    tier: "local-fast",
    costHint: "Free local / token-poor mode",
    vramHint: "6.6 GB — fits 12 GB RTX 5070 Ti VRAM",
  },
  {
    id: "fallback/free",
    label: "Free Local Chain: Qwen 27B -> Qwen 9B",
    tier: "chain",
    costHint: "$0 — never spends cloud tokens",
    vramHint: "100% local Windows Ollama",
  },
];

const ROLE_META: Record<TargetRole, { label: string; roleHint: string; defaultModel: string }> = {
  lead: {
    label: "lead",
    roleHint: "Plan, delegate & review (write/edit disabled in Swarm Task Mode)",
    defaultModel: "fallback/builder",
  },
  worker1: {
    label: "worker1",
    roleHint: "Primary builder / executor (worktree wt1)",
    defaultModel: "ollama/qwen3.5:9b",
  },
  worker2: {
    label: "worker2",
    roleHint: "Reviewer & docs (worktree wt2; fallback/builder in hybrid, qwen3.5:9b in free)",
    defaultModel: "fallback/builder",
  },
  shell: {
    label: "shell",
    roleHint: "Tests, lint, git status & logs (bash)",
    defaultModel: "bash",
  },
  ops: {
    label: "ops",
    roleHint: "Live ops summary window (bash)",
    defaultModel: "bash",
  },
};

const ALL_ROLES: TargetRole[] = ["lead", "worker1", "worker2", "shell", "ops"];

function parseArgs(): { dataDir: string; htmlPath: string } {
  let dataDir = path.join(os.homedir(), ".gemini", "config", "plugins", "pi-swarm-voice", "data");
  let htmlPath = path.join(path.dirname(process.argv[1] || __filename), "app.html");

  for (let i = 2; i < process.argv.length; i++) {
    const arg = process.argv[i];
    if (arg.startsWith("--data-dir=")) {
      dataDir = arg.slice("--data-dir=".length);
    } else if (arg === "--data-dir" && process.argv[i + 1]) {
      dataDir = process.argv[++i];
    } else if (arg.startsWith("--html-path=")) {
      htmlPath = arg.slice("--html-path=".length);
    }
  }
  if (process.env.PI_SWARM_VOICE_HTML) {
    htmlPath = process.env.PI_SWARM_VOICE_HTML;
  }
  return { dataDir, htmlPath };
}

const { dataDir, htmlPath } = parseArgs();
const stateFile = path.join(dataDir, "state.json");
const snapshotCache = new RefreshCache<Awaited<ReturnType<typeof buildFullSnapshot>>>();

function defaultSettings(): ConnectionSettings {
  return {
    mode: "local-wsl",
    wslDistro: "Ubuntu",
    wslUser: "sumow",
    sshHost: "gaming",
    tmuxSession: "pi",
    autoRefreshSec: 60,
    defaultRepo: "~/code",
    budgetCapUsd: 0.5,
    ollamaUrl: "http://localhost:11434",
    freeMode: false,
    speakReplies: true,
  };
}

const STALE_DISPATCH_MS = 5 * 60 * 1000;

function reapStaleDispatches(state: PersistedState): boolean {
  const now = Date.now();
  let changed = false;
  for (const d of state.dispatches) {
    if (d.status === "queued" || d.status === "sent") {
      const age = now - new Date(d.createdAt).getTime();
      if (Number.isFinite(age) && age > STALE_DISPATCH_MS) {
        d.status = "failed";
        d.updatedAt = new Date().toISOString();
        d.error = `Reaped stale dispatch (>${Math.round(age / 60000)}m without confirmation).`;
        changed = true;
      }
    }
  }
  return changed;
}

function loadState(): PersistedState {
  try {
    if (fs.existsSync(stateFile)) {
      const raw = JSON.parse(fs.readFileSync(stateFile, "utf-8"));
      const st: PersistedState = {
        version: 1,
        settings: { ...defaultSettings(), ...(raw.settings || {}) },
        dispatches: Array.isArray(raw.dispatches) ? raw.dispatches.slice(0, 100) : [],
      };
      if (reapStaleDispatches(st)) {
        try {
          saveState(st);
        } catch {
          // ignore write error on read
        }
      }
      return st;
    }
  } catch {
    // fall through to defaults
  }
  return {
    version: 1,
    settings: defaultSettings(),
    dispatches: [],
  };
}

function saveState(state: PersistedState): void {
  fs.mkdirSync(dataDir, { recursive: true });
  const tmp = `${stateFile}.tmp`;
  fs.writeFileSync(tmp, JSON.stringify(state, null, 2), "utf-8");
  fs.renameSync(tmp, stateFile);
  snapshotCache.invalidate();
}

function cleanStr(v: unknown): string {
  return typeof v === "string" ? v.trim() : "";
}

function bashSingleQuote(s: string): string {
  return `'${s.replace(/'/g, "'\\''")}'`;
}

function psSingleQuote(s: string): string {
  return `'${s.replace(/'/g, "''")}'`;
}

function stripAnsi(input: string): string {
  // Remove ANSI CSI / OSC escape sequences while preserving newlines
  return input
    .replace(/\x1B\[[0-9;?]*[ -/]*[@-~]/g, "")
    .replace(/\x1B\][^\x07\x1B]*(?:\x07|\x1B\\)/g, "")
    .replace(/\r\n/g, "\n")
    .replace(/\r/g, "");
}

export function parseNaturalDispatch(
  rawInput: string,
  fallbackTarget: TargetRole = "lead"
): { target: TargetRole; task: string; matchedPrefix: boolean } {
  const r = parseVoiceCommand(rawInput, { fallbackTarget });
  return { target: r.target, task: r.task ?? "", matchedPrefix: r.matchedPrefix };
}

function buildManualFallbacks(
  settings: ConnectionSettings,
  target: TargetRole,
  task: string,
  model: string
): { fallbackTmux: string; fallbackPowershell: string } {
  const session = settings.tmuxSession || "pi";
  const distro = settings.wslDistro || "Ubuntu";
  const cmds: string[] = [];
  if (model && model !== "keep" && target !== "shell") {
    cmds.push(
      `tmux send-keys -t "${session}:wall" -l ${bashSingleQuote(`/model ${model}`)} && tmux send-keys -t "${session}:wall" Enter`
    );
  }
  const sendLine = `~/pi-swarm.sh send ${target} ${bashSingleQuote(task)}`;
  const rawTmux =
    model && model !== "keep" && target !== "shell"
      ? `~/pi-swarm.sh send ${target} ${bashSingleQuote(`/model ${model}`)} && sleep 0.4 && ${sendLine}`
      : sendLine;

  const psCmd =
    settings.mode === "ssh-tailscale"
      ? `ssh ${settings.wslUser}@${settings.sshHost} ${psSingleQuote(`bash -lc ${bashSingleQuote(rawTmux)}`)}`
      : `wsl -d ${distro} -e bash -lc ${psSingleQuote(rawTmux)}`;

  return {
    fallbackTmux: rawTmux,
    fallbackPowershell: psCmd,
  };
}

function buildWindowsTerminalCommand(settings: ConnectionSettings, layout: "wall" | "tabs"): string {
  const distro = settings.wslDistro || "Ubuntu";
  const session = settings.tmuxSession || "pi";

  if (layout === "wall") {
    return `wt.exe --title "Pi Swarm Wall" wsl.exe -d ${distro} -- bash -lc "tmux attach-session -t ${session} || ~/pi-swarm.sh start"`;
  }

  // Multi-tab Windows Terminal: wall + ops + dedicated role peek/shell tab
  const parts = [
    `wt.exe --title "Pi Swarm: Wall" wsl.exe -d ${distro} -- bash -lc "tmux attach-session -t ${session}:wall || ~/pi-swarm.sh start"`,
    `new-tab --title "Pi Swarm: Ops" wsl.exe -d ${distro} -- bash -lc "tmux attach-session -t ${session}:ops || ~/pi-swarm.sh status; exec bash -l"`,
    `new-tab --title "Pi Swarm: Shell" wsl.exe -d ${distro} -- bash -lc "cd ~/code 2>/dev/null; git status -sb 2>/dev/null; exec bash -l"`,
  ];
  return parts.join(" `; ");
}

interface ExecResult {
  ok: boolean;
  code: number;
  stdout: string;
  stderr: string;
  timedOut: boolean;
}

async function runHostCommand(
  cmd: string[],
  timeoutMs = 9000
): Promise<ExecResult> {
  try {
    const proc = Bun.spawn(cmd, {
      stdout: "pipe",
      stderr: "pipe",
    });

    let timedOut = false;
    const timer = setTimeout(() => {
      timedOut = true;
      try {
        proc.kill();
      } catch {
        // ignore
      }
    }, timeoutMs);

    const [stdout, stderr, code] = await Promise.all([
      new Response(proc.stdout).text(),
      new Response(proc.stderr).text(),
      proc.exited,
    ]);
    clearTimeout(timer);

    return {
      ok: !timedOut && code === 0,
      code,
      stdout,
      stderr,
      timedOut,
    };
  } catch (err) {
    return {
      ok: false,
      code: -1,
      stdout: "",
      stderr: err instanceof Error ? err.message : String(err),
      timedOut: false,
    };
  }
}

async function runRemoteBash(
  settings: ConnectionSettings,
  bashScript: string,
  timeoutMs = 9000
): Promise<ExecResult> {
  if (settings.mode === "ssh-tailscale") {
    const target = `${settings.wslUser || "sumow"}@${settings.sshHost || "legion"}`;
    const remoteCmd = `bash -lc ${bashSingleQuote(bashScript)}`;
    return runHostCommand(
      [
        "ssh",
        "-o",
        "ConnectTimeout=5",
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=accept-new",
        target,
        remoteCmd,
      ],
      timeoutMs
    );
  }

  const distro = settings.wslDistro || "Ubuntu";
  const args = ["wsl.exe", "-d", distro];
  if (settings.wslUser) {
    args.push("-u", settings.wslUser);
  }
  args.push("-e", "bash", "-lc", bashScript);
  return runHostCommand(args, timeoutMs);
}

async function fetchOllamaStatus(ollamaUrl: string): Promise<OllamaStatus> {
  const base = (ollamaUrl || "http://localhost:11434").replace(/\/+$/, "");
  const out: OllamaStatus = {
    reachable: false,
    url: base,
    loaded: [],
    available: [],
    error: "",
  };
  try {
    const ctrl = new AbortController();
    const t = setTimeout(() => ctrl.abort(), 2500);
    const [psRes, tagsRes] = await Promise.all([
      fetch(`${base}/api/ps`, { signal: ctrl.signal }).catch(() => null),
      fetch(`${base}/api/tags`, { signal: ctrl.signal }).catch(() => null),
    ]);
    clearTimeout(t);

    if (psRes && psRes.ok) {
      out.reachable = true;
      const psJson = (await psRes.json()) as {
        models?: Array<{
          name?: string;
          size_vram?: number;
          size?: number;
          expires_at?: string;
        }>;
      };
      out.loaded = (psJson.models || []).map((m) => ({
        name: m.name || "unknown",
        sizeVramGb: Math.round(((m.size_vram || 0) / 1073741824) * 10) / 10,
        sizeTotalGb: Math.round(((m.size || 0) / 1073741824) * 10) / 10,
        expiresAt: m.expires_at || "",
      }));
    }

    if (tagsRes && tagsRes.ok) {
      out.reachable = true;
      const tagsJson = (await tagsRes.json()) as { models?: Array<{ name?: string }> };
      out.available = (tagsJson.models || [])
        .map((m) => m.name || "")
        .filter(Boolean);
    }

    if (!out.reachable) {
      out.error = `Ollama unreachable at ${base}`;
    }
  } catch (err) {
    out.error = err instanceof Error ? err.message : String(err);
  }
  return out;
}

let cachedWinMoonshotKey: { checkedAt: number; present: boolean } | null = null;

export function hasMoonshotKey(): boolean {
  // Never read or expose the key value — only check presence
  if (process.env.MOONSHOT_API_KEY && process.env.MOONSHOT_API_KEY.trim().length > 0) {
    return true;
  }
  if (process.platform === "win32") {
    const now = Date.now();
    if (cachedWinMoonshotKey && now - cachedWinMoonshotKey.checkedAt < 60_000) {
      return cachedWinMoonshotKey.present;
    }
    try {
      const proc = Bun.spawnSync(["reg.exe", "query", "HKCU\\Environment", "/v", "MOONSHOT_API_KEY"], {
        stdout: "pipe",
        stderr: "ignore",
      });
      let present = false;
      if (proc.exitCode === 0) {
        const text = new TextDecoder().decode(proc.stdout);
        const match = text.match(/MOONSHOT_API_KEY\s+REG_(?:EXPAND_)?SZ\s+(.+)/);
        present = Boolean(match && match[1].trim().length > 0);
      }
      cachedWinMoonshotKey = { checkedAt: now, present };
      return present;
    } catch {
      // Non-fatal
    }
  }
  return false;
}

function bashResolveRolePaneFunc(): string {
  return `
resolve_role_pane() {
  local sess="$1"
  local role="$2"
  local pid=""
  # Dynamic discovery across all windows/panes using immutable @pi_role first,
  # then title, path, and command. Never assume pane_index == worker number.
  if [ "$role" = "ops" ]; then
    pid="$(tmux list-panes -s -t "$sess" -F "#{pane_id}|#{@pi_role}|#{window_name}|#{pane_title}" 2>/dev/null | awk -F'|' 'tolower($2) == "ops" || tolower($3) == "ops" || tolower($4) == "ops" {print $1; exit}')"
    if [ -n "$pid" ]; then echo "$pid"; return 0; fi
    return 1
  fi
  # 0. Immutable @pi_role pane option (immune to Pi OSC title rewrites & swapped pane order)
  pid="$(tmux list-panes -t "$sess:wall" -F "#{pane_id}|#{@pi_role}" 2>/dev/null | awk -F'|' -v r="$role" 'tolower($2) == r {print $1; exit}')"
  if [ -n "$pid" ]; then echo "$pid"; return 0; fi
  # 1. Exact pane_title match in wall window
  pid="$(tmux list-panes -t "$sess:wall" -F "#{pane_id}|#{pane_title}" 2>/dev/null | awk -F'|' -v r="$role" 'tolower($2) == r {print $1; exit}')"
  if [ -n "$pid" ]; then echo "$pid"; return 0; fi
  # 2. Match worker1 / worker2 by title OR pane_current_path (handles swapped pane order & Pi title rewrites)
  if [ "$role" = "worker1" ] || [ "$role" = "worker2" ]; then
    pid="$(tmux list-panes -t "$sess:wall" -F "#{pane_id}|#{pane_title}|#{pane_current_path}" 2>/dev/null | awk -F'|' -v r="$role" 'tolower($2) ~ r || tolower($3) ~ r {print $1; exit}')"
    if [ -n "$pid" ]; then echo "$pid"; return 0; fi
  fi
  # 3. Match shell in wall by title or bash/zsh/sh command
  if [ "$role" = "shell" ]; then
    pid="$(tmux list-panes -t "$sess:wall" -F "#{pane_id}|#{pane_title}|#{pane_current_command}" 2>/dev/null | awk -F'|' 'tolower($2) == "shell" || $3 == "bash" || $3 == "zsh" || $3 == "sh" {print $1; exit}')"
    if [ -n "$pid" ]; then echo "$pid"; return 0; fi
  fi
  # 4. Match lead in wall: pi pane that is NOT worker1, NOT worker2, and NOT shell
  if [ "$role" = "lead" ]; then
    pid="$(tmux list-panes -t "$sess:wall" -F "#{pane_id}|#{pane_title}|#{pane_current_path}|#{pane_current_command}" 2>/dev/null | awk -F'|' 'tolower($2) !~ /worker[12]/ && tolower($3) !~ /worker[12]/ && tolower($2) != "shell" && $4 != "bash" && $4 != "zsh" {print $1; exit}')"
    if [ -n "$pid" ]; then echo "$pid"; return 0; fi
  fi
  # 5. Exact window_name or pane_title match anywhere in session
  pid="$(tmux list-panes -s -t "$sess" -F "#{pane_id}|#{window_name}|#{pane_title}" 2>/dev/null | awk -F'|' -v r="$role" 'tolower($2) == r || tolower($3) == r {print $1; exit}')"
  if [ -n "$pid" ]; then echo "$pid"; return 0; fi
  return 1
}
`;
}

// Per-pane change & busy duration tracker (in-memory for current server process)
const paneChangeTracker = new Map<
  TargetRole,
  { hash: string; lastChangeAt: string; busySince: number | null }
>();

export function sanitizeSlug(raw: string, fallback = "swarm-job"): string {
  const cleaned = raw
    .toLowerCase()
    .replace(/[^a-z0-9._-]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 40)
    .replace(/-+$/, "");
  return cleaned || fallback;
}

export function deriveRepoSlugFromSpec(spec: string): string {
  const words = spec
    .toLowerCase()
    .replace(/[^a-z0-9\s]+/g, " ")
    .split(/\s+/)
    .filter(
      (w) =>
        w.length >= 3 &&
        ![
          "lead",
          "worker",
          "worker1",
          "worker2",
          "one",
          "two",
          "shell",
          "plan",
          "build",
          "create",
          "make",
          "write",
          "tiny",
          "small",
          "the",
          "and",
          "with",
          "for",
          "that",
          "this",
          "from",
          "into",
          "only",
          "python",
          "stdlib",
          "tests",
          "review",
          "diff",
          "readme",
        ].includes(w)
    )
    .slice(0, 3);
  const base = words.length > 0 ? `swarm-${words.join("-")}` : `swarm-${new Date().toISOString().slice(5, 10)}`;
  return sanitizeSlug(base);
}

export interface ParsedSwarmClauses {
  hasMultiRole: boolean;
  lead: string;
  worker1: string;
  worker2: string;
  shell: string;
}

export function parseSwarmClauses(spec: string): ParsedSwarmClauses {
  const result: ParsedSwarmClauses = {
    hasMultiRole: false,
    lead: "",
    worker1: "",
    worker2: "",
    shell: "",
  };
  const markerRe =
    /(?:^|[.\n;]\s*)(?:(?:to|hey|tell|ask)\s+)?(lead|leader|worker\s*1|worker\s*one|w1|worker\s*2|worker\s*two|w2|shell|bash)\s*[,:\-–]\s*/gi;
  const matches: Array<{ role: "lead" | "worker1" | "worker2" | "shell"; start: number; bodyStart: number }> = [];
  let m: RegExpExecArray | null;
  while ((m = markerRe.exec(spec)) !== null) {
    const rawRole = (m[1] || "").toLowerCase().replace(/\s+/g, "");
    let role: "lead" | "worker1" | "worker2" | "shell" = "lead";
    if (rawRole === "worker1" || rawRole === "workerone" || rawRole === "w1") role = "worker1";
    else if (rawRole === "worker2" || rawRole === "workertwo" || rawRole === "w2") role = "worker2";
    else if (rawRole === "shell" || rawRole === "bash") role = "shell";
    matches.push({ role, start: m.index, bodyStart: m.index + m[0].length });
  }
  const distinctRoles = new Set(matches.map((x) => x.role));
  const hasWorker = distinctRoles.has("worker1") || distinctRoles.has("worker2");
  if (distinctRoles.size >= 2 && hasWorker) {
    result.hasMultiRole = true;
    for (let i = 0; i < matches.length; i++) {
      const cur = matches[i];
      const next = matches[i + 1];
      const text = spec.slice(cur.bodyStart, next ? next.start : spec.length).trim().replace(/^[.\s;]+/, "");
      if (text) {
        result[cur.role] = result[cur.role] ? `${result[cur.role]} ${text}` : text;
      }
    }
  }
  return result;
}

function analyzePaneContent(
  role: TargetRole,
  found: boolean,
  content: string,
  currentCommand: string,
  capturedAt: string
): {
  busyStatus: PaneActivityStatus;
  contextPct: number | null;
  contextLabel: string;
  parsedModel: string;
  parsedCostUsd: number | null;
  hasSpinner: boolean;
  hasError: boolean;
  errorSnippet: string;
  lastChangeAt: string;
  busyDurationSec: number;
} {
  if (!found) {
    return {
      busyStatus: "offline",
      contextPct: null,
      contextLabel: "",
      parsedModel: "",
      parsedCostUsd: null,
      hasSpinner: false,
      hasError: false,
      errorSnippet: "",
      lastChangeAt: "",
      busyDurationSec: 0,
    };
  }

  const nowMs = new Date(capturedAt).getTime();
  const hash = crypto.createHash("sha256").update(content).digest("hex").slice(0, 16);
  const prev = paneChangeTracker.get(role);
  let lastChangeAt = capturedAt;
  if (prev) {
    lastChangeAt = prev.hash !== hash ? capturedAt : prev.lastChangeAt;
  }

  const lines = content.split("\n").filter((l) => l.trim().length > 0);
  const tailLines = lines.slice(-18);
  const tailText = tailLines.join("\n");
  const bottomFive = lines.slice(-6).join("\n");

  // Parse Pi context percentage e.g. "14.2%/262k" or "0.0%/262k (auto)"
  let contextPct: number | null = null;
  let contextLabel = "";
  const ctxMatches = [...tailText.matchAll(/(\d+(?:\.\d+)?)%\/(\d+(?:\.\d+)?[kKmM])/g)];
  if (ctxMatches.length > 0) {
    const last = ctxMatches[ctxMatches.length - 1];
    contextPct = Number(last[1]);
    contextLabel = `${last[1]}%/${last[2]}`;
  }

  // Parse Pi session cost e.g. "$0.035" or "$0.034816"
  let parsedCostUsd: number | null = null;
  const costMatches = [...tailText.matchAll(/\$(\d+\.\d{2,6})/g)];
  if (costMatches.length > 0) {
    parsedCostUsd = Number(costMatches[costMatches.length - 1][1]);
  }

  // Parse Pi active model hint from footer
  let parsedModel = "";
  const modelMatch = bottomFive.match(
    /(fallback\/(?:builder|free)|moonshot\/[a-z0-9._:-]+|ollama\/[a-z0-9._:-]+|kimi-[a-z0-9._-]+|qwen[0-9.]+:[0-9a-z]+)/i
  );
  if (modelMatch) parsedModel = modelMatch[1];

  // Spinner / active work indicators
  const hasSpinner =
    /[⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏]/.test(bottomFive) ||
    /\b(?:Working|Thinking|Streaming|esc to cancel|Running tool|Executing)\b/i.test(bottomFive);

  // Inference / transport error detection in recent lines
  let hasError = false;
  let errorSnippet = "";
  for (let i = tailLines.length - 1; i >= 0; i--) {
    const ln = tailLines[i].trim();
    if (
      /Retry failed|UND_ERR_BODY_TIMEOUT|Body Timeout|ECONNREFUSED|429\b|rate limit|quota exceeded|API error|^Error:/i.test(
        ln
      )
    ) {
      hasError = true;
      errorSnippet = ln.slice(0, 140);
      break;
    }
  }

  const changedRecently = prev ? prev.hash !== hash || nowMs - new Date(lastChangeAt).getTime() < 25000 : false;
  const isShellBusy =
    (role === "shell" || role === "ops") &&
    Boolean(currentCommand) &&
    !["bash", "zsh", "sh", "fish"].includes(currentCommand.toLowerCase());

  let busyStatus: PaneActivityStatus = "idle";
  if (hasSpinner || isShellBusy || (changedRecently && !hasError && prev !== undefined)) {
    busyStatus = "busy";
  } else if (hasError) {
    busyStatus = "error";
  }

  // Track busy duration (especially for lead-solo detection)
  let busySince = prev?.busySince ?? null;
  const consideredWorking = busyStatus === "busy" || (contextPct !== null && contextPct >= 2.0);
  if (consideredWorking) {
    if (busySince === null) busySince = nowMs;
  } else {
    busySince = null;
  }
  paneChangeTracker.set(role, { hash, lastChangeAt, busySince });
  const busyDurationSec = busySince !== null ? Math.max(0, Math.round((nowMs - busySince) / 1000)) : 0;

  return {
    busyStatus,
    contextPct,
    contextLabel,
    parsedModel,
    parsedCostUsd,
    hasSpinner,
    hasError,
    errorSnippet,
    lastChangeAt,
    busyDurationSec,
  };
}

function buildMergeCommands(taskId: string, repo: string, b1: string, b2: string): string {
  if (!repo) return "";
  const lines = [
    `# Recommended human-only interactive merge gate:`,
    `~/pi-swarm.sh approve-merge ${taskId}`,
    ``,
    `# Or inspect manually:`,
    `cd ${repo}`,
  ];
  if (b1) lines.push(`git log --oneline main..${b1} && git diff --stat main...${b1}`);
  if (b2) lines.push(`git log --oneline main..${b2} && git diff --stat main...${b2}`);
  lines.push("# Only after Brian approves:");
  if (b1) lines.push(`git checkout main && git merge --no-ff ${b1}`);
  if (b2) lines.push(`git merge --no-ff ${b2}`);
  return lines.join("\n");
}

export async function captureSwarmFromRemote(
  settings: ConnectionSettings,
  { includePaneContent = true, run = runRemoteBash } = {},
): Promise<{
  connected: boolean;
  sessionRunning: boolean;
  connectionError: string;
  panes: PaneSnapshot[];
  tasks: SwarmTaskState[];
  activeTaskId: string;
  leadSoloWarning: boolean;
  leadSoloDetail: string;
  worktrees: string[];
  capturedAt: string;
}> {
  const capturedAt = new Date().toISOString();
  const session = settings.tmuxSession || "pi";

  // Single fast bash script that gathers tmux panes (both `pi:wall` titled panes and `pi:<role>` windows),
  // captures last 200 lines of each role pane, reads .swarm/*.json + ACTIVE pointer, and lists git worktrees.
  const delim = "__PISWARM_DELIM_9F3A__";
  const script = `
set -u
SESSION=${bashSingleQuote(session)}
DELIM=${bashSingleQuote(delim)}
${bashResolveRolePaneFunc()}

if ! command -v tmux >/dev/null 2>&1; then
  echo "ERR:tmux not installed in WSL"
  exit 0
fi

if ! tmux has-session -t "$SESSION" 2>/dev/null; then
  echo "SESSION_RUNNING:0"
else
  echo "SESSION_RUNNING:1"
  # List all panes across all windows in the session
  tmux list-panes -s -t "$SESSION" -F "PANE_META|#{pane_id}|#{window_name}|#{pane_title}|#{pane_current_command}|#{pane_current_path}|#{pane_active}|#{@pi_role}" 2>/dev/null || true

  for role in lead worker1 worker2 shell ops; do
    pane_id="$(resolve_role_pane "$SESSION" "$role" || true)"
    if [ -n "$pane_id" ]; then
      echo "$DELIM:PANE_START:$role:$pane_id"
      ${includePaneContent ? 'tmux capture-pane -t "$pane_id" -p -S -200 2>/dev/null || true' : ":"}
      echo "$DELIM:PANE_END:$role"
    fi
  done
fi

echo "$DELIM:ACTIVE_TASK_START"
if [ -f "$HOME/code/.swarm/ACTIVE" ]; then
  cat "$HOME/code/.swarm/ACTIVE" 2>/dev/null || true
fi
echo ""
echo "$DELIM:ACTIVE_TASK_END"

echo "$DELIM:SWARM_STATES_START"
if [ -d "$HOME/code/.swarm" ]; then
  for f in "$HOME/code/.swarm"/*.json; do
    [ -f "$f" ] || continue
    echo "$DELIM:STATE_FILE:$f"
    cat "$f" 2>/dev/null || true
    echo ""
  done
fi
echo "$DELIM:SWARM_STATES_END"

echo "$DELIM:WORKTREES_START"
if [ -d "$HOME/code/.worktrees" ]; then
  find "$HOME/code/.worktrees" -maxdepth 2 -mindepth 2 -type d 2>/dev/null | sort || true
fi
echo "$DELIM:WORKTREES_END"
`;

  const res = await run(settings, script, 10000);
  const emptyPanes = (): PaneSnapshot[] =>
    ALL_ROLES.map((role) => ({
      role,
      label: ROLE_META[role].label,
      roleHint: ROLE_META[role].roleHint,
      defaultModel: ROLE_META[role].defaultModel,
      found: false,
      paneId: "",
      windowName: "",
      currentCommand: "",
      currentPath: "",
      active: false,
      content: "",
      capturedAt,
      lineCount: 0,
      busyStatus: "offline",
      contextPct: null,
      contextLabel: "",
      parsedModel: "",
      parsedCostUsd: null,
      hasSpinner: false,
      hasError: false,
      errorSnippet: "",
      lastChangeAt: "",
      swarmAssignment: "",
      swarmBranch: "",
      swarmStatus: "",
      swarmCommit: "",
      swarmCostUsd: 0,
    }));

  if (!res.ok) {
    const errText = res.timedOut
      ? `Connection timed out (${settings.mode === "ssh-tailscale" ? "SSH/Tailscale — check tailnet approval & host reachability" : "WSL2 Ubuntu"})`
      : (res.stderr || res.stdout || `Exit code ${res.code}`).trim();
    return {
      connected: false,
      sessionRunning: false,
      connectionError: errText,
      panes: emptyPanes(),
      tasks: [],
      activeTaskId: "",
      leadSoloWarning: false,
      leadSoloDetail: "",
      worktrees: [],
      capturedAt,
    };
  }

  const out = res.stdout;
  if (out.startsWith("ERR:")) {
    return {
      connected: true,
      sessionRunning: false,
      connectionError: out.slice(4).trim(),
      panes: emptyPanes(),
      tasks: [],
      activeTaskId: "",
      leadSoloWarning: false,
      leadSoloDetail: "",
      worktrees: [],
      capturedAt,
    };
  }

  const sessionRunning = out.includes("SESSION_RUNNING:1");
  const metaMap = new Map<
    string,
    { paneId: string; windowName: string; title: string; cmd: string; cwd: string; active: boolean }
  >();

  for (const line of out.split("\n")) {
    if (line.startsWith("PANE_META|")) {
      const parts = line.split("|");
      if (parts.length >= 7) {
        metaMap.set(parts[1], {
          paneId: parts[1],
          windowName: parts[2],
          title: parts[3],
          cmd: parts[4],
          cwd: parts[5],
          active: parts[6].trim() === "1",
        });
      }
    }
  }

  // Parse ACTIVE task pointer
  let activeTaskId = "";
  const actStart = out.indexOf(`${delim}:ACTIVE_TASK_START`);
  const actEnd = out.indexOf(`${delim}:ACTIVE_TASK_END`);
  if (actStart !== -1 && actEnd !== -1) {
    activeTaskId = out.slice(actStart + `${delim}:ACTIVE_TASK_START`.length, actEnd).trim();
  }

  // Parse .swarm/*.json files (supports v1 & v2 schema)
  const tasks: SwarmTaskState[] = [];
  const stStart = out.indexOf(`${delim}:SWARM_STATES_START`);
  const stEnd = out.indexOf(`${delim}:SWARM_STATES_END`);
  if (stStart !== -1 && stEnd !== -1) {
    const block = out.slice(stStart + `${delim}:SWARM_STATES_START`.length, stEnd);
    const chunks = block.split(`${delim}:STATE_FILE:`).slice(1);
    for (const chunk of chunks) {
      const nl = chunk.indexOf("\n");
      if (nl === -1) continue;
      const body = chunk.slice(nl + 1).trim();
      if (!body) continue;
      try {
        const parsed = JSON.parse(body);
        const id = String(parsed.id || "unknown");
        const repo = String(parsed.repo || "");
        const b1 = String(parsed.branches?.worker1 || parsed.branch || "");
        const b2 = String(parsed.branches?.worker2 || "");
        const wt1 = String(parsed.worktrees?.worker1 || "");
        const wt2 = String(parsed.worktrees?.worker2 || "");
        const rawWorkers = parsed.workers && typeof parsed.workers === "object" ? parsed.workers : {};
        const workers: Record<string, SwarmWorkerState> = {};
        for (const r of ["lead", "worker1", "worker2", "shell"]) {
          const w = rawWorkers[r] || {};
          workers[r] = {
            model: String(w.model || parsed.roles?.[r] || ""),
            branch: String(w.branch || (r === "worker1" ? b1 : r === "worker2" ? b2 : r === "lead" ? "main" : "")),
            worktree: String(w.worktree || w.cwd || (r === "worker1" ? wt1 : r === "worker2" ? wt2 : "")),
            status: String(w.status || (parsed.status === "done" ? "done" : "idle")),
            assignment: String(w.assignment || w.last_cmd || ""),
            commit: String(w.commit || ""),
            cost: Number(w.cost || 0),
            tokensIn: Number.isSafeInteger(w.tokensIn) ? w.tokensIn : undefined,
            cachedTokensIn: Number.isSafeInteger(w.cachedTokensIn) ? w.cachedTokensIn : undefined,
            tokensOut: Number.isSafeInteger(w.tokensOut) ? w.tokensOut : undefined,
            testsPassed: typeof w.tests_passed === "boolean" ? w.tests_passed : null,
            updatedAt: String(w.updated_at || parsed.updated_at || ""),
          };
        }
        tasks.push({
          id,
          version: Number(parsed.version || 1),
          purpose: String(parsed.purpose || ""),
          repo,
          branch: String(parsed.branch || b1),
          branches: { worker1: b1, worker2: b2 },
          worktrees: { worker1: wt1, worker2: wt2 },
          checkpoint: String(parsed.checkpoint || ""),
          mode: String(parsed.mode || (Number(parsed.budget) === 0 ? "free" : "hybrid")),
          model: String(parsed.model || ""),
          status: String(parsed.status || "unknown"),
          cost: Number(parsed.cost || 0),
          budget: Number(parsed.budget ?? 0.5),
          mergeApproved: Boolean(parsed.merge_approved),
          mergeRecommendation: String(parsed.merge_recommendation || ""),
          mergeCommands: buildMergeCommands(id, repo, b1, b2),
          isActive: activeTaskId ? id === activeTaskId : false,
          workers,
          createdAt: String(parsed.created_at || ""),
          updatedAt: String(parsed.updated_at || parsed.created_at || ""),
        });
      } catch {
        // skip malformed state file
      }
    }
  }

  // Sort tasks: active first, then newest updatedAt
  tasks.sort((a, b) => {
    if (a.isActive !== b.isActive) return a.isActive ? -1 : 1;
    return (b.updatedAt || "").localeCompare(a.updatedAt || "");
  });
  const activeTask = tasks.find((t) => t.isActive) || null;

  let leadBusySec = 0;
  const panes: PaneSnapshot[] = ALL_ROLES.map((role) => {
    const startTag = `${delim}:PANE_START:${role}:`;
    const endTag = `${delim}:PANE_END:${role}`;
    const startIdx = out.indexOf(startTag);
    const wInfo = activeTask?.workers?.[role];

    if (startIdx === -1) {
      return {
        role,
        label: ROLE_META[role].label,
        roleHint: ROLE_META[role].roleHint,
        defaultModel: ROLE_META[role].defaultModel,
        found: false,
        paneId: "",
        windowName: "",
        currentCommand: "",
        currentPath: "",
        active: false,
        content: "",
        capturedAt,
        lineCount: 0,
        busyStatus: "offline",
        contextPct: null,
        contextLabel: "",
        parsedModel: "",
        parsedCostUsd: null,
        hasSpinner: false,
        hasError: false,
        errorSnippet: "",
        lastChangeAt: "",
        swarmAssignment: wInfo?.assignment || "",
        swarmBranch: wInfo?.branch || "",
        swarmStatus: wInfo?.status || "",
        swarmCommit: wInfo?.commit || "",
        swarmCostUsd: wInfo?.cost || 0,
      };
    }

    const lineEnd = out.indexOf("\n", startIdx);
    const header = out.slice(startIdx + startTag.length, lineEnd === -1 ? undefined : lineEnd).trim();
    const paneId = header;
    const endIdx = out.indexOf(endTag, lineEnd === -1 ? startIdx : lineEnd);
    const rawContent =
      lineEnd !== -1 && endIdx !== -1 ? out.slice(lineEnd + 1, endIdx) : "";
    const cleaned = stripAnsi(rawContent).replace(/\n+$/, "");
    const meta = metaMap.get(paneId);
    const analysis = includePaneContent
      ? analyzePaneContent(role, true, cleaned, meta?.cmd || "", capturedAt)
      : {
          busyStatus: "unknown" as const, contextPct: null, contextLabel: "", parsedModel: "",
          parsedCostUsd: null, hasSpinner: false, hasError: false, errorSnippet: "",
          lastChangeAt: "", busyDurationSec: 0,
        };
    if (role === "lead") leadBusySec = analysis.busyDurationSec;

    return {
      role,
      label: ROLE_META[role].label,
      roleHint: ROLE_META[role].roleHint,
      defaultModel: ROLE_META[role].defaultModel,
      found: true,
      paneId,
      windowName: meta?.windowName || "wall",
      currentCommand: meta?.cmd || "",
      currentPath: meta?.cwd || "",
      active: meta?.active || false,
      content: cleaned,
      capturedAt,
      lineCount: cleaned ? cleaned.split("\n").length : 0,
      busyStatus: analysis.busyStatus,
      contextPct: analysis.contextPct,
      contextLabel: analysis.contextLabel,
      parsedModel: analysis.parsedModel,
      parsedCostUsd: analysis.parsedCostUsd,
      hasSpinner: analysis.hasSpinner,
      hasError: analysis.hasError,
      errorSnippet: analysis.errorSnippet,
      lastChangeAt: analysis.lastChangeAt,
      swarmAssignment: wInfo?.assignment || "",
      swarmBranch: wInfo?.branch || "",
      swarmStatus: wInfo?.status || "",
      swarmCommit: wInfo?.commit || "",
      swarmCostUsd: wInfo?.cost || 0,
    };
  });

  // Compute Lead-Solo Warning: lead is working/high context while BOTH worker1 and worker2 are 0% & idle
  const leadPane = panes.find((p) => p.role === "lead");
  const w1Pane = panes.find((p) => p.role === "worker1");
  const w2Pane = panes.find((p) => p.role === "worker2");
  const leadWorking =
    Boolean(leadPane?.found) &&
    (leadPane?.busyStatus === "busy" || (leadPane?.contextPct !== null && (leadPane?.contextPct ?? 0) >= 2.0));
  const w1IdleZero =
    !w1Pane?.found || (w1Pane.busyStatus !== "busy" && (w1Pane.contextPct === null || w1Pane.contextPct <= 0.1));
  const w2IdleZero =
    !w2Pane?.found || (w2Pane.busyStatus !== "busy" && (w2Pane.contextPct === null || w2Pane.contextPct <= 0.1));
  const activeTaskIsRunning =
    Boolean(activeTask) && !["done", "completed", "stopped"].includes((activeTask?.status || "").toLowerCase());
  const w1Delegated = activeTaskIsRunning && Boolean(activeTask?.workers?.worker1?.assignment);
  const w2Delegated = activeTaskIsRunning && Boolean(activeTask?.workers?.worker2?.assignment);
  const leadThresholdMet =
    leadBusySec >= 120 || (leadPane?.contextPct !== null && (leadPane?.contextPct ?? 0) >= 5.0);

  let leadSoloWarning = false;
  let leadSoloDetail = "";
  if (sessionRunning && leadWorking && w1IdleZero && w2IdleZero && !w1Delegated && !w2Delegated && leadThresholdMet) {
    leadSoloWarning = true;
    const ctxTxt = leadPane?.contextLabel || `${leadPane?.contextPct ?? 0}%`;
    const durTxt = leadBusySec >= 60 ? `${Math.round(leadBusySec / 60)}m` : `${leadBusySec}s`;
    leadSoloDetail = `Lead is active (${ctxTxt}, ${leadPane?.busyStatus}, ${durTxt}) while worker1 (${w1Pane?.contextLabel || "0.0%"}) and worker2 (${w2Pane?.contextLabel || "0.0%"}) are idle with no delegated work. Use Swarm Task mode or instruct lead to run ~/pi-swarm.sh delegate.`;
  }

  // Parse worktrees
  const worktrees: string[] = [];
  const wtStart = out.indexOf(`${delim}:WORKTREES_START`);
  const wtEnd = out.indexOf(`${delim}:WORKTREES_END`);
  if (wtStart !== -1 && wtEnd !== -1) {
    const block = out.slice(wtStart + `${delim}:WORKTREES_START`.length, wtEnd);
    for (const line of block.split("\n")) {
      const t = line.trim();
      if (t) worktrees.push(t);
    }
  }

  return {
    connected: true,
    sessionRunning,
    connectionError: "",
    panes,
    tasks,
    activeTaskId: activeTask?.id || "",
    leadSoloWarning,
    leadSoloDetail,
    worktrees,
    capturedAt,
  };
}

async function buildFullSnapshot(
  extra?: Record<string, unknown>,
  { includePaneContent = true, state = loadState() } = {},
) {
  const [remote, ollama] = await Promise.all([
    captureSwarmFromRemote(state.settings, { includePaneContent }),
    fetchOllamaStatus(state.settings.ollamaUrl),
  ]);

  const visibleModels = state.settings.freeMode
    ? MODEL_OPTIONS.filter((m) => m.tier !== "cloud" && m.id !== "fallback/builder")
    : MODEL_OPTIONS;

  return {
    capturedAt: remote.capturedAt,
    snapshotNote: includePaneContent
      ? "Point-in-time tmux pane snapshots (not a live terminal stream)."
      : "Metadata only; use Refresh Wall for pane output.",
    includePaneContent,
    settings: state.settings,
    connected: remote.connected,
    sessionRunning: remote.sessionRunning,
    connectionError: remote.connectionError,
    moonshotKeyConfigured: hasMoonshotKey(),
    ollama,
    panes: remote.panes,
    tasks: remote.tasks,
    activeTaskId: remote.activeTaskId,
    leadSoloWarning: remote.leadSoloWarning,
    leadSoloDetail: remote.leadSoloDetail,
    worktrees: remote.worktrees,
    dispatches: state.dispatches.slice(0, 50),
    modelOptions: visibleModels,
    wtWallCommand: buildWindowsTerminalCommand(state.settings, "wall"),
    wtTabsCommand: buildWindowsTerminalCommand(state.settings, "tabs"),
    ...(extra || {}),
  };
}

function refreshSnapshot(includePaneContent = true) {
  const state = loadState();
  const key = JSON.stringify([state.settings, includePaneContent]);
  return snapshotCache.read(key, () => buildFullSnapshot(undefined, { includePaneContent, state }));
}

export async function dispatchWithReceipt(
  settings: ConnectionSettings, target: TargetRole, task: string, model: string, run = runRemoteBash,
) {
  const session = settings.tmuxSession || "pi";
  const needsModelSwitch = model !== "keep" && target !== "shell";
  const verifyDelim = "__VERIFY_PANE_7E2C__";
  const dispatchScript = `
set -euo pipefail
SESSION=${bashSingleQuote(session)}
ROLE=${bashSingleQuote(target)}
TASK=${bashSingleQuote(task)}
MODEL=${bashSingleQuote(model)}
${bashResolveRolePaneFunc()}

if ! tmux has-session -t "$SESSION" 2>/dev/null; then
  echo "ERR_NO_SESSION:tmux session '$SESSION' is not running"
  exit 10
fi

PANE_ID="$(resolve_role_pane "$SESSION" "$ROLE" || true)"

if [ -z "$PANE_ID" ]; then
  echo "ERR_NO_PANE:Role pane '$ROLE' not found in tmux session '$SESSION'"
  exit 11
fi

BEFORE_HASH="$(tmux capture-pane -t "$PANE_ID" -p -S -60 2>/dev/null | sha256sum | awk '{print $1}')"

${
  needsModelSwitch
    ? `tmux send-keys -t "$PANE_ID" -l "/model $MODEL"
tmux send-keys -t "$PANE_ID" Enter
sleep 0.35`
    : ""
}

tmux send-keys -t "$PANE_ID" -l "$TASK"
tmux send-keys -t "$PANE_ID" Enter
echo "SENT_OK:$PANE_ID"

sleep 0.6
AFTER_CONTENT="$(tmux capture-pane -t "$PANE_ID" -p -S -60 2>/dev/null)" || exit 0
AFTER_HASH="$(printf '%s' "$AFTER_CONTENT" | sha256sum | awk '{print $1}')"
echo "HASH_BEFORE:$BEFORE_HASH"
echo "HASH_AFTER:$AFTER_HASH"
echo "${verifyDelim}"
printf '%s\n' "$AFTER_CONTENT" | tail -n 25
`;
  const res = await snapshotCache.mutate(() => run(settings, dispatchScript, 12000));
  return { res, verifyDelim };
}

function summarizeSnapshotText(snap: Awaited<ReturnType<typeof buildFullSnapshot>>): string {
  const lines: string[] = [];
  lines.push(
    `Pi Swarm Voice (${snap.settings.mode} | session '${snap.settings.tmuxSession}'): ${
      snap.connected ? (snap.sessionRunning ? "RUNNING" : "CONNECTED (tmux session stopped)") : "UNREACHABLE"
    }`
  );
  if (snap.connectionError) {
    lines.push(`Connection error: ${snap.connectionError}`);
  }
  if (snap.leadSoloWarning) {
    lines.push(`WARNING [LEAD SOLO - NOT SPREAD]: ${snap.leadSoloDetail}`);
  }
  const loadedStr = snap.ollama.loaded.length
    ? snap.ollama.loaded.map((m) => `${m.name} (${m.sizeVramGb}GB VRAM)`).join(", ")
    : "idle";
  lines.push(
    `Ollama (${snap.ollama.url}): ${snap.ollama.reachable ? `OK — loaded: ${loadedStr}` : snap.ollama.error}`
  );
  lines.push(`Moonshot API key in Windows env: ${snap.moonshotKeyConfigured ? "present" : "not set"}`);
  const foundPanes = snap.panes.filter((p) => p.found);
  if (foundPanes.length > 0) {
    lines.push(
      `Panes ${snap.includePaneContent ? "captured" : "listed"} (${foundPanes.length}/${snap.panes.length}): ${foundPanes
        .map(
          (p) =>
            `${p.role}(${p.paneId}:${p.busyStatus}${p.contextLabel ? ` ${p.contextLabel}` : ""})`
        )
        .join(", ")}`
    );
  }
  const activeTask = snap.tasks.find((t) => t.isActive) || snap.tasks[0];
  if (activeTask) {
    lines.push(
      `Active Swarm Job: ${activeTask.id} [${activeTask.status}] (${activeTask.mode}, $${activeTask.cost.toFixed(4)}/$${activeTask.budget.toFixed(2)}, merge_approved=${activeTask.mergeApproved})`
    );
  }
  lines.push(`Free Mode (local Qwen only): ${snap.settings.freeMode ? "ON (server-enforced)" : "OFF"}`);
  lines.push(`Dispatch log entries: ${snap.dispatches.length}`);
  lines.push(`Captured at: ${snap.capturedAt} (${snap.snapshotNote})`);
  return lines.join("\n");
}

const server = new Server(
  {
    name: "pi-swarm-voice",
    version: "1.0.0",
  },
  {
    capabilities: {
      tools: {},
      resources: {},
    },
  }
);

server.setRequestHandler(ListResourcesRequestSchema, async () => ({
  resources: [
    {
      uri: APP_URI,
      name: "Pi Swarm Voice Dashboard",
      description: "Interactive voice and control dashboard for Pi Legion WSL2 tmux swarm.",
      mimeType: RESOURCE_MIME,
      _meta: {
        ui: {
          prefersBorder: false,
        },
      },
    },
  ],
}));

server.setRequestHandler(ReadResourceRequestSchema, async (request) => {
  if (request.params.uri !== APP_URI) {
    throw new Error(`Unknown resource: ${request.params.uri}`);
  }
  const html = fs.readFileSync(htmlPath, "utf-8");
  return {
    contents: [
      {
        uri: APP_URI,
        mimeType: RESOURCE_MIME,
        text: html,
        _meta: {
          ui: {
            prefersBorder: false,
          },
        },
      },
    ],
  };
});

server.setRequestHandler(ListToolsRequestSchema, async () => ({
  tools: [
    {
      name: "open_swarm_dashboard",
      title: "Pi Swarm Voice",
      description:
        "Open the interactive Pi Swarm Voice dashboard (voice/Win+H/typed dispatch, natural window+task parser, Kimi->Qwen27->Qwen9 model routing, 4-pane terminal wall snapshots, confirmed-only dispatch log, mic diagnostics, and Windows Terminal launcher).",
      inputSchema: {
        type: "object",
        properties: {
          tab: {
            type: "string",
            enum: ["wall", "log", "settings", "mic"],
            description: "Optional initial section focus.",
          },
        },
      },
      _meta: {
        ui: {
          resourceUri: APP_URI,
          visibility: ["model", "app"],
        },
        "com.google.antigravity/ui": {
          entrypoints: [
            { type: "global", title: "Pi Swarm Voice" },
            { type: "aux_pane", title: "Pi Swarm Voice", hideFloatingComposer: true },
          ],
        },
      },
    },
    {
      name: "get_swarm_snapshot",
      title: "Refresh Pi Swarm Snapshot",
      description:
        "Capture point-in-time tmux pane snapshots for lead, worker1, worker2, and shell, plus Windows Ollama VRAM status, git worktrees, and dispatch log.",
      inputSchema: {
        type: "object",
        properties: {
          includePaneContent: { type: "boolean", description: "Capture pane history (default true)." },
        },
      },
      _meta: {
        ui: {
          visibility: ["model", "app"],
        },
      },
    },
    {
      name: "dispatch_task",
      title: "Dispatch Task to Pi Swarm",
      description:
        "Parse natural '<window>, <task>' or explicit target (lead/worker1/worker2/shell), optionally switch /model (Kimi->Qwen27->Qwen9 chain), send via WSL2 or SSH/Tailscale, verify by capturing the target pane, and log honest confirmed-only status with copy-paste PowerShell/tmux fallbacks.",
      inputSchema: {
        type: "object",
        required: ["input"],
        properties: {
          input: {
            type: "string",
            description:
              "Natural language command like 'worker one, run the tests' or task text when target is set explicitly.",
          },
          target: {
            type: "string",
            enum: ["auto", "lead", "worker1", "worker2", "shell"],
            description: "Target pane role, or 'auto' to parse from input prefix.",
          },
          model: {
            type: "string",
            description:
              "Optional model ID ('keep', 'fallback/builder', 'moonshot/kimi-k3.1-pro', 'ollama/qwen3.8:27b', 'ollama/qwen3.5:9b', 'fallback/free').",
          },
        },
      },
      _meta: {
        ui: {
          visibility: ["model", "app"],
        },
      },
    },
    {
      name: "dispatch_swarm_task",
      title: "Launch Multi-Pane Swarm Task",
      description:
        "Start a fresh orchestrated Swarm Task across lead, worker1, worker2, and shell WITHOUT killing tmux: runs pi-swarm.sh job-init (fresh git repo/worktrees/checkpoint/.swarm v2 JSON + in-place pane respawn), enforces Free Mode ($0 local Qwen) when active, and either fans out explicit role clauses (Option B) or sends a strict must-delegate prompt to lead. Never auto-merges or pushes.",
      inputSchema: {
        type: "object",
        required: ["spec"],
        properties: {
          spec: {
            type: "string",
            description:
              "Full task spec. If it names explicit clauses (e.g. 'Lead, plan... Worker one, build... Worker two, review... Shell, run tests'), Option B fans them out directly; otherwise hands off to lead with a must-delegate prompt.",
          },
          repoName: {
            type: "string",
            description:
              "Optional repo slug under ~/code/<repoName> (auto-derived if omitted). Leave untouched to avoid colliding with existing repos like git-summary-cli.",
          },
          mode: {
            type: "string",
            enum: ["free", "hybrid"],
            description: "Execution mode: 'free' ($0 local Qwen only) or 'hybrid' (Kimi advisor + Qwen workers). Server-enforced 'free' if Free Mode is ON.",
          },
          budgetCapUsd: {
            type: "number",
            description: "Budget cap in USD (forced to 0 in free mode; default 0.50 in hybrid).",
          },
          fanOut: {
            type: "string",
            enum: ["auto", "lead-only", "direct-clauses"],
            description: "Option B routing mode (default 'auto': direct fan-out if spec has explicit role clauses, else lead must-delegate).",
          },
        },
      },
      _meta: {
        ui: {
          visibility: ["model", "app"],
        },
      },
    },
    {
      name: "send_pane_control",
      title: "Control Pi Swarm Session or Pane",
      description:
        "Start the 'pi' tmux swarm session, start a New Project (wiping lead or all pane contexts to 0% in-place without killing tmux), send Ctrl-C to interrupt a pane, or stop the session.",
      inputSchema: {
        type: "object",
        required: ["action"],
        properties: {
          action: {
            type: "string",
            enum: ["start_swarm", "interrupt_pane", "kill_swarm", "new_project"],
          },
          target: {
            type: "string",
            enum: ["lead", "worker1", "worker2", "shell"],
            description: "Required when action is interrupt_pane.",
          },
          scope: {
            type: "string",
            enum: ["lead", "all"],
            description:
              "For new_project: 'lead' wipes only lead's context to 0%; 'all' (default) respawns lead, worker1, worker2, and shell cleanly at 0% context.",
          },
          projectName: {
            type: "string",
            description:
              "Optional project folder slug under ~/code/<projectName> for new_project. Omit to reset in defaultRepo (~/code).",
          },
        },
      },
      _meta: {
        ui: {
          visibility: ["model", "app"],
        },
      },
    },
    {
      name: "open_windows_terminal",
      title: "Open Pi Swarm in Windows Terminal",
      description:
        "Launch Windows Terminal (wt.exe) on the Legion attached to the WSL2 Ubuntu tmux 'pi' session (4-pane wall or multi-tab layout) and return the copy-paste PowerShell fallback.",
      inputSchema: {
        type: "object",
        properties: {
          layout: {
            type: "string",
            enum: ["wall", "tabs"],
            description: "'wall' attaches directly to the 4-pane wall; 'tabs' opens Wall + Ops + Shell tabs.",
          },
        },
      },
      _meta: {
        ui: {
          visibility: ["model", "app"],
        },
      },
    },
    {
      name: "update_settings",
      title: "Update Pi Swarm Connection Settings",
      description:
        "Save connection mode (local-wsl or ssh-tailscale), WSL distro/user, SSH host, tmux session name, auto-refresh interval, budget cap, and Ollama URL.",
      inputSchema: {
        type: "object",
        properties: {
          mode: { type: "string", enum: ["local-wsl", "ssh-tailscale"] },
          wslDistro: { type: "string" },
          wslUser: { type: "string" },
          sshHost: { type: "string" },
          tmuxSession: { type: "string" },
          autoRefreshSec: { type: "number" },
          defaultRepo: { type: "string" },
          budgetCapUsd: { type: "number" },
          ollamaUrl: { type: "string" },
          freeMode: { type: "boolean", description: "Server-enforced local Qwen only mode (blocks Kimi/cloud)." },
          speakReplies: { type: "boolean", description: "Speak short voice confirmation when status/dispatch is confirmed." },
        },
      },
      _meta: {
        ui: {
          visibility: ["model", "app"],
        },
      },
    },
    {
      name: "clear_dispatch_log",
      title: "Clear Dispatch Log",
      description: "Clear stored dispatch history entries in Pi Swarm Voice.",
      inputSchema: {
        type: "object",
        properties: {},
      },
      _meta: {
        ui: {
          visibility: ["app"],
        },
      },
    },
    {
      name: "poll_live_pane",
      title: "Poll Live Pane Output",
      description:
        "Fast single-pane tmux capture for Live Shells streaming without full Ollama/worktree overhead.",
      inputSchema: {
        type: "object",
        required: ["target"],
        properties: {
          target: { type: "string", enum: ["lead", "worker1", "worker2", "shell", "ops"] },
          lines: { type: "number", description: "History lines to capture (default 200)." },
        },
      },
      _meta: {
        ui: {
          visibility: ["app"],
        },
      },
    },
    {
      name: "send_live_keys",
      title: "Send Live Shell Input or Special Key",
      description:
        "Send interactive text or special keystrokes (Enter, C-c, C-d, Escape, Tab, Up, Down, C-l, y_enter, n_enter) to a live tmux pane and immediately return fresh output.",
      inputSchema: {
        type: "object",
        required: ["target"],
        properties: {
          target: { type: "string", enum: ["lead", "worker1", "worker2", "shell", "ops"] },
          text: { type: "string", description: "Literal text to type into the pane." },
          pressEnter: { type: "boolean", description: "Whether to press Enter after text (default true)." },
          specialKey: {
            type: "string",
            enum: ["Enter", "C-c", "C-d", "Escape", "Tab", "Up", "Down", "C-l", "y_enter", "n_enter"],
          },
          lines: { type: "number" },
        },
      },
      _meta: {
        ui: {
          visibility: ["app"],
        },
      },
    },
  ],
}));

server.setRequestHandler(CallToolRequestSchema, async (request) => {
  const { name, arguments: rawArgs } = request.params;
  const args = (rawArgs && typeof rawArgs === "object" ? rawArgs : {}) as Record<string, unknown>;

  if (name === "open_swarm_dashboard") {
    const initialTab = cleanStr(args.tab) || "wall";
    const snapshot = { ...await refreshSnapshot(), initialTab };
    return {
      content: [{ type: "text", text: summarizeSnapshotText(snapshot) }],
      structuredContent: snapshot,
    };
  }

  if (name === "get_swarm_snapshot") {
    const snapshot = await refreshSnapshot(args.includePaneContent !== false);
    return {
      content: [{ type: "text", text: summarizeSnapshotText(snapshot) }],
      structuredContent: snapshot,
    };
  }

  if (name === "dispatch_task") {
    const rawInput = cleanStr(args.input);
    if (!rawInput) {
      return {
        isError: true,
        content: [{ type: "text", text: "Error: dispatch input cannot be empty." }],
      };
    }

    const state = loadState();
    const explicitTarget = cleanStr(args.target);
    let target: TargetRole = "lead";
    let task = rawInput;

    if (
      explicitTarget === "lead" ||
      explicitTarget === "worker1" ||
      explicitTarget === "worker2" ||
      explicitTarget === "shell"
    ) {
      const parsed = parseNaturalDispatch(rawInput, explicitTarget);
      target = explicitTarget;
      task = parsed.matchedPrefix && parsed.target === explicitTarget ? parsed.task : rawInput;
    } else {
      const parsed = parseNaturalDispatch(rawInput, "lead");
      target = parsed.target;
      task = parsed.task;
    }

    let model = cleanStr(args.model) || "keep";
    // Server-enforced Free Mode: strip cloud/Kimi models, force local Qwen
    if (state.settings.freeMode && (model.startsWith("moonshot/") || model === "fallback/builder")) {
      model = "fallback/free";
    }
    const { fallbackTmux, fallbackPowershell } = buildManualFallbacks(
      state.settings,
      target,
      task,
      model
    );

    const now = new Date().toISOString();
    const entry: DispatchEntry = {
      id: `dsp-${crypto.randomUUID().slice(0, 8)}`,
      createdAt: now,
      updatedAt: now,
      rawInput,
      target,
      task,
      model,
      status: "queued",
      confirmedDetail: "",
      error: "",
      fallbackPowershell,
      fallbackTmux,
      modeUsed: state.settings.mode,
    };

    state.dispatches.unshift(entry);
    if (state.dispatches.length > 100) state.dispatches = state.dispatches.slice(0, 100);
    saveState(state);

    const { res, verifyDelim } = await dispatchWithReceipt(state.settings, target, task, model);
    entry.updatedAt = new Date().toISOString();

    if (!res.ok) {
      entry.status = "failed";
      entry.error = res.timedOut
        ? `Timed out waiting for ${state.settings.mode === "ssh-tailscale" ? "SSH/Tailscale" : "WSL2"} dispatch.`
        : (res.stderr || res.stdout || `Exit code ${res.code}`).trim();
    } else if (res.stdout.includes("SENT_OK:")) {
      const verifyIdx = res.stdout.indexOf(verifyDelim);
      const afterTail = verifyIdx !== -1 ? stripAnsi(res.stdout.slice(verifyIdx + verifyDelim.length)).trim() : "";
      const hashBeforeMatch = res.stdout.match(/HASH_BEFORE:([a-f0-9]+)/);
      const hashAfterMatch = res.stdout.match(/HASH_AFTER:([a-f0-9]+)/);
      const paneChanged =
        Boolean(hashBeforeMatch && hashAfterMatch && hashBeforeMatch[1] !== hashAfterMatch[1]);
      const snippet = task.slice(0, Math.min(24, task.length)).toLowerCase();
      const sawTextInPane = snippet.length > 0 && afterTail.toLowerCase().includes(snippet);

      if (sawTextInPane || paneChanged) {
        entry.status = "confirmed";
        entry.confirmedDetail = sawTextInPane
          ? `Verified in ${target} pane capture (${new Date().toLocaleTimeString()}).`
          : `Pane output changed after send-keys to ${target} (${new Date().toLocaleTimeString()}).`;
      } else {
        entry.status = "sent_unconfirmed";
        entry.confirmedDetail =
          "send-keys succeeded, but pane snapshot did not visibly change within 600ms. Refresh terminal wall to verify.";
      }
    } else {
      entry.status = "failed";
      entry.error = (res.stdout || res.stderr || "Unexpected dispatch response").trim();
    }

    saveState(state);
    const snapshot = await buildFullSnapshot({ lastDispatchId: entry.id });
    return {
      content: [
        {
          type: "text",
          text: `Dispatch ${entry.id} -> ${target} [${entry.status.toUpperCase()}]: ${
            entry.confirmedDetail || entry.error || entry.task
          }`,
        },
      ],
      structuredContent: snapshot,
    };
  }

  if (name === "dispatch_swarm_task") {
    const spec = cleanStr(args.spec);
    if (!spec) {
      return {
        isError: true,
        content: [{ type: "text", text: "Error: swarm task spec cannot be empty." }],
      };
    }

    const state = loadState();
    const rawRepo = cleanStr(args.repoName);
    const repoSlug = rawRepo ? sanitizeSlug(rawRepo) : deriveRepoSlugFromSpec(spec);
    const taskId = repoSlug;

    // Server-enforced Free Mode overrides any requested hybrid mode
    const reqMode = cleanStr(args.mode) === "free" ? "free" : cleanStr(args.mode) === "hybrid" ? "hybrid" : state.settings.freeMode ? "free" : "hybrid";
    const effectiveMode: "free" | "hybrid" = state.settings.freeMode ? "free" : reqMode;
    const rawBudget = typeof args.budgetCapUsd === "number" && Number.isFinite(args.budgetCapUsd)
      ? Math.max(0, Math.round(args.budgetCapUsd * 100) / 100)
      : state.settings.budgetCapUsd || 0.5;
    const effectiveBudget = effectiveMode === "free" ? 0 : rawBudget;

    const fanOutArg = cleanStr(args.fanOut);
    const fanOut: "auto" | "lead-only" | "direct-clauses" =
      fanOutArg === "lead-only" || fanOutArg === "direct-clauses" ? fanOutArg : "auto";
    const clauses = parseSwarmClauses(spec);
    const useDirectFanOut = fanOut === "direct-clauses" || (fanOut === "auto" && clauses.hasMultiRole);

    const distro = state.settings.wslDistro || "Ubuntu";
    const fallbackTmux = `~/pi-swarm.sh job-init "$HOME/code/${repoSlug}" ${bashSingleQuote(taskId)} ${effectiveMode} ${effectiveBudget} ${bashSingleQuote(spec)}`;
    const fallbackPowershell =
      state.settings.mode === "ssh-tailscale"
        ? `ssh ${state.settings.wslUser}@${state.settings.sshHost} ${psSingleQuote(`bash -lc ${bashSingleQuote(fallbackTmux)}`)}`
        : `wsl -d ${distro} -e bash -lc ${psSingleQuote(fallbackTmux)}`;

    const now = new Date().toISOString();
    const entry: DispatchEntry = {
      id: `swm-${crypto.randomUUID().slice(0, 8)}`,
      createdAt: now,
      updatedAt: now,
      rawInput: spec,
      target: "lead",
      task: `[SWARM:${taskId}|${effectiveMode}] ${spec}`,
      model: effectiveMode === "free" ? "fallback/free" : "fallback/builder",
      status: "queued",
      confirmedDetail: "",
      error: "",
      fallbackPowershell,
      fallbackTmux,
      modeUsed: state.settings.mode,
      dispatchKind: "swarm",
      swarmTaskId: taskId,
    };

    state.dispatches.unshift(entry);
    if (state.dispatches.length > 100) state.dispatches = state.dispatches.slice(0, 100);
    saveState(state);

    // Build kickoff prompts
    const leadKickoff = useDirectFanOut
      ? `Swarm job '${taskId}' initialized in ~/code/${repoSlug} (mode=${effectiveMode}, budget=$${effectiveBudget}). Read ~/code/.swarm/prompt-${taskId}-lead.txt first. Your role: ${clauses.lead || "Coordinate plan, verify worker1 & worker2 progress with ~/pi-swarm.sh peek, never implement worker files solo."} Worker clauses were dispatched directly; monitor them, verify shell tests pass, then run: ~/pi-swarm.sh job-done ${taskId} "<merge recommendation>". NEVER merge or push without Brian's approval.`
      : `Swarm job '${taskId}' initialized in ~/code/${repoSlug} (mode=${effectiveMode}, budget=$${effectiveBudget}). Read ~/code/.swarm/prompt-${taskId}-lead.txt immediately. You MUST NOT implement solo. Split the task below and delegate using ~/pi-swarm.sh delegate worker1 "<task>" ${taskId}, ~/pi-swarm.sh delegate worker2 "<task>" ${taskId}, and ~/pi-swarm.sh delegate shell "<test cmd>" ${taskId}. When verified, run ~/pi-swarm.sh job-done ${taskId} "<merge recommendation>". NEVER merge or push. SPEC: ${spec}`;

    const w1Kickoff = useDirectFanOut && clauses.worker1
      ? `Swarm job '${taskId}' (${effectiveMode}). Read ~/code/.swarm/prompt-${taskId}-worker1.txt. Work ONLY in your worktree branch and commit your changes (no merge/push). Task: ${clauses.worker1}`
      : "";
    const w2Kickoff = useDirectFanOut && clauses.worker2
      ? `Swarm job '${taskId}' (${effectiveMode}). Read ~/code/.swarm/prompt-${taskId}-worker2.txt. Work ONLY in your worktree branch (keep files disjoint from worker1) and commit your changes (no merge/push). Task: ${clauses.worker2}`
      : "";
    const shellKickoff = useDirectFanOut && clauses.shell
      ? `echo "[SWARM ${taskId}] Shell task ready: ${clauses.shell.replace(/"/g, "'")}"`
      : "";

    const swarmScript = `
set -euo pipefail
export PATH="$HOME/.npm-global/bin:$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin:$PATH"
REPO="$HOME/code/${repoSlug}"
TASK_ID=${bashSingleQuote(taskId)}
MODE=${bashSingleQuote(effectiveMode)}
BUDGET=${bashSingleQuote(String(effectiveBudget))}
SPEC=${bashSingleQuote(spec)}

~/pi-swarm.sh job-init "$REPO" "$TASK_ID" "$MODE" "$BUDGET" "$SPEC"
echo "JOB_INIT_OK:$TASK_ID"

# Allow respawned Pi TUI panes to initialize before sending kickoff prompts
sleep 3.0

~/pi-swarm.sh send lead ${bashSingleQuote(leadKickoff)}
echo "LEAD_SENT_OK"

${w1Kickoff ? `~/pi-swarm.sh delegate worker1 ${bashSingleQuote(w1Kickoff)} "$TASK_ID"\necho "W1_DELEGATED_OK"` : ""}
${w2Kickoff ? `~/pi-swarm.sh delegate worker2 ${bashSingleQuote(w2Kickoff)} "$TASK_ID"\necho "W2_DELEGATED_OK"` : ""}
${shellKickoff ? `~/pi-swarm.sh delegate shell ${bashSingleQuote(shellKickoff)} "$TASK_ID"\necho "SHELL_DELEGATED_OK"` : ""}
`;

    const res = await snapshotCache.mutate(() => runRemoteBash(state.settings, swarmScript, 30000));
    entry.updatedAt = new Date().toISOString();

    if (!res.ok) {
      entry.status = "failed";
      entry.error = res.timedOut
        ? "Timed out running pi-swarm.sh job-init (30s). Check tmux wall or run fallback command."
        : (res.stderr || res.stdout || `Exit code ${res.code}`).trim();
    } else if (res.stdout.includes("JOB_INIT_OK:") && res.stdout.includes("LEAD_SENT_OK")) {
      const delegatedRoles = ["lead"];
      if (res.stdout.includes("W1_DELEGATED_OK")) delegatedRoles.push("worker1");
      if (res.stdout.includes("W2_DELEGATED_OK")) delegatedRoles.push("worker2");
      if (res.stdout.includes("SHELL_DELEGATED_OK")) delegatedRoles.push("shell");
      entry.status = "confirmed";
      entry.confirmedDetail = `Swarm job '${taskId}' (${effectiveMode}, cap $${effectiveBudget.toFixed(2)}) initialized in ~/code/${repoSlug} and dispatched (${useDirectFanOut ? "direct fan-out" : "lead must-delegate"}) to: ${delegatedRoles.join(", ")}.`;
    } else {
      entry.status = "sent_unconfirmed";
      entry.confirmedDetail = (res.stdout || "job-init completed; refresh wall to verify.").trim().slice(-300);
    }

    saveState(state);
    const snapshot = await buildFullSnapshot({ lastDispatchId: entry.id, activeSwarmLaunched: taskId });
    return {
      content: [
        {
          type: "text",
          text: `Swarm Task ${taskId} [${entry.status.toUpperCase()}]: ${entry.confirmedDetail || entry.error}`,
        },
      ],
      structuredContent: snapshot,
    };
  }

  if (name === "send_pane_control") {
    const action = cleanStr(args.action);
    const target = cleanStr(args.target) as TargetRole;
    const state = loadState();
    const session = state.settings.tmuxSession || "pi";

    let script = "";
    let label = action;
    if (action === "start_swarm") {
      const repo = state.settings.defaultRepo || "~/code";
      script = `~/pi-swarm.sh start ${bashSingleQuote(repo)}`;
      label = "Started Pi Swarm session";
    } else if (action === "kill_swarm") {
      script = `~/pi-swarm.sh kill-all`;
      label = "Stopped Pi Swarm session";
    } else if (action === "interrupt_pane") {
      if (!ALL_ROLES.includes(target)) {
        return {
          isError: true,
          content: [{ type: "text", text: "Error: valid target role required for interrupt_pane." }],
        };
      }
      script = `
SESSION=${bashSingleQuote(session)}
ROLE=${bashSingleQuote(target)}
${bashResolveRolePaneFunc()}
PANE_ID="$(resolve_role_pane "$SESSION" "$ROLE" || true)"
if [ -z "$PANE_ID" ]; then
  echo "Pane $ROLE not found" >&2
  exit 1
fi
tmux send-keys -t "$PANE_ID" C-c
echo "Sent Ctrl-C to $ROLE ($PANE_ID)"
`;
      label = `Sent Ctrl-C to ${target}`;
    } else if (action === "new_project") {
      const scope = cleanStr(args.scope) === "lead" ? "lead" : "all";
      const rawProj = cleanStr(args.projectName);
      const projSlug = rawProj ? sanitizeSlug(rawProj, "") : "";
      const defaultRepo = state.settings.defaultRepo || "~/code";
      const targetDirExpr = projSlug ? `$HOME/code/${projSlug}` : defaultRepo;
      const projectLabel = projSlug || "fresh";
      const freeMode = state.settings.freeMode;
      const leadModel = freeMode ? "fallback/free" : "fallback/builder";
      const w1Model = "ollama/qwen3.5:9b";
      const w2Model = freeMode ? "fallback/free" : "fallback/builder";
      const budget = freeMode ? 0 : (state.settings.budgetCapUsd ?? 0.5);
      const modeStr = freeMode ? "free" : "hybrid";
      const freeEnv = freeMode ? "PI_FREE_MODE=1" : "";

      script = `
set -euo pipefail
export PATH="$HOME/.npm-global/bin:$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin:$PATH"
SESSION=${bashSingleQuote(session)}
SCOPE=${bashSingleQuote(scope)}
PROJECT_LABEL=${bashSingleQuote(projectLabel)}
TARGET_DIR=${projSlug ? `"$HOME/code/${projSlug}"` : `"${defaultRepo.replace(/^~/, "$HOME").replace(/"/g, "")}"`}
mkdir -p "$TARGET_DIR"

# Clear active swarm task pointer so old project metadata does not linger
rm -f "$HOME/code/.swarm/ACTIVE" 2>/dev/null || true

# Pull MOONSHOT_API_KEY into tmux session environment if hybrid mode (never printed or written to disk)
if [ ${bashSingleQuote(modeStr)} != "free" ] && [ -z "\${MOONSHOT_API_KEY:-}" ] && [ -x /mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe ]; then
  WIN_KEY="$(/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe -NoProfile -Command "[Environment]::GetEnvironmentVariable('MOONSHOT_API_KEY','User')" 2>/dev/null | tr -d '\\r\\n' || true)"
  if [ -n "$WIN_KEY" ]; then
    export MOONSHOT_API_KEY="$WIN_KEY"
    if tmux has-session -t "$SESSION" 2>/dev/null; then
      tmux set-environment -t "$SESSION" MOONSHOT_API_KEY "$WIN_KEY"
    fi
  fi
fi

if ! tmux has-session -t "$SESSION" 2>/dev/null; then
  ~/pi-swarm.sh start "$TARGET_DIR" "$PROJECT_LABEL"
  echo "NEW_PROJECT_STARTED:$TARGET_DIR"
  exit 0
fi

${bashResolveRolePaneFunc()}

respawn_role() {
  local role="$1"
  local model="$2"
  local role_upper="\${role^^}"
  local pid
  pid="$(resolve_role_pane "$SESSION" "$role" || true)"
  if [ -z "$pid" ]; then
    return 0
  fi
  if [ "$role" = "shell" ]; then
    tmux respawn-pane -k -t "$pid" -c "$TARGET_DIR" "bash -lc 'export PATH=\\"\$HOME/.npm-global/bin:\$PATH\\" PI_TASK_ID=\\"$PROJECT_LABEL\\" PI_ROLE=shell; echo \\"=== [SHELL] Fresh Project: $PROJECT_LABEL | Dir: $TARGET_DIR ===\\"; git status -sb 2>/dev/null || true; exec bash -l'"
  else
    tmux respawn-pane -k -t "$pid" -c "$TARGET_DIR" "bash -lc 'export PATH=\\"\$HOME/.npm-global/bin:\$PATH\\" PI_TASK_ID=\\"$PROJECT_LABEL\\" PI_ROLE=\\"$role\\" PI_BUDGET_CAP_USD=\\"${budget}\\" ${freeEnv}; echo \\"=== [$role_upper] Fresh 0% Context | Model: $model | Project: $PROJECT_LABEL ===\\"; exec pi --model \\"$model\\"'"
  fi
  tmux set-option -p -t "$pid" @pi_role "$role"
  tmux select-pane -t "$pid" -T "$role"
  echo "WIPED:$role:$pid"
}

respawn_role "lead" ${bashSingleQuote(leadModel)}
if [ "$SCOPE" = "all" ]; then
  respawn_role "worker1" ${bashSingleQuote(w1Model)}
  respawn_role "worker2" ${bashSingleQuote(w2Model)}
  respawn_role "shell" "bash"
fi

tmux set-option -t "$SESSION" status-left "#[fg=cyan][PI-SWARM:$PROJECT_LABEL] "
tmux set-option -t "$SESSION" status-right "#[fg=yellow]Mode:${modeStr} Cap:\\$${budget} | %H:%M "

# Allow fresh Pi TUI(s) to render 0% context banner before snapshot capture
sleep 1.6
echo "NEW_PROJECT_OK:$SCOPE:$TARGET_DIR"
`;
      label =
        scope === "lead"
          ? `Wiped Lead context to 0% (${projSlug ? `~/code/${projSlug}` : defaultRepo})`
          : `New Project ready — wiped all panes to 0% context (${projSlug ? `~/code/${projSlug}` : defaultRepo})`;
      paneChangeTracker.delete("lead");
      if (scope === "all") {
        paneChangeTracker.delete("worker1");
        paneChangeTracker.delete("worker2");
        paneChangeTracker.delete("shell");
      }
    } else {
      return {
        isError: true,
        content: [{ type: "text", text: `Unknown action: ${action}` }],
      };
    }

    const res = await snapshotCache.mutate(() => runRemoteBash(state.settings, script, 18000));
    const snapshot = await buildFullSnapshot({
      lastControlResult: {
        action,
        ok: res.ok,
        message: res.ok ? (res.stdout.trim() || label) : (res.stderr || res.stdout || "Action failed").trim(),
      },
    });
    return {
      content: [
        {
          type: "text",
          text: res.ok
            ? `${label}: ${res.stdout.trim() || "OK"}`
            : `${label} failed: ${(res.stderr || res.stdout).trim()}`,
        },
      ],
      structuredContent: snapshot,
    };
  }

  if (name === "open_windows_terminal") {
    const layout = cleanStr(args.layout) === "tabs" ? "tabs" : "wall";
    const state = loadState();
    const distro = state.settings.wslDistro || "Ubuntu";
    const session = state.settings.tmuxSession || "pi";
    const psCommand = buildWindowsTerminalCommand(state.settings, layout);

    let launched = false;
    let launchError = "";
    try {
      const wtArgs =
        layout === "wall"
          ? [
              "--title",
              "Pi Swarm Wall",
              "wsl.exe",
              "-d",
              distro,
              "--",
              "bash",
              "-lc",
              `tmux attach-session -t ${session} || ~/pi-swarm.sh start`,
            ]
          : [
              "--title",
              "Pi Swarm: Wall",
              "wsl.exe",
              "-d",
              distro,
              "--",
              "bash",
              "-lc",
              `tmux attach-session -t ${session}:wall || ~/pi-swarm.sh start`,
              ";",
              "new-tab",
              "--title",
              "Pi Swarm: Ops",
              "wsl.exe",
              "-d",
              distro,
              "--",
              "bash",
              "-lc",
              `tmux attach-session -t ${session}:ops || ~/pi-swarm.sh status; exec bash -l`,
              ";",
              "new-tab",
              "--title",
              "Pi Swarm: Shell",
              "wsl.exe",
              "-d",
              distro,
              "--",
              "bash",
              "-lc",
              `cd ~/code 2>/dev/null; git status -sb 2>/dev/null; exec bash -l`,
            ];

      const proc = Bun.spawn(["wt.exe", ...wtArgs], {
        stdout: "ignore",
        stderr: "ignore",
      });
      proc.unref();
      launched = true;
      snapshotCache.invalidate();
    } catch (err) {
      launchError = err instanceof Error ? err.message : String(err);
    }

    return {
      content: [
        {
          type: "text",
          text: launched
            ? `Launched Windows Terminal (${layout}). Fallback command:\n${psCommand}`
            : `Could not launch wt.exe (${launchError}). Copy-paste PowerShell:\n${psCommand}`,
        },
      ],
      structuredContent: {
        launched,
        layout,
        launchError,
        psCommand,
      },
    };
  }

  if (name === "update_settings") {
    const state = loadState();
    const s = state.settings;
    if (args.mode === "local-wsl" || args.mode === "ssh-tailscale") s.mode = args.mode;
    if (typeof args.wslDistro === "string" && args.wslDistro.trim()) s.wslDistro = args.wslDistro.trim();
    if (typeof args.wslUser === "string" && args.wslUser.trim()) s.wslUser = args.wslUser.trim();
    if (typeof args.sshHost === "string" && args.sshHost.trim()) s.sshHost = args.sshHost.trim();
    if (typeof args.tmuxSession === "string" && args.tmuxSession.trim()) s.tmuxSession = args.tmuxSession.trim();
    if (typeof args.autoRefreshSec === "number" && Number.isFinite(args.autoRefreshSec)) {
      s.autoRefreshSec = Math.max(0, Math.min(600, Math.round(args.autoRefreshSec)));
    }
    if (typeof args.defaultRepo === "string" && args.defaultRepo.trim()) s.defaultRepo = args.defaultRepo.trim();
    if (typeof args.budgetCapUsd === "number" && Number.isFinite(args.budgetCapUsd)) {
      s.budgetCapUsd = Math.max(0, Math.round(args.budgetCapUsd * 100) / 100);
    }
    if (typeof args.ollamaUrl === "string" && args.ollamaUrl.trim()) s.ollamaUrl = args.ollamaUrl.trim();
    if (typeof args.freeMode === "boolean") s.freeMode = args.freeMode;
    if (typeof args.speakReplies === "boolean") s.speakReplies = args.speakReplies;

    saveState(state);
    const savedAt = new Date().toISOString();
    const snapshot = await buildFullSnapshot({ settingsSavedAt: savedAt });
    return {
      content: [{ type: "text", text: `Saved Pi Swarm Voice settings (${s.mode}, session '${s.tmuxSession}').` }],
      structuredContent: snapshot,
    };
  }

  if (name === "clear_dispatch_log") {
    const state = loadState();
    state.dispatches = [];
    saveState(state);
    const snapshot = await buildFullSnapshot();
    return {
      content: [{ type: "text", text: "Cleared dispatch log." }],
      structuredContent: snapshot,
    };
  }

  if (name === "poll_live_pane") {
    const target = cleanStr(args.target) as TargetRole;
    if (!ALL_ROLES.includes(target)) {
      return { isError: true, content: [{ type: "text", text: "Invalid target role." }] };
    }
    const lines = Math.max(40, Math.min(500, Number(args.lines) || 200));
    const state = loadState();
    const session = state.settings.tmuxSession || "pi";
    const t0 = Date.now();
    const delim = "__LIVE_CAPTURE_4B9D__";
    const script = `
set -u
SESSION=${bashSingleQuote(session)}
ROLE=${bashSingleQuote(target)}
${bashResolveRolePaneFunc()}
if ! tmux has-session -t "$SESSION" 2>/dev/null; then
  echo "ERR:Session '$SESSION' is not running"
  exit 0
fi
PANE_ID="$(resolve_role_pane "$SESSION" "$ROLE" || true)"
if [ -z "$PANE_ID" ]; then
  echo "ERR:Pane '$ROLE' not found"
  exit 0
fi
META="$(tmux display-message -p -t "$PANE_ID" "#{pane_id}|#{window_name}|#{pane_current_command}|#{pane_current_path}|#{pane_active}" 2>/dev/null || true)"
echo "META:$META"
echo "${delim}"
tmux capture-pane -t "$PANE_ID" -p -S -${lines} 2>/dev/null || true
`;
    const res = await runRemoteBash(state.settings, script, 5000);
    const latencyMs = Date.now() - t0;
    const capturedAt = new Date().toISOString();

    if (!res.ok || res.stdout.startsWith("ERR:")) {
      const err = res.stdout.startsWith("ERR:")
        ? res.stdout.slice(4).trim()
        : (res.stderr || res.stdout || "Connection failed").trim();
      return {
        content: [{ type: "text", text: err }],
        structuredContent: {
          ok: false,
          role: target,
          error: err,
          latencyMs,
          capturedAt,
        },
      };
    }

    const metaMatch = res.stdout.match(/^META:([^\n]*)/m);
    const metaParts = (metaMatch?.[1] || "").split("|");
    const idx = res.stdout.indexOf(delim);
    const raw = idx !== -1 ? res.stdout.slice(idx + delim.length + 1) : "";
    const content = stripAnsi(raw).replace(/\n+$/, "");

    return {
      content: [{ type: "text", text: `Captured ${target} (${latencyMs}ms)` }],
      structuredContent: {
        ok: true,
        role: target,
        paneId: metaParts[0] || "",
        windowName: metaParts[1] || "",
        currentCommand: metaParts[2] || "",
        currentPath: metaParts[3] || "",
        active: metaParts[4]?.trim() === "1",
        content,
        lineCount: content ? content.split("\n").length : 0,
        latencyMs,
        capturedAt,
      },
    };
  }

  if (name === "send_live_keys") {
    const target = cleanStr(args.target) as TargetRole;
    if (!ALL_ROLES.includes(target)) {
      return { isError: true, content: [{ type: "text", text: "Invalid target role." }] };
    }
    const text = typeof args.text === "string" ? args.text : "";
    const pressEnter = args.pressEnter !== false;
    const specialKey = cleanStr(args.specialKey);
    const lines = Math.max(40, Math.min(500, Number(args.lines) || 200));
    const state = loadState();
    const session = state.settings.tmuxSession || "pi";
    const t0 = Date.now();
    const delim = "__LIVE_CAPTURE_4B9D__";

    let keyCmds = "";
    if (specialKey) {
      if (specialKey === "y_enter") {
        keyCmds = `tmux send-keys -t "$PANE_ID" -l "y"\ntmux send-keys -t "$PANE_ID" Enter`;
      } else if (specialKey === "n_enter") {
        keyCmds = `tmux send-keys -t "$PANE_ID" -l "n"\ntmux send-keys -t "$PANE_ID" Enter`;
      } else {
        keyCmds = `tmux send-keys -t "$PANE_ID" ${bashSingleQuote(specialKey)}`;
      }
    } else if (text.length > 0) {
      keyCmds = `tmux send-keys -t "$PANE_ID" -l ${bashSingleQuote(text)}${
        pressEnter ? `\ntmux send-keys -t "$PANE_ID" Enter` : ""
      }`;
    } else {
      keyCmds = `tmux send-keys -t "$PANE_ID" Enter`;
    }

    const script = `
set -euo pipefail
SESSION=${bashSingleQuote(session)}
ROLE=${bashSingleQuote(target)}
${bashResolveRolePaneFunc()}
PANE_ID="$(resolve_role_pane "$SESSION" "$ROLE" || true)"
if [ -z "$PANE_ID" ]; then
  echo "ERR:Pane '$ROLE' not found"
  exit 1
fi
${keyCmds}
sleep 0.18
META="$(tmux display-message -p -t "$PANE_ID" "#{pane_id}|#{window_name}|#{pane_current_command}|#{pane_current_path}|#{pane_active}" 2>/dev/null || true)"
echo "META:$META"
echo "${delim}"
tmux capture-pane -t "$PANE_ID" -p -S -${lines} 2>/dev/null || true
`;
    const res = await snapshotCache.mutate(() => runRemoteBash(state.settings, script, 6000));
    const latencyMs = Date.now() - t0;
    const capturedAt = new Date().toISOString();

    if (!res.ok) {
      return {
        isError: true,
        content: [{ type: "text", text: (res.stderr || res.stdout || "Send failed").trim() }],
      };
    }

    const metaMatch = res.stdout.match(/^META:([^\n]*)/m);
    const metaParts = (metaMatch?.[1] || "").split("|");
    const idx = res.stdout.indexOf(delim);
    const raw = idx !== -1 ? res.stdout.slice(idx + delim.length + 1) : "";
    const content = stripAnsi(raw).replace(/\n+$/, "");

    return {
      content: [{ type: "text", text: `Sent to ${target} (${latencyMs}ms)` }],
      structuredContent: {
        ok: true,
        role: target,
        paneId: metaParts[0] || "",
        windowName: metaParts[1] || "",
        currentCommand: metaParts[2] || "",
        currentPath: metaParts[3] || "",
        active: metaParts[4]?.trim() === "1",
        content,
        lineCount: content ? content.split("\n").length : 0,
        latencyMs,
        capturedAt,
      },
    };
  }

  throw new Error(`Unknown tool: ${name}`);
});

async function main() {
  const transport = new StdioServerTransport();
  await server.connect(transport);
}

if (import.meta.main) {
  main().catch((err) => {
    console.error("pi-swarm-voice server error:", err);
    process.exit(1);
  });
}
