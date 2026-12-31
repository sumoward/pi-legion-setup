import {
  App,
  applyDocumentTheme,
  applyHostStyleVariables,
} from "@modelcontextprotocol/ext-apps";
import { preserveMetadataPreview } from "./metadata-preview.ts";
import { manualSendCommand } from "./backend.ts";
import { parseVoiceCommand, transcribeOrTyping } from "./voice.ts";
import { deriveRepoSlugFromSpec, sanitizeSlug } from "./slug.ts";

type TargetRole = "lead" | "worker1" | "worker2" | "worker3" | "shell" | "ops";
type ConnectionMode = "local-wsl" | "ssh-tailscale";
type PaneBackend = "herdr" | "tmux";
type DispatchStatus = "queued" | "sent" | "confirmed" | "sent_unconfirmed" | "failed";
type PaneActivityStatus = "busy" | "idle" | "error" | "offline" | "unknown";
type TabId = "wall" | "live" | "log" | "mic" | "settings";
type ConsoleMode = "single" | "swarm";

interface ConnectionSettings {
  mode: ConnectionMode;
  backend?: PaneBackend;
  herdrWorkspace?: string;
  wslDistro: string;
  wslUser: string;
  sshHost: string;
  tmuxSession: string;
  autoRefreshSec: number;
  defaultRepo: string;
  budgetCapUsd: number;
  basaltUrl?: string;
  ollamaUrl: string;
  whisperEnabled?: boolean;
  freeMode: boolean;
  speakReplies: boolean;
}

