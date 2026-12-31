// Herdr-default + tmux-fallback transport helpers & Basalt Qwen4 / Whisper VRAM policy
// for Pi Swarm Voice v2.0.

export type PaneBackend = "herdr" | "tmux";

export interface BasaltStatus {
  reachable: boolean;
  url: string;
  models: string[];
  qwen4Loaded: boolean;
  error: string;
}

export interface WhisperPolicy {
  enabled: boolean;
  basaltServing: boolean;
  allowGpuWhisper: boolean;
  reason: string;
}

export const DEFAULT_BASALT_URL = "http://127.0.0.1:8080";
export const DEFAULT_HERDR_WORKSPACE = "pi-swarm";

export type FetchLike = (input: string | URL | Request, init?: RequestInit) => Promise<Response>;

export async function fetchBasaltStatus(
  basaltUrl: string = DEFAULT_BASALT_URL,
  fetchFn: FetchLike = fetch
): Promise<BasaltStatus> {
  const base = (basaltUrl || DEFAULT_BASALT_URL).replace(/\/+$/, "");
  const out: BasaltStatus = {
    reachable: false,
    url: base,
    models: [],
    qwen4Loaded: false,
    error: "",
  };
  try {
    const parsed = new URL(base);
    if (!["127.0.0.1", "localhost", "::1"].includes(parsed.hostname)) {
      out.error = `Refusing non-localhost Basalt URL: ${parsed.hostname}`;
      return out;
    }
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), 2500);
    const res = await fetchFn(`${base}/v1/models`, { signal: ctrl.signal });
    clearTimeout(timer);
    if (!res.ok) {
      out.error = `Basalt returned HTTP ${res.status} at ${base}`;
      return out;
    }
    out.reachable = true;
    const json = (await res.json()) as { data?: Array<{ id?: string }>; models?: Array<{ id?: string; name?: string }> };
    const rawList = Array.isArray(json.data)
      ? json.data.map((m) => m.id || "")
      : Array.isArray(json.models)
      ? json.models.map((m) => m.id || m.name || "")
      : [];
    out.models = rawList.filter(Boolean);
    out.qwen4Loaded = out.models.some((id) => id.toLowerCase().includes("qwen4"));
  } catch (err) {
    out.error = err instanceof Error ? err.message : String(err);
  }
  return out;
}

/**
 * VRAM safety rule: GPU Whisper MUST stay off while Basalt Qwen4 is serving
 * on the 12 GB RTX 5070 Legion GPU.
 */
export function computeWhisperPolicy(
  basalt: BasaltStatus,
  whisperEnabled: boolean = false
): WhisperPolicy {
  const basaltServing = basalt.reachable && basalt.qwen4Loaded;
  if (basaltServing) {
    return {
      enabled: false,
      basaltServing: true,
      allowGpuWhisper: false,
      reason: "Whisper OFF while Basalt Qwen4 is serving (VRAM guard; use Win+H or typing).",
    };
  }
  if (!whisperEnabled) {
    return {
      enabled: false,
      basaltServing: false,
      allowGpuWhisper: false,
      reason: "Local Whisper disabled by default (enable only when Basalt is stopped).",
    };
  }
  return {
    enabled: true,
    basaltServing: false,
    allowGpuWhisper: true,
    reason: "Local Whisper allowed (Basalt not serving).",
  };
}

/** Copy-paste command that sends one task to the same swarm the plugin uses. */
export function manualSendCommand(
  backend: PaneBackend, target: string, task: string, model: string, paneId = "",
): string {
  const quote = (s: string) => `'${s.replace(/'/g, "'\\''")}'`;
  const isAgent = target !== "shell" && target !== "ops";
  const herdr = backend === "herdr" && (isAgent || paneId);
  const send = (text: string) =>
    !herdr
      ? `~/pi-swarm.sh send ${target} ${quote(text)}`
      : isAgent
      ? `herdr agent prompt ${target} ${quote(text)}`
      : `herdr pane run ${paneId} ${quote(text)}`;
  return isAgent && model && model !== "keep"
    ? `${send(`/model ${model}`)} && sleep ${herdr ? 2 : 0.4} && ${send(task)}`
    : send(task);
}