interface PaneSnapshot {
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
  previewAt?: string;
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

interface OllamaModelLoaded {
  name: string;
  sizeVramGb: number;
  sizeTotalGb: number;
  expiresAt: string;
}

interface OllamaStatus {
  reachable: boolean;
  url: string;
  loaded: OllamaModelLoaded[];
  available: string[];
  error: string;
}

interface SwarmWorkerState {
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

interface SwarmTaskState {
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

interface DispatchEntry {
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

interface ModelOption {
  id: string;
  label: string;
  tier: string;
  costHint: string;
  vramHint: string;
}

interface SwarmSnapshot {
  capturedAt: string;
  snapshotNote: string;
  includePaneContent?: boolean;
  settings: ConnectionSettings;
  connected: boolean;
  sessionRunning: boolean;
  activeBackend?: "herdr" | "tmux" | "offline";
  connectionError: string;
  moonshotKeyConfigured: boolean;
  basalt?: { reachable: boolean; url: string; models: string[]; qwen4Loaded: boolean; error: string };
  whisperPolicy?: { enabled: boolean; basaltServing: boolean; allowGpuWhisper: boolean; reason: string };
  ollama: OllamaStatus;
  panes: PaneSnapshot[];
  tasks: SwarmTaskState[];
  activeTaskId: string;
  leadSoloWarning: boolean;
  leadSoloDetail: string;
  worktrees: string[];
  dispatches: DispatchEntry[];
  modelOptions: ModelOption[];
  wtWallCommand: string;
  wtTabsCommand: string;
  initialTab?: string;
  settingsSavedAt?: string;
  lastDispatchId?: string;
}

const app = new App({ name: "Pi Swarm Voice", version: "2.0.0" }, {});

let snap: SwarmSnapshot | null = null;
let activeTab: TabId = "wall";
let consoleMode: ConsoleMode = "single";
let selectedTarget: "auto" | TargetRole = "auto";
let selectedModel = "keep";
let expandedRole: TargetRole | null = null;
let isBusy = false;
let pendingDestructiveConfirm = false;
let wallWideMode = false;
let consecutiveRefreshFailures = 0;
let consecutiveLiveFailures = 0;
let lastSpokenSoloWarning = false;
let lastStaleState = false;

// Live Shells tab state
let liveRole: TargetRole = "shell";
let liveStreaming = true;
let livePollMs = 1500;
let liveTimer: number | null = null;
let liveInFlight = false;
let liveCmdHistory: string[] = [];
let liveHistIdx = -1;

function speakConfirmation(text: string): void {
  if (!snap?.settings.speakReplies) return;
  try {
    if (!("speechSynthesis" in window)) return;
    window.speechSynthesis.cancel();
    const u = new SpeechSynthesisUtterance(text);
    u.lang = "en-IE";
    u.rate = 1.05;
    window.speechSynthesis.speak(u);
  } catch {
    // ignore if blocked in iframe
  }
}

// Auto-refresh timer
let refreshTimer: number | null = null;
let countdownTimer: number | null = null;
let nextRefreshAt = 0;

// Voice & Mic state. Each blocker is tracked separately so clearing one
// (e.g. a permission grant or a successful mic retest) never clears or
// latches another:
// - frame: confirmed iframe policy block (or a promptless refusal where the
//   policy is not queryable and permission was not denied);
// - permission: the Permissions API snapshot, recomputed on every
//   diagnostics check so denied -> granted restores Push to Talk;
// - refusal: a NotAllowed refusal the snapshot alone cannot represent, e.g.
//   the user dismissed the prompt and permission is still "prompt" (or the
//   state is unreadable). It is separate from the snapshot so the automatic
//   diagnostics refresh after a refusal cannot clear it on an unchanged
//   "prompt"/unreadable result and make the Win+H fallback disappear. It
//   clears only on a confirmed permission recovery (a later "granted" when
//   the refusal happened without a grant) or a successful mic retest;
// - speech service: Web Speech itself unavailable/refusing, independent of
//   microphone access, so a successful mic test must not clear it;
// - mic test failure: a non-permission getUserMedia failure (no device,
//   device busy, insecure context, ...), cleared only by a successful retest.
let voiceBlockedByFrame = false;
let voiceBlockedByPermission = false;
let voiceBlockedByRefusal = false;
// Whether a later "granted" snapshot counts as recovery from the refusal.
// False when the refusal happened despite an existing grant (mic test), so
// an unchanged "granted" refresh cannot clear it; only a retest can.
let refusalClearsOnGrant = false;
let voiceBlockedBySpeechService = false;
let voiceBlockedByMicTestFailure = false;
function voiceBlocked(): boolean {
  return voiceBlockedByFrame || voiceBlockedByPermission || voiceBlockedByRefusal || voiceBlockedBySpeechService || voiceBlockedByMicTestFailure;
}
let isListening = false;
let activeRecognition: any = null;
const SPEECH_LOCALES = ["en-IE", "en-GB", "en-US"];
let localeIndex = 0;

// Mic test meter state
let micStream: MediaStream | null = null;
let audioCtx: AudioContext | null = null;
let meterRaf: number | null = null;

function $(id: string): HTMLElement {
  return document.getElementById(id)!;
}

function escapeHtml(s: string): string {
  return s
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function showToast(msg: string, isError = false): void {
  const el = $("toast");
  el.textContent = msg;
  el.className = `toast visible${isError ? " error" : ""}`;
  window.clearTimeout((el as any)._t);
  (el as any)._t = window.setTimeout(() => {
    el.className = "toast";
  }, 3000);
}

function setVoiceFeedback(level: "info" | "ok" | "warn" | "err", msg: string): void {
  const el = document.getElementById("voiceFeedbackBanner");
  if (!el) return;
  const cls =
    level === "ok"
      ? "banner banner-ok"
      : level === "warn"
      ? "banner banner-warn"
      : level === "err"
      ? "banner banner-err"
      : "banner banner-info";
  el.className = cls;
  el.textContent = `${msg} (${new Date().toLocaleTimeString()})`;
}

async function copyText(text: string, label = "Copied"): Promise<void> {
  try {
    await navigator.clipboard.writeText(text);
    showToast(label);
  } catch {
    // Fallback textarea copy inside sandboxed iframe
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    try {
      document.execCommand("copy");
      showToast(label);
    } catch {
      showToast("Copy blocked — select and press Ctrl+C", true);
    }
    document.body.removeChild(ta);
  }
}

function formatAge(iso: string): string {
  if (!iso) return "never";
  const ms = Date.now() - new Date(iso).getTime();
  if (!Number.isFinite(ms) || ms < 0) return "just now";
  const sec = Math.floor(ms / 1000);
  if (sec < 5) return "just now";
  if (sec < 60) return `${sec}s ago`;
  const min = Math.floor(sec / 60);
  if (min < 60) return `${min}m ${sec % 60}s ago`;
  return new Date(iso).toLocaleTimeString();
}

function parseNatural(
  raw: string,
  override: "auto" | TargetRole
): { target: TargetRole; task: string; matchedPrefix: boolean } {
  const r = parseVoiceCommand(raw, {
    fallbackTarget: override === "auto" ? "lead" : override,
    currentFreeMode: snap?.settings.freeMode ?? false,
  });
  if (override !== "auto" && r.matchedPrefix && r.kind === "dispatch" && override !== r.target) {
    return { target: override, task: raw.trim(), matchedPrefix: false };
  }
  return { target: r.target, task: r.task ?? "", matchedPrefix: r.matchedPrefix };
}

function hasDestructiveVerb(text: string): string | null {
  const checks: Array<{ label: string; re: RegExp }> = [
    { label: "rm -rf / recursive delete", re: /\brm\s+-[a-z]*r[a-z]*f|\brm\s+-[a-z]*f[a-z]*r/i },
    { label: "git push", re: /\bgit\s+push\b/i },
    { label: "git reset --hard", re: /\bgit\s+reset\s+--hard\b/i },
    { label: "force merge / delete branch", re: /\bgit\s+branch\s+-D\b|\bauto-?merge\b/i },
    { label: "kill-all / drop table", re: /\bkill-all\b|\bdrop\s+table\b/i },
  ];
  for (const c of checks) {
    if (c.re.test(text)) return c.label;
  }
  return null;
}

function buildFallbackPreview(target: TargetRole, task: string, model: string): {
  tmux: string;
  ps: string;
} {
  const s = snap?.settings;
  const distro = s?.wslDistro || "Ubuntu";
  const user = s?.wslUser || "sumow";
  const host = s?.sshHost || "legion";
  const mode = s?.mode || "local-wsl";
  const backend = snap?.activeBackend === "tmux" ? "tmux" : s?.backend || "herdr";
  const paneId = snap?.panes.find((p) => p.role === target)?.paneId;
  const tmux = manualSendCommand(backend, target, task || "<task>", model, paneId);
  const ps =
    mode === "ssh-tailscale"
      ? `ssh ${user}@${host} 'bash -lc ${tmux.replace(/'/g, "''")}'`
      : `wsl -d ${distro} -e bash -lc '${tmux.replace(/'/g, "''")}'`;
  return { tmux, ps };
}

function getSnapshotAgeSec(): number {
  if (!snap?.capturedAt) return 9999;
  const ms = Date.now() - new Date(snap.capturedAt).getTime();
  return Number.isFinite(ms) ? Math.max(0, Math.floor(ms / 1000)) : 9999;
}

function isSnapshotStale(): boolean {
  if (!snap) return true;
  if (!snap.connected) return true;
  const threshold = Math.max(120, (snap.settings.autoRefreshSec || 60) * 2);
  return getSnapshotAgeSec() > threshold;
}

function setConsoleMode(mode: ConsoleMode): void {
  consoleMode = mode;
  $("modeSingleBtn").classList.toggle("active", mode === "single");
  $("modeSwarmBtn").classList.toggle("active", mode === "swarm");
  $("singleRolePills").style.display = mode === "single" ? "flex" : "none";
  $("swarmOptsRow").style.display = mode === "swarm" ? "flex" : "none";
  const modelWrap = $("modelSelect").closest(".console-controls") as HTMLElement | null;
  if (modelWrap) modelWrap.style.display = mode === "single" ? "flex" : "none";

  const ta = $("dispatchInput") as HTMLTextAreaElement;
  if (mode === "swarm") {
    ta.placeholder =
      'Swarm Task spec (Win+H or type): e.g. "Lead, plan a tiny stats CLI. Worker one, build Python stdlib CLI + tests. Worker two, review diff + README. Shell, run tests."';
    $("dispatchBtn").textContent = isBusy ? "Launching..." : "Launch Swarm Task";
  } else {
    ta.placeholder =
      'Speak, press Win+H, or type: "worker one, run pytest and summarize failures" (Ctrl+Enter to dispatch)';
    $("dispatchBtn").textContent = isBusy ? "Dispatching..." : "Dispatch";
  }
  updateParserPreview();
}

function updateParserPreview(): void {
  const input = ($("dispatchInput") as HTMLTextAreaElement).value;
  const preview = $("parserPreview");

  if (consoleMode === "swarm") {
    const typedRepo = (($("swarmRepoInput") as HTMLInputElement)?.value || "").trim();
    const repoSlug = typedRepo
      ? sanitizeSlug(typedRepo)
      : input.trim() ? deriveRepoSlugFromSpec(input.trim()) : "<auto-slug>";
    const taskSlug = typedRepo || input.trim() ? sanitizeSlug(repoSlug.slice(0, 31)) : repoSlug;

    if (!input.trim()) {
      preview.innerHTML = `<span class="muted">Initializes a local job in <code>~/code/${escapeHtml(repoSlug)}</code>. Write <code>~/code/${escapeHtml(repoSlug)}.plan.json</code> first; start planning from WSL.</span>`;
      $("destructiveGuard").style.display = "none";
      pendingDestructiveConfirm = false;
    } else {
      preview.innerHTML = `
        <span class="pill pill-role-lead">SWARM</span>
        <span class="badge badge-ok">LOCAL $0.00</span>
        <span class="muted">Initialize only &rarr; <code>~/code/${escapeHtml(repoSlug)}</code> with plan <code>~/code/${escapeHtml(repoSlug)}.plan.json</code></span>
        <span class="preview-task">${escapeHtml(input.slice(0, 140))}</span>
      `;
      const destructive = hasDestructiveVerb(input);
      if (destructive) {
        $("destructiveReason").textContent = destructive;
        $("destructiveGuard").style.display = "flex";
      } else {
        $("destructiveGuard").style.display = "none";
        pendingDestructiveConfirm = false;
      }
    }

    const s = snap?.settings;
    const distro = s?.wslDistro || "Ubuntu";
    const safeSpec = `'${(input.trim() || "<spec>").replace(/'/g, "'\\''")}'`;
    const tmux = `~/pi-swarm.sh job-init --plan "$HOME/code/${repoSlug}.plan.json" "$HOME/code/${repoSlug}" "${taskSlug}" free 0 ${safeSpec}`;
    const ps =
      s?.mode === "ssh-tailscale"
        ? `ssh ${s.wslUser}@${s.sshHost} 'bash -lc ${tmux.replace(/'/g, "''")}'`
        : `wsl -d ${distro} -e bash -lc '${tmux.replace(/'/g, "''")}'`;
    $("fbTmuxPreview").textContent = tmux;
    $("fbPsPreview").textContent = ps;
    return;
  }

  const parsed = parseNatural(input, selectedTarget);
  const destructive = hasDestructiveVerb(parsed.task);

  if (!input.trim()) {
    preview.innerHTML = `<span class="muted">Natural parser ready — say or type <code>worker one, run the tests</code> or <code>lead: review diff</code>.</span>`;
    $("destructiveGuard").style.display = "none";
    pendingDestructiveConfirm = false;
  } else {
    preview.innerHTML = `
      <span class="pill pill-role-${parsed.target}">${parsed.target}</span>
      <span class="muted">${parsed.matchedPrefix ? "parsed from prefix" : selectedTarget === "auto" ? "defaulting to lead" : "manual target"}</span>
      <span class="preview-task">${escapeHtml(parsed.task)}</span>
    `;
    if (destructive) {
      $("destructiveReason").textContent = destructive;
      $("destructiveGuard").style.display = "flex";
    } else {
      $("destructiveGuard").style.display = "none";
      pendingDestructiveConfirm = false;
    }
  }

  const fb = buildFallbackPreview(parsed.target, parsed.task, selectedModel);
  $("fbTmuxPreview").textContent = fb.tmux;
  $("fbPsPreview").textContent = fb.ps;
}

function updateModelHint(): void {
  const opt = snap?.modelOptions.find((m) => m.id === selectedModel);
  $("modelHint").textContent = opt
    ? `${opt.costHint} · ${opt.vramHint}`
    : "Select model routing or keep active pane model";
}

function switchTab(tab: TabId): void {
  activeTab = tab;
  document.querySelectorAll<HTMLButtonElement>(".tab-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.tab === tab);
  });
  (["wall", "live", "log", "mic", "settings"] as TabId[]).forEach((t) => {
    const sec = $(`tab-${t}`);
    sec.style.display = t === tab ? "block" : "none";
  });
  if (tab === "mic") {
    void refreshMicDiagnostics();
  }
  if (tab === "live") {
    startLivePolling();
    void pollLiveOnce();
    ($("liveShellInput") as HTMLInputElement).focus();
  } else {
    stopLivePolling();
  }
}

function stopLivePolling(): void {
  if (liveTimer) {
    window.clearInterval(liveTimer);
    liveTimer = null;
  }
}

function startLivePolling(): void {
  stopLivePolling();
  updateLiveControlsUI();
  if (!liveStreaming || activeTab !== "live") return;
  const backoffMult = Math.min(8, Math.pow(2, consecutiveLiveFailures));
  const effectiveMs = Math.min(15000, livePollMs * backoffMult);
  liveTimer = window.setInterval(() => {
    if (activeTab === "live" && liveStreaming && !liveInFlight && !isBusy) {
      void pollLiveOnce();
    }
  }, effectiveMs);
}

function updateLiveControlsUI(): void {
  const toggleBtn = $("liveStreamToggleBtn");
  if (isBusy && liveStreaming) {
    toggleBtn.textContent = "Paused (dispatch)";
    toggleBtn.className = "btn";
  } else {
    toggleBtn.textContent = liveStreaming ? "● LIVE" : "Paused";
    toggleBtn.className = liveStreaming ? "btn btn-live-on" : "btn";
  }
  $("livePromptLabel").textContent = `${liveRole} >`;
  document.querySelectorAll<HTMLButtonElement>(".live-role-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.liveRole === liveRole);
  });
}

function applyLiveCapture(sc: any): void {
  const term = $("liveShellTerm");
  const wasNearBottom = term.scrollHeight - term.scrollTop - term.clientHeight < 48;
  if (sc?.ok) {
    if (consecutiveLiveFailures > 0) {
      consecutiveLiveFailures = 0;
      startLivePolling();
    }
    term.textContent = sc.content || "(pane is empty)";
    $("liveMetaLine").textContent = `${sc.role} (${sc.paneId || "?"}) · ${sc.currentCommand || "idle"} · ${sc.currentPath || ""} · ${sc.latencyMs}ms · captured ${formatAge(sc.capturedAt)}`;
    if (wasNearBottom) {
      term.scrollTop = term.scrollHeight;
    }
  } else {
    consecutiveLiveFailures = Math.min(4, consecutiveLiveFailures + 1);
    startLivePolling();
    term.textContent = sc?.error || "Pane unavailable.";
    $("liveMetaLine").textContent = `${liveRole} · offline (${sc?.latencyMs ?? 0}ms) · backoff x${Math.min(8, Math.pow(2, consecutiveLiveFailures))}`;
  }
}

async function pollLiveOnce(): Promise<void> {
  if (liveInFlight || isBusy) return;
  liveInFlight = true;
  try {
    const res = await app.callServerTool({
      name: "poll_live_pane",
      arguments: { target: liveRole, lines: 220 },
    });
    if (res.structuredContent) {
      applyLiveCapture(res.structuredContent);
    }
  } catch (err) {
    consecutiveLiveFailures = Math.min(4, consecutiveLiveFailures + 1);
    startLivePolling();
    $("liveMetaLine").textContent = `Poll error (backoff x${Math.min(8, Math.pow(2, consecutiveLiveFailures))}): ${err instanceof Error ? err.message : String(err)}`;
  } finally {
    liveInFlight = false;
  }
}

async function sendLiveInput(opts: { text?: string; specialKey?: string; pressEnter?: boolean }): Promise<void> {
  try {
    const res = await app.callServerTool({
      name: "send_live_keys",
      arguments: {
        target: liveRole,
        text: opts.text,
        specialKey: opts.specialKey,
        pressEnter: opts.pressEnter,
        lines: 220,
      },
    });
    if (res.structuredContent) {
      applyLiveCapture(res.structuredContent);
      const term = $("liveShellTerm");
      term.scrollTop = term.scrollHeight;
    }
  } catch (err) {
    showToast(`Live send failed: ${err instanceof Error ? err.message : String(err)}`, true);
  }
}

function updateStaleOverlayLive(): void {
  if (!snap) return;
  const stale = isSnapshotStale();
  const ageTxt = formatAge(snap.capturedAt);
  $("captureAgeBadge").textContent = stale
    ? `STALE SNAPSHOT · ${ageTxt} (click Refresh Wall — busy states suppressed)`
    : `Snapshot · ${ageTxt} (not live stream)`;
  const staleBanner = $("staleCaptureBanner");
  if (stale) {
    staleBanner.style.display = "flex";
    $("staleCaptureText").textContent = !snap.connected
      ? `Disconnected (${snap.connectionError || "host unreachable"}) · last capture ${ageTxt}. Busy indicators are suppressed.`
      : `Last capture was ${ageTxt}. Pane status may be outdated — busy indicators suppressed until refreshed.`;
  } else {
    staleBanner.style.display = "none";
  }
  if (stale !== lastStaleState) {
    lastStaleState = stale;
    renderWallCards();
  }
}

function scheduleAutoRefresh(): void {
  if (refreshTimer) window.clearInterval(refreshTimer);
  if (countdownTimer) window.clearInterval(countdownTimer);
  refreshTimer = null;
  countdownTimer = null;

  const baseSec = snap?.settings.autoRefreshSec ?? 60;
  const sel = $("autoRefreshSelect") as HTMLSelectElement;
  if (sel) sel.value = String(baseSec);

  const tick = () => {
    updateStaleOverlayLive();
    if (baseSec <= 0) {
      $("refreshCountdown").textContent = "Auto-refresh off";
      return;
    }
    const rem = Math.max(0, Math.ceil((nextRefreshAt - Date.now()) / 1000));
    const backoffNote =
      consecutiveRefreshFailures > 0 ? ` (backoff after ${consecutiveRefreshFailures} fail)` : "";
    $("refreshCountdown").textContent = isBusy
      ? "Paused during dispatch"
      : `Next snapshot in ${rem}s${backoffNote}`;
  };

  if (baseSec <= 0) {
    tick();
    countdownTimer = window.setInterval(tick, 1000);
    return;
  }

  const effectiveSec = Math.min(180, baseSec * Math.pow(2, Math.min(3, consecutiveRefreshFailures)));
  nextRefreshAt = Date.now() + effectiveSec * 1000;
  tick();
  countdownTimer = window.setInterval(tick, 1000);
  refreshTimer = window.setInterval(() => {
    if (!isBusy) {
      void callRefreshSnapshot(true);
    }
    const nextSec = Math.min(180, baseSec * Math.pow(2, Math.min(3, consecutiveRefreshFailures)));
    nextRefreshAt = Date.now() + nextSec * 1000;
  }, effectiveSec * 1000);
}

function renderWallCards(): void {
  if (!snap) return;
  const stale = isSnapshotStale();
  const ageTxt = formatAge(snap.capturedAt);
  const panesToRender = snap.sessionRunning
    ? snap.panes.filter((p) => p.found)
    : snap.panes.filter((p) => p.role !== "ops");

  const wallGrid = $("wallGrid");
  wallGrid.className = `wall-grid${wallWideMode ? " wall-wide" : ""}`;
  wallGrid.innerHTML = panesToRender
    .map((p) => {
      // NEVER show false BUSY on stale capture — replace with STALE badge!
      const effectiveStatus = !p.found
        ? "offline"
        : stale
          ? "stale"
          : p.busyStatus || "idle";

      const cardCls =
        effectiveStatus === "stale"
          ? "pane-stale"
          : effectiveStatus === "error"
            ? "pane-error"
            : effectiveStatus === "busy"
              ? "pane-busy"
              : p.found
                ? p.active
                  ? "pane-active"
                  : "pane-ok"
                : "pane-missing";

      const stateBadge =
        effectiveStatus === "stale"
          ? `<span class="badge badge-stale">STALE (${escapeHtml(ageTxt)})</span>`
          : effectiveStatus === "busy"
            ? `<span class="badge badge-busy">${p.hasSpinner ? "&#9679; BUSY" : "BUSY"}</span>`
            : effectiveStatus === "error"
              ? `<span class="badge badge-err">ERROR</span>`
              : effectiveStatus === "idle"
                ? `<span class="badge badge-idle">IDLE</span>`
                : `<span class="badge badge-neutral">${effectiveStatus === "unknown" ? "NOT CAPTURED" : "OFFLINE"}</span>`;

      const ctxBadge = p.contextLabel
        ? `<span class="badge badge-ctx" title="Context window usage">${escapeHtml(p.contextLabel)}</span>`
        : "";
      const costBadge =
        p.parsedCostUsd !== null
          ? `<span class="badge badge-neutral">$${p.parsedCostUsd.toFixed(3)}</span>`
          : p.swarmCostUsd > 0
            ? `<span class="badge badge-neutral">$${p.swarmCostUsd.toFixed(3)}</span>`
            : "";

      const assignHtml =
        p.swarmAssignment || p.swarmBranch || p.swarmStatus
          ? `<div class="pane-assign">
              <span><strong>Job:</strong> ${escapeHtml(p.swarmStatus || "active")}${p.swarmAssignment ? ` &mdash; ${escapeHtml(p.swarmAssignment.slice(0, 95))}` : ""}</span>
              <span>${p.swarmBranch ? `<code>${escapeHtml(p.swarmBranch)}</code>` : ""}${p.swarmCommit ? ` <code>${escapeHtml(p.swarmCommit.slice(0, 7))}</code>` : ""}</span>
            </div>`
          : "";

      const errHtml =
        p.hasError && p.errorSnippet
          ? `<div class="pane-err-strip" title="${escapeHtml(p.errorSnippet)}">Inference/Tool Error: ${escapeHtml(p.errorSnippet)}</div>`
          : "";

      const isDispatchable = p.role !== "ops";
      const previewAt = panePreviewTime(p);
      const previewText = p.found
        ? previewAt ? p.content || "(pane is empty)" : "Pane output not captured. Use Refresh Wall or Live."
        : snap!.activeBackend === "herdr"
        ? `Herdr has no '${p.role}' pane.`
        : `tmux session '${snap!.settings.tmuxSession}' is stopped. Click "Start Swarm" above or use Windows Terminal.`;

      const changeLabel = p.lastChangeAt ? `Changed ${formatAge(p.lastChangeAt)}` : "No change recorded";
      return `
        <article class="pane-card ${cardCls}" data-role="${p.role}">
          <div class="pane-head">
            <div class="pane-title-group">
              <span class="role-dot role-dot-${p.role}"></span>
              <strong>${escapeHtml(p.label)}</strong>
              ${stateBadge}
              ${ctxBadge}
              ${costBadge}
              ${p.paneId ? `<span class="badge badge-neutral">${escapeHtml(p.paneId)}</span>` : ""}
              ${p.currentCommand ? `<span class="badge badge-cmd">${escapeHtml(p.currentCommand)}</span>` : ""}
            </div>
            <div class="pane-actions">
              <button class="mini-btn" data-action="live" data-role="${p.role}" type="button" title="Open in Live Shell">Live</button>
              ${isDispatchable ? `<button class="mini-btn" data-action="target" data-role="${p.role}" type="button" title="Route next dispatch to ${p.role}">Target</button>` : ""}
              <button class="mini-btn" data-action="expand" data-role="${p.role}" type="button" title="Expand full-screen">Expand</button>
              ${p.found && p.role === "lead" ? `<button class="mini-btn" data-action="reset_lead" data-role="lead" type="button" title="Wipe Lead context to 0% (fresh session)">Reset 0%</button>` : ""}
              ${p.found && isDispatchable ? `<button class="mini-btn danger" data-action="ctrlc" data-role="${p.role}" type="button" title="Send Ctrl-C">Ctrl-C</button>` : ""}
            </div>
          </div>
          <div class="pane-sub">
            <span>${escapeHtml(p.parsedModel ? `${p.roleHint} · ${p.parsedModel}` : p.roleHint)}</span>
            <span class="pane-path" title="${escapeHtml(p.currentPath || p.defaultModel)}">${escapeHtml(p.currentPath || p.defaultModel)}</span>
          </div>
          ${assignHtml}
          ${errHtml}
          <pre class="pane-term" data-term-role="${p.role}">${escapeHtml(previewText)}</pre>
          <div class="pane-foot">
            <span>${previewAt ? `Pane preview ${escapeHtml(formatAge(previewAt))} · ${escapeHtml(changeLabel)}` : "Metadata only"}</span>
            <span>${p.found ? `${previewAt ? `${p.lineCount} lines · ` : ""}${p.windowName}` : "offline"}</span>
          </div>
        </article>
      `;
    })
    .join("");

  // Scroll terminal previews to bottom so latest output is visible
  wallGrid.querySelectorAll<HTMLElement>(".pane-term").forEach((el) => {
    el.scrollTop = el.scrollHeight;
  });
}

function renderActiveJobCard(): void {
  const card = $("activeJobCard");
  if (!snap || snap.tasks.length === 0) {
    card.style.display = "none";
    return;
  }
  const job = snap.tasks.find((t) => t.isActive);
  if (!job) {
    card.style.display = "none";
    return;
  }
  card.style.display = "block";
  const stBadge =
    job.status === "done"
      ? "badge-ok"
      : job.status === "failed" || job.status === "stale"
        ? "badge-err"
        : "badge-live";
  const workersHtml = ["lead", "worker1", "worker2", "shell"]
    .map((r) => {
      const w = job.workers?.[r];
      if (!w) return "";
      return `
        <div class="job-worker-box">
          <div style="display:flex; justify-content:space-between; align-items:center; gap:4px; margin-bottom:3px;">
            <span class="pill pill-role-${r}">${r}</span>
            <span class="badge badge-neutral">${escapeHtml(w.status || "idle")}</span>
          </div>
          <div class="small muted">${escapeHtml(w.model || "")} ${w.branch ? `· <code>${escapeHtml(w.branch)}</code>` : ""}</div>
          ${w.tokensIn !== undefined ? `<div class="small muted">Tokens: ${w.tokensIn} in (${w.cachedTokensIn ?? 0} cached) · ${w.tokensOut ?? 0} out · $${w.cost.toFixed(4)}</div>` : ""}
          ${w.commit ? `<div class="small">Commit: <code>${escapeHtml(w.commit.slice(0, 7))}</code></div>` : ""}
          ${w.assignment ? `<div class="small" style="margin-top:2px;">${escapeHtml(w.assignment.slice(0, 90))}</div>` : ""}
        </div>
      `;
    })
    .join("");

  const mergeHtml =
    job.mergeRecommendation || job.mergeCommands
      ? `<div class="merge-rec-box">
          <div style="display:flex; justify-content:space-between; align-items:center; gap:8px; flex-wrap:wrap;">
            <strong>Merge Recommendation (${job.mergeApproved ? "Approved" : "Awaiting Brian approval — never auto-merged"})</strong>
            ${job.mergeCommands ? `<button class="mini-btn" id="copyMergeCmdBtn" type="button">Copy Review &amp; Merge Commands</button>` : ""}
          </div>
          ${job.mergeRecommendation ? `<div style="margin-top:4px;">${escapeHtml(job.mergeRecommendation)}</div>` : ""}
          ${job.mergeCommands ? `<pre>${escapeHtml(job.mergeCommands)}</pre>` : ""}
        </div>`
      : "";

  card.innerHTML = `
    <div class="job-card-head">
      <div style="display:flex; align-items:center; gap:7px; flex-wrap:wrap;">
        <strong>Active Swarm Job: ${escapeHtml(job.id)}</strong>
        <span class="badge ${stBadge}">${escapeHtml(job.status.toUpperCase())}</span>
        <span class="badge ${job.mode === "free" ? "badge-ok" : "badge-neutral"}">${escapeHtml(job.mode.toUpperCase())}</span>
        <span class="badge badge-neutral">Cost $${job.cost.toFixed(4)} / $${job.budget.toFixed(2)}</span>
      </div>
      <span class="muted small">Repo: <code>${escapeHtml(job.repo || "~/code")}</code> · Updated ${formatAge(job.updatedAt)}</span>
    </div>
    <div class="small muted" style="margin-bottom:4px;">${escapeHtml(job.purpose)}</div>
    <div class="job-workers-grid">${workersHtml}</div>
    ${mergeHtml}
  `;

  const copyBtn = document.getElementById("copyMergeCmdBtn");
  if (copyBtn && job.mergeCommands) {
    copyBtn.addEventListener("click", () => void copyText(job.mergeCommands, "Copied merge commands"));
  }
}

function renderWallAndTasks(): void {
  if (!snap) return;
  const stale = isSnapshotStale();
  updateStaleOverlayLive();

  // Lead-Solo warning (ONLY when capture is fresh — never false alarm on stale snapshot!)
  const soloBanner = $("leadSoloBanner");
  if (!stale && snap.leadSoloWarning) {
    soloBanner.style.display = "flex";
    $("leadSoloText").textContent = snap.leadSoloDetail;
    if (!lastSpokenSoloWarning) {
      lastSpokenSoloWarning = true;
      speakConfirmation("Warning: Lead is working solo and workers are idle.");
    }
  } else {
    soloBanner.style.display = "none";
    if (!snap.leadSoloWarning) lastSpokenSoloWarning = false;
  }

  renderActiveJobCard();
  renderWallCards();
}

function renderAll(): void {
  if (!snap) return;
  const swarmName =
    snap.activeBackend === "herdr"
      ? `Herdr '${snap.settings.herdrWorkspace || "pi-swarm"}'`
      : `tmux '${snap.settings.tmuxSession}'`;

  // Connection pill
  const connPill = $("connStatusPill");
  if (!snap.connected) {
    connPill.className = "status-pill status-err";
    connPill.textContent = `${snap.settings.mode === "ssh-tailscale" ? "SSH" : "WSL2"} UNREACHABLE`;
  } else if (snap.sessionRunning) {
    connPill.className = "status-pill status-ok";
    connPill.textContent = `${snap.settings.mode === "ssh-tailscale" ? "SSH" : "WSL2"} · ${swarmName} RUNNING`;
  } else {
    connPill.className = "status-pill status-warn";
    connPill.textContent = `${snap.settings.mode === "ssh-tailscale" ? "SSH" : "WSL2"} CONNECTED · session stopped`;
  }

  $("captureAgeBadge").textContent = `Snapshot · ${formatAge(snap.capturedAt)} (not live stream)`;

  // Error banner
  const errBanner = $("connErrorBanner");
  if (snap.connectionError) {
    errBanner.style.display = "flex";
    $("connErrorText").textContent = snap.connectionError;
  } else {
    errBanner.style.display = "none";
  }

  // Telemetry cards
  const foundPanes = snap.panes.filter((p) => p.found);
  const foundCount = foundPanes.length;
  $("telSwarmVal").textContent = snap.sessionRunning ? `${foundCount} active pane(s)` : "Stopped";
  $("telSwarmSub").textContent = snap.sessionRunning
    ? `${swarmName} · ${foundPanes.map((p) => `${p.role}(${p.paneId})`).join(" ")}`
    : "Click Start Swarm or launch WT";

  // Topbar quick toggles
  const freeBtn = $("freeModeToggleBtn");
  freeBtn.textContent = snap.settings.freeMode ? "Free Mode: ON ($0)" : "Free Mode: OFF";
  freeBtn.className = snap.settings.freeMode ? "btn btn-free-on" : "btn";

  const speakBtn = $("speakToggleBtn");
  speakBtn.textContent = snap.settings.speakReplies ? "Voice Confirm: ON" : "Voice Confirm: OFF";
  speakBtn.className = snap.settings.speakReplies ? "btn btn-speak-on" : "btn";

  // Plain-text summary (so status is never missed in cards alone)
  const ollamaLine = snap.ollama.reachable
    ? snap.ollama.loaded.length > 0
      ? `Ollama OK — loaded: ${snap.ollama.loaded.map((m) => `${m.name} (${m.sizeVramGb}GB VRAM)`).join(", ")}`
      : `Ollama OK — idle (${snap.ollama.available.length} models)`
    : `Ollama OFFLINE (${snap.ollama.error})`;
  const staleNow = isSnapshotStale();
  const plainLines = [
    `Swarm: ${snap.connected ? (snap.sessionRunning ? "RUNNING" : "STOPPED") : "UNREACHABLE"} | Mode: ${snap.settings.mode} (${snap.settings.wslUser}@${snap.settings.sshHost}) | Free Mode: ${snap.settings.freeMode ? "ON ($0 local Qwen)" : "OFF"}${!staleNow && snap.leadSoloWarning ? " | WARNING: LEAD SOLO - NOT SPREAD" : ""}`,
    `Panes: ${foundCount > 0 ? foundPanes.map((p) => `${p.role}[${p.paneId}:${staleNow ? "STALE" : p.busyStatus}${p.contextLabel ? ` ${p.contextLabel}` : ""}]`).join(" · ") : "none captured"}`,
    `${ollamaLine} | Captured: ${formatAge(snap.capturedAt)}${staleNow ? " [STALE]" : ""} (snapshot, not live stream)`,
  ];
  $("plainSummaryText").textContent = plainLines.join("\n");

  if (snap.ollama.reachable) {
    if (snap.ollama.loaded.length > 0) {
      const m = snap.ollama.loaded[0];
      $("telOllamaVal").textContent = m.name;
      $("telOllamaSub").textContent = `${m.sizeVramGb} GB VRAM loaded (12 GB cap)`;
    } else {
      $("telOllamaVal").textContent = "Ready (Idle)";
      $("telOllamaSub").textContent = `${snap.ollama.available.length} local model(s) on :11434`;
    }
  } else {
    $("telOllamaVal").textContent = "Offline";
    $("telOllamaSub").textContent = snap.ollama.error || "Check Windows Ollama";
  }

  $("telKimiVal").textContent = snap.moonshotKeyConfigured ? "Key Present" : "Local-Only";
  $("telKimiSub").textContent = snap.moonshotKeyConfigured
    ? `Budget cap $${snap.settings.budgetCapUsd.toFixed(2)} · fallback ready`
    : "MOONSHOT_API_KEY unset — Qwen local fallback";

  const confirmedCount = snap.dispatches.filter((d) => d.status === "confirmed").length;
  $("telLogVal").textContent = `${confirmedCount} / ${snap.dispatches.length}`;
  $("telLogSub").textContent = "Confirmed-only verified dispatches";

  $("tabCountLog").textContent = String(snap.dispatches.length);

  // Model selector options (re-sync whenever Free Mode changes available models)
  const modelSel = $("modelSelect") as HTMLSelectElement;
  const optKey = snap.modelOptions.map((m) => m.id).join("|");
  if (modelSel.dataset.optKey !== optKey) {
    modelSel.innerHTML = snap.modelOptions
      .map((m) => `<option value="${escapeHtml(m.id)}">${escapeHtml(m.label)}</option>`)
      .join("");
    modelSel.dataset.optKey = optKey;
    if (!snap.modelOptions.some((m) => m.id === selectedModel)) {
      selectedModel = snap.settings.freeMode ? "fallback/free" : "keep";
    }
    modelSel.value = selectedModel;
  }
  updateModelHint();
  renderWallAndTasks();

  // Render .swarm tasks & worktrees strip
  const metaWrap = $("swarmMetaSection");
  if (snap.tasks.length > 0 || snap.worktrees.length > 0) {
    metaWrap.style.display = "grid";
    $("swarmTasksList").innerHTML =
      snap.tasks.length === 0
        ? `<div class="muted">No .swarm/*.json task state files yet.</div>`
        : snap.tasks
            .map(
              (t) => `
              <div class="meta-row">
                <div>
                  <strong>${escapeHtml(t.id)}</strong>
                  <span class="badge badge-neutral">${escapeHtml(t.status)}</span>
                  <div class="muted small">${escapeHtml(t.purpose || t.branch)}</div>
                </div>
                <div class="meta-right">
                  <div><code>${escapeHtml(t.model || "fallback/builder")}</code></div>
                  <div class="small muted">$${t.cost.toFixed(2)} / $${t.budget.toFixed(2)}${t.status === "done" ? " · cost for one completed task" : ""}</div>
                </div>
              </div>
            `
            )
            .join("");

    $("swarmWorktreesList").innerHTML =
      snap.worktrees.length === 0
        ? `<div class="muted">No git worktrees under ~/code/.worktrees yet.</div>`
        : snap.worktrees
            .map((wt) => `<div class="wt-item"><code>${escapeHtml(wt)}</code></div>`)
            .join("");
  } else {
    metaWrap.style.display = "none";
  }

  // Render Dispatch Log
  const logList = $("dispatchLogList");
  if (snap.dispatches.length === 0) {
    logList.innerHTML = `
      <div class="empty-box">
        <div class="empty-title">No dispatches yet</div>
        <div class="muted">Use voice, Win+H dictation, or typing above. Every entry shows honest confirmed-only status plus copy-paste PowerShell/tmux fallbacks.</div>
      </div>
    `;
  } else {
    logList.innerHTML = snap.dispatches
      .map((d) => {
        const badgeCls =
          d.status === "confirmed"
            ? "badge-ok"
            : d.status === "failed"
              ? "badge-err"
              : "badge-warn";
        const statusLabel =
          d.status === "confirmed"
            ? "CONFIRMED"
            : d.status === "sent_unconfirmed"
              ? "SENT · UNCONFIRMED"
              : d.status.toUpperCase();
        return `
          <article class="log-card">
            <div class="log-head">
              <div class="log-badges">
                <span class="pill pill-role-${d.target}">${d.target}</span>
                <span class="badge ${badgeCls}">${statusLabel}</span>
                <span class="badge badge-neutral">${escapeHtml(d.model === "keep" ? "current model" : d.model)}</span>
                <span class="muted small">${new Date(d.createdAt).toLocaleTimeString()}</span>
              </div>
              <div class="log-actions">
                <button class="mini-btn" data-copy-ps="${escapeHtml(d.id)}" type="button">Copy PowerShell</button>
                <button class="mini-btn" data-copy-tmux="${escapeHtml(d.id)}" type="button">Copy tmux</button>
              </div>
            </div>
            <div class="log-task">${escapeHtml(d.task)}</div>
            ${d.confirmedDetail ? `<div class="log-detail ok-text">${escapeHtml(d.confirmedDetail)}</div>` : ""}
            ${d.error ? `<div class="log-detail err-text">${escapeHtml(d.error)}</div>` : ""}
          </article>
        `;
      })
      .join("");
  }

  // Populate settings form (only if not actively focused)
  const s = snap.settings;
  if (document.activeElement?.closest("#settingsForm") == null) {
    ($("setMode") as HTMLSelectElement).value = s.mode;
    ($("setDistro") as HTMLInputElement).value = s.wslDistro;
    ($("setUser") as HTMLInputElement).value = s.wslUser;
    ($("setSshHost") as HTMLInputElement).value = s.sshHost;
    ($("setSession") as HTMLInputElement).value = s.tmuxSession;
    ($("setRefresh") as HTMLInputElement).value = String(s.autoRefreshSec);
    ($("setRepo") as HTMLInputElement).value = s.defaultRepo;
    ($("setBudget") as HTMLInputElement).value = String(s.budgetCapUsd);
    ($("setOllama") as HTMLInputElement).value = s.ollamaUrl;
  }
  $("sshNoticeBox").style.display =
    ($("setMode") as HTMLSelectElement).value === "ssh-tailscale" ? "block" : "none";

  $("wtWallCmdText").textContent = snap.wtWallCommand;
  $("wtTabsCmdText").textContent = snap.wtTabsCommand;

  // Refresh expanded modal if open
  if (expandedRole) {
    renderExpandedModal(expandedRole);
  }

  updateParserPreview();
}

function panePreviewTime(pane: PaneSnapshot): string | undefined {
  if (!pane.found) return undefined;
  return snap?.includePaneContent === false ? pane.previewAt : pane.capturedAt;
}

function renderExpandedModal(role: TargetRole): void {
  const pane = snap?.panes.find((p) => p.role === role);
  if (!pane) return;
  $("expandTitle").textContent = `Pane: ${pane.label} (${pane.paneId || "offline"})`;
  const previewAt = panePreviewTime(pane);
  $("expandMeta").textContent = `${pane.roleHint} · ${pane.currentCommand || "idle"} · ${previewAt ? `Pane preview ${formatAge(previewAt)} (not live)` : "Metadata only"}`;
  const term = $("expandTerm");
  term.textContent = pane.found
    ? previewAt ? pane.content || "(empty pane)" : "Pane output not captured. Use Refresh Wall or Live."
    : "Pane not currently running.";
  term.scrollTop = term.scrollHeight;
  $("expandModal").classList.add("open");
}

// --- Voice & Microphone Diagnostics ---
function detectFrameMicPolicy(): { inFrame: boolean; frameAllowsMic: string; hasSpeechApi: boolean; secureCtx: boolean } {
  const inFrame = window.self !== window.top;
  let frameAllowsMic = "unknown";
  try {
    const pp = (document as any).permissionsPolicy || (document as any).featurePolicy;
    if (pp && typeof pp.allowsFeature === "function") {
      frameAllowsMic = pp.allowsFeature("microphone") ? "yes" : "no (blocked by iframe policy)";
    }
  } catch {
    frameAllowsMic = "unavailable";
  }
  const hasSpeechApi = Boolean((window as any).SpeechRecognition || (window as any).webkitSpeechRecognition);
  return {
    inFrame,
    frameAllowsMic,
    hasSpeechApi,
    secureCtx: Boolean(window.isSecureContext),
  };
}

async function queryMicPermissionState(): Promise<string> {
  try {
    if (navigator.permissions && navigator.permissions.query) {
      const st = await navigator.permissions.query({ name: "microphone" as PermissionName });
      return st.state;
    }
  } catch {
    return "not queryable in this frame";
  }
  return "unknown";
}

// Classify a NotAllowed-style refusal into exactly one blocker. A retryable
// permission denial must never latch the frame flag. An explicit denial is
// the permission snapshot (a later grant restores Push to Talk). A refusal
// while permission is still "prompt"/unreadable, or a mic-test refusal
// despite a grant, latches the separate refusal blocker: the snapshot alone
// would not show it, and the automatic diagnostics refresh after the
// refusal must not clear it. Only a confirmed policy block, or a promptless
// refusal with unqueryable policy and no denial, counts as a frame block.
// For speech recognition, a refusal despite frame access and granted
// permission is a speech-service block, which a successful mic test retains.
async function recordNotAllowedBlock(source: "mic-test" | "speech"): Promise<void> {
  const info = detectFrameMicPolicy();
  if (info.frameAllowsMic.startsWith("no")) {
    voiceBlockedByFrame = true;
    return;
  }
  const permState = await queryMicPermissionState();
  if (permState === "denied") {
    voiceBlockedByPermission = true;
    return;
  }
  if (info.frameAllowsMic === "yes") {
    if (source === "speech" && permState === "granted") voiceBlockedBySpeechService = true;
    else {
      voiceBlockedByRefusal = true;
      refusalClearsOnGrant = permState !== "granted";
    }
    return;
  }
  voiceBlockedByFrame = true;
}

function updateVoiceButtonMode(): void {
  const btn = $("voiceBtn");
  const hint = $("voiceModeHint");
  if (voiceBlocked()) {
    btn.className = "btn btn-winh";
    btn.innerHTML = `&#9000; Win+H Dictate (fallback \u2014 use this)`;
    hint.textContent =
      "Browser mic blocked in this frame (no Windows prompt = frame refusal, not a Windows Settings problem). Fallback: click here to focus the box, then press Win+H for Windows OS dictation.";
  } else if (isListening) {
    btn.className = "btn btn-listening";
    btn.innerHTML = `&#9679; Listening (${SPEECH_LOCALES[localeIndex]}) — Tap to Stop`;
    hint.textContent = `Speak naturally, e.g. "worker one, run the unit tests".`;
  } else {
    btn.className = "btn btn-voice";
    btn.innerHTML = `&#127908; Push to Talk`;
    hint.textContent = `Push to Talk tries the browser mic (${SPEECH_LOCALES[localeIndex]} -> en-GB -> en-US); if the frame blocks it this switches to Win+H. Fallback anytime: focus the box and press Win+H.`;
  }
}

async function refreshMicDiagnostics(): Promise<void> {
  const info = detectFrameMicPolicy();
  const permState = await queryMicPermissionState();

  // Frame block follows confirmed policy only; an explicit "yes" clears it.
  // Speech-service and mic-test-failure blocks are independent and retained.
  if (info.frameAllowsMic.startsWith("no")) voiceBlockedByFrame = true;
  else if (info.frameAllowsMic === "yes") voiceBlockedByFrame = false;
  // Permission snapshot recomputed every check: denied -> granted clears it.
  voiceBlockedByPermission = permState === "denied";
  // A refusal blocker is NOT recomputed from the snapshot: an unchanged
  // "prompt" or unreadable result after a refusal is not a recovery, so the
  // Win+H fallback the user was just told to use stays. Only a confirmed
  // grant (when the refusal happened without one) clears it here; a
  // successful mic retest clears it in toggleMicTest. An independent
  // speech-service block is retained either way.
  if (permState === "granted" && refusalClearsOnGrant) {
    voiceBlockedByRefusal = false;
    refusalClearsOnGrant = false;
  }
  updateVoiceButtonMode();

  $("diagInFrame").textContent = info.inFrame ? "Yes (embedded iframe)" : "No (top-level)";
  $("diagFrameAllow").textContent = info.frameAllowsMic;
  $("diagPermState").textContent = permState;
  $("diagSpeechApi").textContent = info.hasSpeechApi ? "Available" : "Not supported";
  $("diagSecureCtx").textContent = info.secureCtx ? "Yes" : "No";
  $("diagLocale").textContent = `${SPEECH_LOCALES[localeIndex]} (fallback: en-IE -> en-GB -> en-US)`;
}

async function transcribeRecordingOrTyping(audio: Blob | null): Promise<string> {
  const input = $("dispatchInput") as HTMLTextAreaElement;
  const basaltServing = Boolean(snap?.whisperPolicy?.basaltServing ?? snap?.basalt?.qwen4Loaded);
  const text = await transcribeOrTyping(audio, input.value, { basaltServing });
  if (text) {
    input.value = text;
    updateParserPreview();
    setVoiceFeedback("ok", `\u2713 Heard: "${text.slice(0, 80)}" — ready to send`);
  } else {
    input.focus();
    const reason = basaltServing
      ? "Whisper OFF while Basalt Qwen4 is serving — press Win+H or type"
      : "Whisper unavailable — type or press Win+H to dictate";
    setVoiceFeedback("warn", reason);
    showToast(reason);
  }
  return text;
}
void transcribeRecordingOrTyping;

function handleVoiceButtonClick(): void {
  const input = $("dispatchInput") as HTMLTextAreaElement;

  if (voiceBlocked()) {
    input.focus();
    setVoiceFeedback("warn", "Win+H Dictate active — task box focused (press Win+H to speak)");
    showToast("Task box focused — press Win+H to dictate with Windows voice typing");
    return;
  }

  if (isListening && activeRecognition) {
    try {
      activeRecognition.stop();
    } catch {
      // ignore
    }
    isListening = false;
    updateVoiceButtonMode();
    setVoiceFeedback("info", "Mic stopped — review text and click Dispatch");
    return;
  }

  const SpeechRec = (window as any).SpeechRecognition || (window as any).webkitSpeechRecognition;
  if (!SpeechRec) {
    voiceBlockedBySpeechService = true;
    updateVoiceButtonMode();
    input.focus();
    setVoiceFeedback("warn", "Browser Speech API unavailable — switched to Win+H Dictate");
    showToast("Web Speech unavailable — switched to Win+H Dictate");
    return;
  }

  // Start recognition directly on user tap (no preflight race!)
  const startTime = Date.now();
  try {
    const rec = new SpeechRec();
    rec.lang = SPEECH_LOCALES[localeIndex];
    rec.interimResults = true;
    rec.continuous = false;
    activeRecognition = rec;
    isListening = true;
    updateVoiceButtonMode();
    setVoiceFeedback("info", `\u25CF Mic LIVE (${SPEECH_LOCALES[localeIndex]}) — speak now, tap again to stop`);

    let finalTranscript = "";
    rec.onresult = (ev: any) => {
      let interim = "";
      for (let i = ev.resultIndex; i < ev.results.length; i++) {
        const t = ev.results[i][0]?.transcript || "";
        if (ev.results[i].isFinal) finalTranscript += t;
        else interim += t;
      }
      const heard = (finalTranscript + interim).trim();
      input.value = heard;
      updateParserPreview();
      if (heard) {
        setVoiceFeedback("ok", `\u2713 Mic heard: "${heard.slice(0, 80)}" — click Dispatch to send`);
      }
    };

    rec.onerror = (ev: any) => {
      const err = ev?.error || "unknown";
      const elapsed = Date.now() - startTime;
      isListening = false;

      // Refusal -> switch to Win+H, classified so a retryable permission
      // denial does not latch the frame flag and a speech-service refusal
      // is retained even if a later mic test succeeds.
      if (err === "not-allowed" || err === "service-not-allowed") { void elapsed;
        void (async () => {
          if (err === "service-not-allowed") voiceBlockedBySpeechService = true;
          else await recordNotAllowedBlock("speech");
          updateVoiceButtonMode();
          input.focus();
          setVoiceFeedback("warn", "Mic blocked in frame — switched to Win+H Dictate (task box focused)");
          showToast("Mic blocked — switched to Win+H Dictate", true);
          void refreshMicDiagnostics();
        })();
        return;
      }

      if (err === "language-not-supported" && localeIndex < SPEECH_LOCALES.length - 1) {
        localeIndex++;
        updateVoiceButtonMode();
        setVoiceFeedback("info", `Switched speech locale to ${SPEECH_LOCALES[localeIndex]} — tap Push to Talk again`);
        showToast(`Switched speech locale to ${SPEECH_LOCALES[localeIndex]}`);
        return;
      }

      updateVoiceButtonMode();
      setVoiceFeedback("err", `Mic error: ${err} — focus task box and press Win+H`);
      showToast(`Voice error: ${err}. Tip: focus box and press Win+H.`, true);
    };

    rec.onend = () => {
      isListening = false;
      activeRecognition = null;
      updateVoiceButtonMode();
      if (input.value.trim()) {
        setVoiceFeedback("ok", `\u2713 Captured: "${input.value.trim().slice(0, 80)}" — ready to Dispatch`);
      }
    };

    rec.start();
  } catch (err) {
    isListening = false;
    voiceBlockedBySpeechService = true;
    updateVoiceButtonMode();
    input.focus();
    setVoiceFeedback("warn", "Speech start blocked — switched to Win+H Dictate (task box focused)");
    showToast(`Speech start blocked — use Win+H (${err instanceof Error ? err.message : String(err)})`, true);
  }
}

async function toggleMicTest(): Promise<void> {
  const btn = $("micTestBtn");
  const status = $("micTestStatus");
  const bar = $("micLevelFill");

  if (micStream) {
    if (meterRaf) cancelAnimationFrame(meterRaf);
    meterRaf = null;
    micStream.getTracks().forEach((t) => t.stop());
    micStream = null;
    if (audioCtx) {
      await audioCtx.close().catch(() => {});
      audioCtx = null;
    }
    bar.style.width = "0%";
    btn.textContent = "Test Microphone (Live Level Meter)";
    status.textContent = "Mic test stopped.";
    return;
  }

  try {
    status.textContent = "Requesting microphone stream...";
    micStream = await navigator.mediaDevices.getUserMedia({ audio: true });
    audioCtx = new (window.AudioContext || (window as any).webkitAudioContext)();
    const src = audioCtx.createMediaStreamSource(micStream);
    const analyser = audioCtx.createAnalyser();
    analyser.fftSize = 256;
    src.connect(analyser);
    const data = new Uint8Array(analyser.frequencyBinCount);

    btn.textContent = "Stop Microphone Test";
    status.textContent = "Microphone active! Speak to verify input level.";
    // A working meter proves frame + permission + device are fine, so those
    // blocks (including a refusal the snapshot could not clear) clear and
    // Push to Talk is restored. An independent speech-service block is
    // retained: mic access alone does not fix it.
    voiceBlockedByFrame = false;
    voiceBlockedByPermission = false;
    voiceBlockedByRefusal = false;
    refusalClearsOnGrant = false;
    voiceBlockedByMicTestFailure = false;
    updateVoiceButtonMode();

    const loop = () => {
      if (!micStream) return;
      analyser.getByteTimeDomainData(data);
      let sum = 0;
      for (let i = 0; i < data.length; i++) {
        const v = (data[i] - 128) / 128;
        sum += v * v;
      }
      const rms = Math.sqrt(sum / data.length);
      const pct = Math.min(100, Math.round(rms * 350));
      bar.style.width = `${pct}%`;
      meterRaf = requestAnimationFrame(loop);
    };
    loop();
  } catch (err) {
    status.textContent = `Blocked or unavailable: ${err instanceof Error ? err.message : String(err)}. Use Win+H OS dictation.`;
    // Classify instead of latching the frame flag for every failure: a
    // denied permission in a frame that allows mic access is retryable, so
    // granting access and retesting must restore Push to Talk.
    const errName = err instanceof Error ? err.name : "";
    if ((errName === "NotAllowedError" || errName === "SecurityError") && window.isSecureContext) {
      await recordNotAllowedBlock("mic-test");
    } else {
      voiceBlockedByMicTestFailure = true;
    }
    updateVoiceButtonMode();
    void refreshMicDiagnostics();
  }
}

// --- Server Tool Calls ---
function setBusy(busy: boolean, label = ""): void {
  isBusy = busy;
  ($("refreshBtn") as HTMLButtonElement).disabled = busy;
  ($("dispatchBtn") as HTMLButtonElement).disabled = busy;
  ($("newProjectBtn") as HTMLButtonElement).disabled = busy;
  $("refreshBtn").textContent = busy && label === "refresh" ? "Refreshing..." : "Refresh Wall";
  $("dispatchBtn").textContent =
    busy && label === "dispatch"
      ? consoleMode === "swarm"
        ? "Launching Swarm..."
        : "Dispatching..."
      : consoleMode === "swarm"
        ? "Launch Swarm Task"
        : "Dispatch";
  updateLiveControlsUI();
}

async function callRefreshSnapshot(silent = false, includePaneContent = !silent): Promise<void> {
  setBusy(true, "refresh");
  try {
    const res = await app.callServerTool({
      name: "get_swarm_snapshot",
      arguments: { includePaneContent },
    });
    if (res.structuredContent) {
      const next = res.structuredContent as unknown as SwarmSnapshot;
      preserveMetadataPreview(snap, next);
      snap = next;
      if (snap.connected) {
        if (consecutiveRefreshFailures > 0) {
          consecutiveRefreshFailures = 0;
          scheduleAutoRefresh();
        }
      } else {
        consecutiveRefreshFailures = Math.min(4, consecutiveRefreshFailures + 1);
        scheduleAutoRefresh();
      }
      renderAll();
      if (!silent) {
        const activeCount = snap.panes.filter((p) => p.found).length;
        showToast("Terminal wall snapshots refreshed");
        if (snap.connected && snap.sessionRunning && activeCount > 0) {
          speakConfirmation(`Swarm status good. ${activeCount} panes active.`);
        }
      }
    }
  } catch (err) {
    consecutiveRefreshFailures = Math.min(4, consecutiveRefreshFailures + 1);
    scheduleAutoRefresh();
    if (!silent) showToast(`Refresh failed: ${err instanceof Error ? err.message : String(err)}`, true);
  } finally {
    setBusy(false);
  }
}

async function callDispatchSwarm(rawSpec: string): Promise<void> {
  const inputEl = $("dispatchInput") as HTMLTextAreaElement;
  const repoEl = $("swarmRepoInput") as HTMLInputElement;
  const destructive = hasDestructiveVerb(rawSpec);
  if (destructive && !pendingDestructiveConfirm) {
    pendingDestructiveConfirm = true;
    $("destructiveReason").textContent = destructive;
    $("destructiveGuard").style.display = "flex";
    showToast(`Safety check: confirm destructive command (${destructive})`, true);
    return;
  }
  pendingDestructiveConfirm = false;
  $("destructiveGuard").style.display = "none";

  setBusy(true, "dispatch");
  try {
    const res = await app.callServerTool({
      name: "dispatch_swarm_task",
      arguments: {
        spec: rawSpec,
        repoName: repoEl.value.trim() || undefined,
      },
    });
    if (res.structuredContent) {
      snap = res.structuredContent as unknown as SwarmSnapshot;
      const latest = snap.dispatches[0];
      inputEl.value = "";
      renderAll();
      showToast(`Swarm job: ${latest?.error || latest?.confirmedDetail || "check log"}`, latest?.status === "failed");
    }
  } catch (err) {
    showToast(`Swarm launch error: ${err instanceof Error ? err.message : String(err)}`, true);
  } finally {
    setBusy(false);
  }
}

async function callDispatch(overrideInput?: string, overrideTarget?: TargetRole): Promise<void> {
  const inputEl = $("dispatchInput") as HTMLTextAreaElement;
  const raw = (overrideInput !== undefined ? overrideInput : inputEl.value).trim();
  if (!raw) {
    showToast("Type or dictate a task first", true);
    inputEl.focus();
    return;
  }

  const voiceCmd = parseVoiceCommand(raw, {
    currentFreeMode: snap?.settings.freeMode ?? false,
  });
  if (voiceCmd.kind === "stop") {
    if (activeRecognition) { try { activeRecognition.stop(); } catch { /* ignore */ } }
    isListening = false;
    updateVoiceButtonMode();
    inputEl.value = "";
    updateParserPreview();
    showToast("Stopped — type or dictate when ready");
    inputEl.focus();
    return;
  }
  if (voiceCmd.kind === "free-mode" && voiceCmd.freeMode !== null) {
    const res = await app.callServerTool({
      name: "update_settings",
      arguments: { freeMode: voiceCmd.freeMode },
    });
    if (res.structuredContent) {
      snap = res.structuredContent as unknown as SwarmSnapshot;
      renderAll();
    }
    inputEl.value = "";
    showToast(voiceCmd.freeMode ? "Free Mode ON — local Qwen only ($0)" : "Free Mode OFF");
    return;
  }

  if (consoleMode === "swarm" && overrideInput === undefined && !overrideTarget) {
    await callDispatchSwarm(raw);
    return;
  }

  const parsed = parseNatural(raw, overrideTarget || selectedTarget);
  const destructive = hasDestructiveVerb(parsed.task);
  if (destructive && !pendingDestructiveConfirm && overrideInput === undefined) {
    pendingDestructiveConfirm = true;
    $("destructiveReason").textContent = destructive;
    $("destructiveGuard").style.display = "flex";
    showToast(`Safety check: confirm destructive command (${destructive})`, true);
    return;
  }

  pendingDestructiveConfirm = false;
  $("destructiveGuard").style.display = "none";

  setBusy(true, "dispatch");
  const dispatchTarget = overrideTarget || selectedTarget;
  setVoiceFeedback("info", `Sending to ${dispatchTarget === "auto" ? parsed.target : dispatchTarget} (${snap?.activeBackend || snap?.settings.backend || "herdr"})...`);
  try {
    const res = await app.callServerTool({
      name: "dispatch_task",
      arguments: {
        input: raw,
        target: dispatchTarget,
        model: selectedModel,
      },
    });
    if (res.structuredContent) {
      snap = res.structuredContent as unknown as SwarmSnapshot;
      const latest = snap.dispatches[0];
      if (overrideInput === undefined) {
        inputEl.value = "";
      }
      renderAll();
      const backendLabel = snap.activeBackend || snap.settings.backend || "herdr";
      if (latest?.status === "confirmed") {
        setVoiceFeedback("ok", `\u2713 SENT & CONFIRMED in ${latest.target} via ${backendLabel}`);
        showToast(`CONFIRMED in ${latest.target}`);
        speakConfirmation(`Confirmed in ${latest.target}`);
      } else if (latest?.status === "sent_unconfirmed") {
        const leadHint =
          latest.target === "lead"
            ? " (Lead can take a moment — refresh wall pane 0 before resending)"
            : " (refresh wall to check)";
        setVoiceFeedback("warn", `\u2713 SENT to ${latest.target} via ${backendLabel} (unconfirmed — refresh wall)`);
        showToast(`Sent to ${latest.target}${leadHint}`);
      } else {
        setVoiceFeedback("err", `\u2717 SEND FAILED (${latest?.target || dispatchTarget}): ${latest?.error || "see Dispatch Log"}`);
        showToast(`Dispatch failed: ${latest?.error || "see Dispatch Log"}`, true);
      }
    }
  } catch (err) {
    const msg = err instanceof Error ? err.message : String(err);
    setVoiceFeedback("err", `\u2717 SEND ERROR: ${msg}`);
    showToast(`Dispatch error: ${msg}`, true);
  } finally {
    setBusy(false);
  }
}

async function callPaneControl(
  action: "start_swarm" | "interrupt_pane" | "kill_swarm" | "new_project",
  target?: TargetRole,
  extra?: { scope?: "lead" | "all"; projectName?: string }
): Promise<void> {
  setBusy(true);
  try {
    const args: Record<string, unknown> = { action };
    if (target) args.target = target;
    if (extra?.scope) args.scope = extra.scope;
    if (extra?.projectName) args.projectName = extra.projectName;

    const res = await app.callServerTool({
      name: "send_pane_control",
      arguments: args,
    });
    const text = (res.content?.[0] as any)?.text || (res.isError ? "Control failed" : "Done");
    if (res.structuredContent) {
      snap = res.structuredContent as unknown as SwarmSnapshot;
      if (action === "new_project" && !res.isError) {
        ($("dispatchInput") as HTMLTextAreaElement).value = "";
        const repoEl = $("swarmRepoInput") as HTMLInputElement | null;
        if (repoEl) repoEl.value = extra?.projectName || "";
        updateParserPreview();
        speakConfirmation(
          extra?.scope === "lead"
            ? "Lead context wiped to zero percent. Ready for a new project."
            : "New project ready. All panes reset to zero percent context."
        );
      }
      renderAll();
    }
    showToast(text, res.isError === true);
  } catch (err) {
    showToast(`Control failed: ${err instanceof Error ? err.message : String(err)}`, true);
  } finally {
    setBusy(false);
  }
}

async function callOpenWT(layout: "wall" | "tabs"): Promise<void> {
  try {
    const res = await app.callServerTool({
      name: "open_windows_terminal",
      arguments: { layout },
    });
    const sc = res.structuredContent as any;
    if (sc?.launched) {
      showToast(`Opened Windows Terminal (${layout})`);
    } else {
      showToast(`Could not launch wt.exe — use Copy PowerShell`, true);
    }
  } catch (err) {
    showToast(`WT launch error: ${err instanceof Error ? err.message : String(err)}`, true);
  }
}

async function callSaveSettings(e?: Event): Promise<void> {
  if (e) e.preventDefault();
  const backendEl = document.getElementById("setBackend") as HTMLSelectElement | null;
  const herdrWsEl = document.getElementById("setHerdrWorkspace") as HTMLInputElement | null;
  const basaltEl = document.getElementById("setBasalt") as HTMLInputElement | null;
  const payload = {
    mode: ($("setMode") as HTMLSelectElement).value as ConnectionMode,
    backend: ((backendEl?.value || "herdr") as PaneBackend),
    herdrWorkspace: (herdrWsEl?.value || "pi-swarm").trim() || "pi-swarm",
    wslDistro: ($("setDistro") as HTMLInputElement).value.trim() || "Ubuntu",
    wslUser: ($("setUser") as HTMLInputElement).value.trim() || "sumow",
    sshHost: ($("setSshHost") as HTMLInputElement).value.trim() || "legion",
    tmuxSession: ($("setSession") as HTMLInputElement).value.trim() || "pi",
    autoRefreshSec: Number(($("setRefresh") as HTMLInputElement).value) || 0,
    defaultRepo: ($("setRepo") as HTMLInputElement).value.trim() || "~/code",
    budgetCapUsd: Number(($("setBudget") as HTMLInputElement).value) || 0.5,
    basaltUrl: (basaltEl?.value || "http://127.0.0.1:8080").trim() || "http://127.0.0.1:8080",
    ollamaUrl: ($("setOllama") as HTMLInputElement).value.trim() || "http://localhost:11434",
  };

  const saveBtn = $("saveSettingsBtn") as HTMLButtonElement;
  const saveStatus = $("settingsSaveStatus");
  saveBtn.disabled = true;
  saveBtn.textContent = "Saving...";
  saveStatus.textContent = "Saving...";
  setVoiceFeedback("info", "Saving connection & swarm settings...");
  try {
    const res = await app.callServerTool({
      name: "update_settings",
      arguments: payload,
    });
    if (!res.structuredContent) throw new Error("server returned no settings snapshot");
    if (res.structuredContent) {
      snap = res.structuredContent as unknown as SwarmSnapshot;
      renderAll();
      scheduleAutoRefresh();
      const banner = $("settingsSavedBanner");
      const timeStr = new Date().toLocaleTimeString();
      banner.textContent = `Saved connection settings (${payload.mode} · backend ${payload.backend} · session '${payload.tmuxSession}') at ${timeStr}`;
      banner.style.display = "block";
      saveStatus.textContent = `\u2713 Saved at ${timeStr}`;
      saveBtn.textContent = "\u2713 Saved";
      banner.scrollIntoView({ block: "nearest", behavior: "smooth" });
      setVoiceFeedback("ok", `\u2713 Settings saved (${payload.backend} · Basalt ${payload.basaltUrl})`);
      showToast("Settings saved");
    }
  } catch (err) {
    const msg = err instanceof Error ? err.message : String(err);
    saveStatus.textContent = `Save failed: ${msg}`;
    saveBtn.textContent = "Save Connection Settings";
    setVoiceFeedback("err", `\u2717 Save failed: ${msg}`);
    showToast(`Save failed: ${msg}`, true);
  } finally {
    saveBtn.disabled = false;
    if (saveBtn.textContent === "\u2713 Saved") {
      window.setTimeout(() => { saveBtn.textContent = "Save Connection Settings"; }, 4000);
    }
  }
}

// --- Event Wiring ---
function wireEvents(): void {
  document.querySelectorAll<HTMLButtonElement>(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const t = btn.dataset.tab as TabId;
      if (t) switchTab(t);
    });
  });