/** Opens the live swarm: Herdr if its workspace exists, otherwise tmux. No ";" because wt.exe splits on it. */
export function attachWallCommand(backend: PaneBackend, workspace: string, tmuxTarget: string): string {
  const tmux = `tmux attach-session -t ${tmuxTarget} || ~/pi-swarm.sh start`;
  const label = workspace.replace(/[^\w.-]/g, "");
  return backend === "tmux" || !label
    ? tmux
    : `herdr workspace list 2>/dev/null | grep -qwF ${label} && exec herdr || ${tmux}`;
}

/**
 * Reusable bash helpers for Herdr-first discovery, capture, and dispatch.
 * Falls back cleanly to tmux when Herdr is absent, unreachable, or has no matching pane.
 */
export function bashHerdrHelpers(): string {
  return `
find_herdr_bin() {
  if [ -n "\${HERDR_BIN:-}" ] && [ -x "\${HERDR_BIN}" ]; then
    echo "\$HERDR_BIN"
    return 0
  fi
  if [ -x "\$HOME/.local/bin/herdr" ]; then
    echo "\$HOME/.local/bin/herdr"
    return 0
  fi
  if command -v herdr >/dev/null 2>&1; then
    command -v herdr
    return 0
  fi
  return 1
}

herdr_list_workspace_panes() {
  local hbin="$1"
  local ws_label="$2"
  local ws_json panes_json
  ws_json="$("$hbin" workspace list 2>/dev/null || true)"
  panes_json="$("$hbin" pane list 2>/dev/null || true)"
  [ -n "$ws_json" ] && [ -n "$panes_json" ] || return 1
  python3 - "$ws_label" "$ws_json" "$panes_json" <<'PYEOF'
import json, sys
ws_label = sys.argv[1]
try:
    ws_data = json.loads(sys.argv[2])
    pane_data = json.loads(sys.argv[3])
except Exception:
    sys.exit(1)
workspaces = (ws_data.get("result") or ws_data).get("workspaces") or []
ws = next((w for w in workspaces if w.get("label") == ws_label), None)
if not ws:
    sys.exit(1)
ws_id = ws.get("workspace_id")
panes = (pane_data.get("result") or pane_data).get("panes") or []
mine = [p for p in panes if p.get("workspace_id") == ws_id]
if not mine:
    sys.exit(1)
for p in mine:
    pid = str(p.get("pane_id") or "")
    label = str(p.get("label") or "")
    cwd = str(p.get("cwd") or "")
    cmd = str(p.get("agent") or "bash")
    active = "1" if p.get("focused") or p.get("active") else "0"
    print(f"PANE_META|{pid}|{ws_label}|{label}|{cmd}|{cwd}|{active}|{label}")
PYEOF
}

herdr_resolve_role_pane() {
  local hbin="$1"
  local ws_label="$2"
  local role="$3"
  herdr_list_workspace_panes "$hbin" "$ws_label" 2>/dev/null | awk -F'|' -v r="$role" 'tolower($4) == tolower(r) {print $2; exit}'
}

herdr_read_pane() {
  local hbin="$1"
  local pane_id="$2"
  local lines="\${3:-}"
  local raw
  raw="$("$hbin" pane read "$pane_id" --source recent \${lines:+--lines "$lines"} 2>/dev/null || true)"
  [ -n "$raw" ] || return 0
  python3 - "$raw" <<'PYEOF'
import json, sys
raw = sys.argv[1]
try:
    data = json.loads(raw)
except Exception:
    print(raw)
    sys.exit(0)
res = data.get("result", data) if isinstance(data, dict) else {}
snap = res.get("read", res) if isinstance(res, dict) else {}
if isinstance(snap, dict):
    for key in ("text", "output", "content"):
        val = snap.get(key)
        if isinstance(val, str):
            print(val)
            sys.exit(0)
print(raw)
PYEOF
}
`;
}

/** Fails a script that only knows how to manage tmux while the Herdr swarm is live. */
export function bashRefuseWhileHerdrLive(action: string): string {
  return `
if [ "$PREFERRED_BACKEND" != "tmux" ] && HBIN="$(find_herdr_bin)" \\
  && [ -n "$(herdr_list_workspace_panes "$HBIN" "$HERDR_WS" 2>/dev/null || true)" ]; then
  echo "${action} only works on the tmux swarm, but the Herdr swarm '$HERDR_WS' is live. Nothing was changed. Use Herdr, or set the backend to tmux in Settings." >&2
  exit 14
fi
`;
}

/**
 * One backend choice for every pane action, so sends, Stop and Live Shells always
 * reach the same pane. Needs bashHerdrHelpers and resolve_role_pane.
 */
export function bashPaneTargetHelpers(): string {
  return `
BACKEND=""
PANE_ID=""
resolve_target() {
  if [ "$PREFERRED_BACKEND" != "tmux" ] && HBIN="$(find_herdr_bin)"; then
    PANE_ID="$(herdr_resolve_role_pane "$HBIN" "$HERDR_WS" "$1" || true)"
    if [ -n "$PANE_ID" ]; then BACKEND=herdr; return 0; fi
  fi
  tmux has-session -t "$SESSION" 2>/dev/null || return 1
  PANE_ID="$(resolve_role_pane "$SESSION" "$1" || true)"
  [ -n "$PANE_ID" ] || return 1
  BACKEND=tmux
}
pane_capture() {
  if [ "$BACKEND" = herdr ]; then herdr_read_pane "$HBIN" "$PANE_ID" "$1"
  else tmux capture-pane -t "$PANE_ID" -p -S "-$1" 2>/dev/null; fi
}
pane_meta() {
  if [ "$BACKEND" = herdr ]; then
    herdr_list_workspace_panes "$HBIN" "$HERDR_WS" | awk -F'|' -v p="$PANE_ID" '$2 == p {print $2 "|" $4 "|" $5 "|" $6 "|" $7; exit}'
  else tmux display-message -p -t "$PANE_ID" "#{pane_id}|#{window_name}|#{pane_current_command}|#{pane_current_path}|#{pane_active}" 2>/dev/null; fi
}
pane_text() {
  if [ "$BACKEND" = herdr ]; then "$HBIN" pane send-text "$PANE_ID" "$1" >/dev/null
  else tmux send-keys -t "$PANE_ID" -l "$1"; fi
}
# Takes tmux key names and translates them for Herdr.
pane_key() {
  if [ "$BACKEND" = herdr ]; then
    local key
    case "$1" in
      C-*) key="ctrl+\${1#C-}" ;;
      Escape) key=esc ;;
      *) key="$(printf '%s' "$1" | tr '[:upper:]' '[:lower:]')" ;;
    esac
    "$HBIN" pane send-keys "$PANE_ID" "$key" >/dev/null
  else tmux send-keys -t "$PANE_ID" "$1"; fi
}
# Pi's footer shows the model in use, so it proves that /model took effect.
herdr_wait_for_model() {
  local id="\${1#*/}" try
  for try in 1 2 3 4 5 6 7 8 9 10; do
    if herdr_read_pane "$HBIN" "$PANE_ID" | awk -v id="$id" '
      /[0-9?]%?\\/[0-9.]+[kKmM]/ {ok = 0; for (i = 1; i <= NF; i++) if ($i == id) ok = 1}
      END {exit !ok}'; then return 0; fi
    sleep 0.3
  done
  return 1
}
`;
}