  $("refreshBtn").addEventListener("click", () => void callRefreshSnapshot(false));
  $("staleRefreshBtn").addEventListener("click", () => void callRefreshSnapshot(false));
  $("soloOpenLeadBtn").addEventListener("click", () => {
    liveRole = "lead";
    liveStreaming = true;
    switchTab("live");
  });
  $("soloSwitchSwarmBtn").addEventListener("click", () => {
    setConsoleMode("swarm");
    ($("dispatchInput") as HTMLTextAreaElement).focus();
    showToast("Switched to Swarm Task Mode");
  });
  $("modeSingleBtn").addEventListener("click", () => setConsoleMode("single"));
  $("modeSwarmBtn").addEventListener("click", () => setConsoleMode("swarm"));
  $("swarmRepoInput").addEventListener("input", updateParserPreview);
  $("startSwarmBtn").addEventListener("click", () => void callPaneControl("start_swarm"));
  $("newProjectBtn").addEventListener("click", () => {
    ($("newProjectSlugInput") as HTMLInputElement).value = "";
    $("newProjectModal").classList.add("open");
    ($("newProjectSlugInput") as HTMLInputElement).focus();
  });
  const closeNewProjectModal = () => $("newProjectModal").classList.remove("open");
  $("newProjectCloseBtn").addEventListener("click", closeNewProjectModal);
  $("newProjectCancelBtn").addEventListener("click", closeNewProjectModal);
  $("newProjectModal").addEventListener("click", (e) => {
    if (e.target === $("newProjectModal")) closeNewProjectModal();
  });
  $("newProjectForm").addEventListener("submit", (e) => {
    e.preventDefault();
    const checked = document.querySelector<HTMLInputElement>('input[name="newProjectScope"]:checked');
    const scope: "lead" | "all" = checked?.value === "all" ? "all" : "lead";
    const projectName = ($("newProjectSlugInput") as HTMLInputElement).value.trim();
    closeNewProjectModal();
    void callPaneControl("new_project", undefined, {
      scope,
      projectName: projectName || undefined,
    });
  });
  $("openWtWallBtn").addEventListener("click", () => void callOpenWT("wall"));
  $("openWtTabsBtn").addEventListener("click", () => void callOpenWT("tabs"));
  $("openWtWallBtn2").addEventListener("click", () => void callOpenWT("wall"));
  $("openWtTabsBtn2").addEventListener("click", () => void callOpenWT("tabs"));

  $("freeModeToggleBtn").addEventListener("click", async () => {
    if (!snap) return;
    const next = !snap.settings.freeMode;
    const res = await app.callServerTool({
      name: "update_settings",
      arguments: { freeMode: next },
    });
    if (res.structuredContent) {
      snap = res.structuredContent as unknown as SwarmSnapshot;
      renderAll();
      showToast(next ? "Free Mode ON — local Qwen only (server-enforced)" : "Free Mode OFF — Kimi chain available");
    }
  });

  $("speakToggleBtn").addEventListener("click", async () => {
    if (!snap) return;
    const next = !snap.settings.speakReplies;
    const res = await app.callServerTool({
      name: "update_settings",
      arguments: { speakReplies: next },
    });
    if (res.structuredContent) {
      snap = res.structuredContent as unknown as SwarmSnapshot;
      renderAll();
      showToast(next ? "Voice confirmations enabled" : "Voice confirmations muted");
      if (next) speakConfirmation("Voice confirmations enabled");
    }
  });

  $("wallLayoutToggleBtn").addEventListener("click", () => {
    wallWideMode = !wallWideMode;
    $("wallLayoutToggleBtn").textContent = wallWideMode ? "Layout: 2-Column Grid" : "Layout: Wide 1-Column";
    renderAll();
  });

  $("autoRefreshSelect").addEventListener("change", () => {
    const sec = Number(($("autoRefreshSelect") as HTMLSelectElement).value) || 0;
    if (snap) {
      snap.settings.autoRefreshSec = sec;
      scheduleAutoRefresh();
      void app.callServerTool({
        name: "update_settings",
        arguments: { autoRefreshSec: sec },
      });
    }
  });

  $("voiceBtn").addEventListener("click", handleVoiceButtonClick);

  $("dispatchInput").addEventListener("input", updateParserPreview);
  $("dispatchInput").addEventListener("keydown", (e: KeyboardEvent) => {
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
      e.preventDefault();
      void callDispatch();
    }
  });

  $("dispatchBtn").addEventListener("click", () => void callDispatch());
  $("confirmDestructiveBtn").addEventListener("click", () => {
    pendingDestructiveConfirm = true;
    void callDispatch();
  });
  $("cancelDestructiveBtn").addEventListener("click", () => {
    pendingDestructiveConfirm = false;
    $("destructiveGuard").style.display = "none";
  });

  document.querySelectorAll<HTMLButtonElement>(".role-pill-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      selectedTarget = (btn.dataset.target as "auto" | TargetRole) || "auto";
      document.querySelectorAll(".role-pill-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      updateParserPreview();
    });
  });

  $("modelSelect").addEventListener("change", () => {
    selectedModel = ($("modelSelect") as HTMLSelectElement).value;
    updateModelHint();
    updateParserPreview();
  });

  $("copyFbPsBtn").addEventListener("click", () =>
    void copyText($("fbPsPreview").textContent || "", "Copied PowerShell fallback")
  );
  $("copyFbTmuxBtn").addEventListener("click", () =>
    void copyText($("fbTmuxPreview").textContent || "", "Copied tmux fallback")
  );

  // Terminal wall delegated actions
  $("wallGrid").addEventListener("click", (e) => {
    const btn = (e.target as HTMLElement).closest<HTMLButtonElement>("button[data-action]");
    if (!btn) return;
    const action = btn.dataset.action;
    const role = btn.dataset.role as TargetRole;
    if (!role) return;

    if (action === "live") {
      liveRole = role;
      liveStreaming = true;
      switchTab("live");
    } else if (action === "expand") {
      expandedRole = role;
      renderExpandedModal(role);
    } else if (action === "target") {
      selectedTarget = role;
      document.querySelectorAll<HTMLButtonElement>(".role-pill-btn").forEach((b) => {
        b.classList.toggle("active", b.dataset.target === role);
      });
      updateParserPreview();
      ($("dispatchInput") as HTMLTextAreaElement).focus();
      showToast(`Target set to ${role}`);
    } else if (action === "reset_lead") {
      void callPaneControl("new_project", undefined, { scope: "lead" });
    } else if (action === "ctrlc") {
      void callPaneControl("interrupt_pane", role);
    }
  });

  // Live Shells tab events
  document.querySelectorAll<HTMLButtonElement>(".live-role-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const r = btn.dataset.liveRole as TargetRole;
      if (!r) return;
      liveRole = r;
      updateLiveControlsUI();
      void pollLiveOnce();
      ($("liveShellInput") as HTMLInputElement).focus();
    });
  });

  $("liveStreamToggleBtn").addEventListener("click", () => {
    liveStreaming = !liveStreaming;
    if (liveStreaming) {
      startLivePolling();
      void pollLiveOnce();
    } else {
      stopLivePolling();
      updateLiveControlsUI();
    }
  });

  $("liveRateSelect").addEventListener("change", () => {
    livePollMs = Number(($("liveRateSelect") as HTMLSelectElement).value) || 1500;
    if (liveStreaming) startLivePolling();
  });

  $("livePollNowBtn").addEventListener("click", () => void pollLiveOnce());
  $("liveCopyBtn").addEventListener("click", () =>
    void copyText($("liveShellTerm").textContent || "", "Copied live shell output")
  );
  $("liveOpenWtBtn").addEventListener("click", () => void callOpenWT("wall"));

  document.querySelectorAll<HTMLButtonElement>(".key-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const k = btn.dataset.key;
      if (k) void sendLiveInput({ specialKey: k });
    });
  });

  $("liveShellForm").addEventListener("submit", (e) => {
    e.preventDefault();
    const inp = $("liveShellInput") as HTMLInputElement;
    const text = inp.value;
    if (text.trim()) {
      liveCmdHistory.unshift(text);
      if (liveCmdHistory.length > 50) liveCmdHistory.pop();
      liveHistIdx = -1;
    }
    inp.value = "";
    void sendLiveInput({ text, pressEnter: true });
  });

  $("liveShellInput").addEventListener("keydown", (e: KeyboardEvent) => {
    const inp = $("liveShellInput") as HTMLInputElement;
    if (e.key === "ArrowUp" && liveCmdHistory.length > 0) {
      e.preventDefault();
      liveHistIdx = Math.min(liveCmdHistory.length - 1, liveHistIdx + 1);
      inp.value = liveCmdHistory[liveHistIdx] || "";
    } else if (e.key === "ArrowDown") {
      e.preventDefault();
      liveHistIdx = Math.max(-1, liveHistIdx - 1);
      inp.value = liveHistIdx === -1 ? "" : (liveCmdHistory[liveHistIdx] || "");
    }
  });

  // Expanded modal events
  $("expandCloseBtn").addEventListener("click", () => {
    expandedRole = null;
    $("expandModal").classList.remove("open");
  });
  $("expandModal").addEventListener("click", (e) => {
    if (e.target === $("expandModal")) {
      expandedRole = null;
      $("expandModal").classList.remove("open");
    }
  });
  $("expandRefreshBtn").addEventListener("click", () => void callRefreshSnapshot(false));
  $("expandCtrlCBtn").addEventListener("click", () => {
    if (expandedRole) void callPaneControl("interrupt_pane", expandedRole);
  });
  $("expandCopyBtn").addEventListener("click", () =>
    void copyText($("expandTerm").textContent || "", "Copied pane snapshot")
  );
  $("expandSendForm").addEventListener("submit", (e) => {
    e.preventDefault();
    const inp = $("expandSendInput") as HTMLInputElement;
    const text = inp.value.trim();
    if (!text || !expandedRole) return;
    inp.value = "";
    void callDispatch(text, expandedRole);
  });

  // Dispatch log delegated copy buttons
  $("dispatchLogList").addEventListener("click", (e) => {
    const btn = (e.target as HTMLElement).closest<HTMLButtonElement>("button");
    if (!btn || !snap) return;
    const psId = btn.dataset.copyPs;
    const tmuxId = btn.dataset.copyTmux;
    if (psId) {
      const d = snap.dispatches.find((x) => x.id === psId);
      if (d) void copyText(d.fallbackPowershell, "Copied PowerShell fallback");
    } else if (tmuxId) {
      const d = snap.dispatches.find((x) => x.id === tmuxId);
      if (d) void copyText(d.fallbackTmux, "Copied tmux fallback");
    }
  });

  $("clearLogBtn").addEventListener("click", async () => {
    const res = await app.callServerTool({ name: "clear_dispatch_log", arguments: {} });
    if (res.structuredContent) {
      snap = res.structuredContent as unknown as SwarmSnapshot;
      renderAll();
      showToast("Dispatch log cleared");
    }
  });

  // Mic diagnostics
  $("micTestBtn").addEventListener("click", () => void toggleMicTest());
  $("recheckDiagBtn").addEventListener("click", () => void refreshMicDiagnostics());
  $("focusWinHBtn").addEventListener("click", () => {
    switchTab("wall");
    ($("dispatchInput") as HTMLTextAreaElement).focus();
    showToast("Task box focused — press Win+H to dictate");
  });

  // Settings
  $("settingsForm").addEventListener("submit", (e) => void callSaveSettings(e));
  $("setMode").addEventListener("change", () => {
    $("sshNoticeBox").style.display =
      ($("setMode") as HTMLSelectElement).value === "ssh-tailscale" ? "block" : "none";
  });
  $("copyWtWallBtn").addEventListener("click", () =>
    void copyText($("wtWallCmdText").textContent || "", "Copied WT Wall command")
  );
  $("copyWtTabsBtn").addEventListener("click", () =>
    void copyText($("wtTabsCmdText").textContent || "", "Copied WT Tabs command")
  );
  $("killSwarmBtn").addEventListener("click", () => {
    if (window.confirm("Stop the 'pi' tmux session? Repos, branches, and git checkpoints are preserved.")) {
      void callPaneControl("kill_swarm");
    }
  });
}

// --- MCP App SDK Lifecycle (register handlers BEFORE connect!) ---
app.ontoolinput = () => {
  $("captureAgeBadge").textContent = "Capturing tmux panes...";
};

app.ontoolresult = (result) => {
  if (result.structuredContent) {
    snap = result.structuredContent as unknown as SwarmSnapshot;
    if (
      snap.initialTab === "wall" ||
      snap.initialTab === "live" ||
      snap.initialTab === "log" ||
      snap.initialTab === "mic" ||
      snap.initialTab === "settings"
    ) {
      switchTab(snap.initialTab);
    }
    renderAll();
    scheduleAutoRefresh();
  }
};

app.onhostcontextchanged = (ctx) => {
  if (ctx.theme) applyDocumentTheme(ctx.theme);
  if (ctx.styles?.variables) applyHostStyleVariables(ctx.styles.variables);
};

async function init(): Promise<void> {
  wireEvents();
  updateVoiceButtonMode();
  void refreshMicDiagnostics();

  await app.connect();
  const ctx = app.getHostContext();
  if (ctx?.theme) applyDocumentTheme(ctx.theme);
  if (ctx?.styles?.variables) applyHostStyleVariables(ctx.styles.variables);

  // If opened directly without initial structuredContent, fetch snapshot immediately
  if (!snap) {
    void callRefreshSnapshot(true, true);
  }
}

void init();
