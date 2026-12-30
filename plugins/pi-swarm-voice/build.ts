import * as fs from "node:fs";
import * as path from "node:path";

const root = import.meta.dir;
const distDir = path.join(root, "dist");
fs.mkdirSync(distDir, { recursive: true });

// 1. Bundle MCP server
const serverBuild = await Bun.build({
  entrypoints: [path.join(root, "src", "server.ts")],
  outdir: distDir,
  target: "bun",
  format: "esm",
  minify: false,
});
if (!serverBuild.success) {
  console.error("Server build failed:", serverBuild.logs);
  process.exit(1);
}

// 2. Bundle browser client into memory and inline into single self-contained HTML
const clientBuild = await Bun.build({
  entrypoints: [path.join(root, "src", "client.ts")],
  target: "browser",
  format: "iife",
  minify: true,
});
if (!clientBuild.success) {
  console.error("Client build failed:", clientBuild.logs);
  process.exit(1);
}
const clientJs = await clientBuild.outputs[0].text();

const html = `<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>Pi Swarm Voice</title>
<style>
  :root {
    --bg-1: var(--color-background-primary, #0f172a);
    --bg-2: var(--color-background-secondary, #162033);
    --bg-3: var(--color-background-tertiary, #1e293b);
    --text-1: var(--color-text-primary, #f1f5f9);
    --text-2: var(--color-text-secondary, #94a3b8);
    --text-3: var(--color-text-tertiary, #64748b);
    --border-1: var(--color-border-primary, #263449);
    --border-2: var(--color-border-secondary, #334155);
    --accent: var(--color-text-info, #38bdf8);
    --accent-bg: var(--color-background-info, rgba(56, 189, 248, 0.14));
    --success: var(--color-text-success, #22c55e);
    --success-bg: var(--color-background-success, rgba(34, 197, 94, 0.14));
    --warn: var(--color-text-warning, #f59e0b);
    --warn-bg: var(--color-background-warning, rgba(245, 158, 11, 0.15));
    --danger: var(--color-text-danger, #ef4444);
    --danger-bg: var(--color-background-danger, rgba(239, 68, 68, 0.15));
    --font: var(--font-sans, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif);
    --mono: ui-monospace, SFMono-Regular, Menlo, Consolas, "Cascadia Code", monospace;
    --radius: 10px;
    --role-lead: #38bdf8;
    --role-w1: #34d399;
    --role-w2: #c084fc;
    --role-shell: #fbbf24;
    --role-ops: #94a3b8;
  }

  * { box-sizing: border-box; }

  html, body {
    margin: 0;
    padding: 0;
    background: var(--bg-1);
    color: var(--text-1);
    font-family: var(--font);
    font-size: 13.5px;
    line-height: 1.45;
    overflow-x: hidden;
  }

  .wrap {
    max-width: 1480px;
    margin: 0 auto;
    padding: 16px 18px 42px;
  }

  /* Header */
  .topbar {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    flex-wrap: wrap;
    margin-bottom: 14px;
  }
  .brand {
    display: flex;
    align-items: center;
    gap: 11px;
  }
  .brand-icon {
    width: 38px;
    height: 38px;
    border-radius: 10px;
    background: linear-gradient(135deg, #0ea5e9, #6366f1);
    color: #fff;
    display: flex;
    align-items: center;
    justify-content: center;
    font-weight: 800;
    font-size: 16px;
    flex-shrink: 0;
    letter-spacing: -0.02em;
  }
  .brand h1 {
    margin: 0;
    font-size: 18px;
    font-weight: 700;
    letter-spacing: -0.01em;
    display: flex;
    align-items: center;
    gap: 8px;
    flex-wrap: wrap;
  }
  .brand-sub {
    font-size: 12px;
    color: var(--text-2);
    margin-top: 2px;
  }

  .topbar-actions {
    display: flex;
    align-items: center;
    gap: 7px;
    flex-wrap: wrap;
  }

  .status-pill {
    font-size: 11px;
    font-weight: 700;
    padding: 2px 9px;
    border-radius: 999px;
    letter-spacing: 0.03em;
  }
  .status-ok { background: var(--success-bg); color: var(--success); }
  .status-warn { background: var(--warn-bg); color: var(--warn); }
  .status-err { background: var(--danger-bg); color: var(--danger); }

  button, input, select, textarea {
    font-family: inherit;
    font-size: 13px;
    color: var(--text-1);
  }

  .btn {
    border: 1px solid var(--border-1);
    background: var(--bg-2);
    color: var(--text-1);
    padding: 7px 12px;
    border-radius: 8px;
    cursor: pointer;
    font-weight: 500;
    transition: background 0.12s, border-color 0.12s, transform 0.08s;
    display: inline-flex;
    align-items: center;
    gap: 6px;
  }
  .btn:hover { background: var(--bg-3); border-color: var(--border-2); }
  .btn:disabled { opacity: 0.55; cursor: default; }

  .btn-primary {
    background: var(--accent);
    border-color: var(--accent);
    color: #fff;
    font-weight: 600;
  }
  .btn-primary:hover { filter: brightness(1.08); background: var(--accent); }

  .btn-voice {
    background: linear-gradient(135deg, #0284c7, #4f46e5);
    border-color: transparent;
    color: #fff;
    font-weight: 600;
    padding: 9px 16px;
  }
  .btn-voice:hover { filter: brightness(1.1); }

  .btn-listening {
    background: #dc2626;
    border-color: #dc2626;
    color: #fff;
    font-weight: 600;
    padding: 9px 16px;
    animation: pulse 1.2s infinite;
  }
  @keyframes pulse {
    0%, 100% { box-shadow: 0 0 0 0 rgba(220, 38, 38, 0.5); }
    50% { box-shadow: 0 0 0 8px rgba(220, 38, 38, 0); }
  }

  .btn-winh {
    background: linear-gradient(135deg, #0f766e, #0284c7);
    border-color: transparent;
    color: #fff;
    font-weight: 600;
    padding: 9px 16px;
  }

  .btn-danger {
    background: var(--danger-bg);
    border-color: var(--danger);
    color: var(--danger);
  }
  .btn-danger:hover { background: var(--danger); color: #fff; }

  .btn-free-on {
    background: var(--success-bg);
    border-color: var(--success);
    color: var(--success);
    font-weight: 700;
  }
  .btn-speak-on {
    background: var(--accent-bg);
    border-color: var(--accent);
    color: var(--accent);
    font-weight: 600;
  }
  .btn-live-on {
    background: rgba(239, 68, 68, 0.16);
    border-color: #ef4444;
    color: #f87171;
    font-weight: 700;
  }
  .btn-new-project {
    background: rgba(34, 197, 94, 0.14);
    border-color: rgba(34, 197, 94, 0.55);
    color: #4ade80;
    font-weight: 600;
  }
  .btn-new-project:hover {
    background: rgba(34, 197, 94, 0.24);
    border-color: #22c55e;
  }
  .modal-sm {
    background: var(--bg-1);
    border: 1px solid var(--border-1);
    border-radius: 12px;
    width: 100%;
    max-width: 470px;
    overflow: hidden;
  }
  .modal-body {
    padding: 14px 16px;
    display: flex;
    flex-direction: column;
    gap: 12px;
  }
  .scope-option {
    display: flex;
    align-items: flex-start;
    gap: 9px;
    padding: 9px 11px;
    background: var(--bg-2);
    border: 1px solid var(--border-1);
    border-radius: 9px;
    cursor: pointer;
  }
  .scope-option:hover { border-color: var(--border-2); }
  .scope-option input[type="radio"] { margin-top: 2px; accent-color: var(--accent); }
  .modal-foot {
    display: flex;
    justify-content: flex-end;
    gap: 8px;
    padding: 11px 16px;
    border-top: 1px solid var(--border-1);
    background: var(--bg-2);
  }

  /* Swarm Mode Switcher & Controls */
  .mode-switch {
    display: inline-flex;
    background: var(--bg-1);
    border: 1px solid var(--border-1);
    border-radius: 9px;
    padding: 3px;
    gap: 3px;
  }
  .mode-switch-btn {
    border: none;
    background: transparent;
    color: var(--text-2);
    padding: 5px 11px;
    border-radius: 7px;
    font-size: 12px;
    font-weight: 600;
    cursor: pointer;
  }
  .mode-switch-btn.active {
    background: var(--accent);
    color: #fff;
  }
  .swarm-opts-row {
    display: flex;
    gap: 8px;
    flex-wrap: wrap;
    align-items: center;
    margin-bottom: 9px;
    padding: 8px 10px;
    background: var(--bg-1);
    border: 1px solid var(--border-1);
    border-radius: 9px;
  }
  .swarm-opts-row label {
    font-size: 11.5px;
    color: var(--text-2);
    font-weight: 600;
    display: flex;
    align-items: center;
    gap: 5px;
  }
  .swarm-opts-row input, .swarm-opts-row select {
    background: var(--bg-2);
    border: 1px solid var(--border-1);
    border-radius: 6px;
    padding: 4px 8px;
    font-size: 12px;
  }

  /* Prominent Wall Visibility & Lead-Solo Banners */
  .alert-banner {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    flex-wrap: wrap;
    padding: 10px 14px;
    border-radius: 10px;
    margin-bottom: 11px;
    font-size: 12.5px;
    font-weight: 500;
  }
  .alert-solo {
    background: rgba(245, 158, 11, 0.16);
    border: 2px solid #f59e0b;
    color: #fcd34d;
  }
  .alert-stale {
    background: rgba(239, 68, 68, 0.16);
    border: 2px solid #ef4444;
    color: #fca5a5;
  }

  /* Enhanced Pane Status Badges & Assignment Strip */
  .badge-busy { background: rgba(56, 189, 248, 0.22); color: #38bdf8; border: 1px solid rgba(56, 189, 248, 0.5); }
  .badge-idle { background: rgba(34, 197, 94, 0.14); color: #4ade80; }
  .badge-stale { background: rgba(245, 158, 11, 0.22); color: #fbbf24; border: 1px solid rgba(245, 158, 11, 0.5); }
  .badge-ctx { background: var(--bg-3); color: var(--text-1); font-family: var(--mono); }
  .pane-card.pane-error { border-color: var(--danger); }
  .pane-card.pane-stale { border-color: var(--warn); }
  .pane-card.pane-busy { border-color: var(--accent); box-shadow: 0 0 0 1px rgba(56, 189, 248, 0.25); }
  .pane-assign {
    padding: 5px 11px;
    font-size: 11.5px;
    background: rgba(15, 23, 42, 0.65);
    border-top: 1px solid var(--border-1);
    color: var(--text-2);
    display: flex;
    justify-content: space-between;
    gap: 8px;
    flex-wrap: wrap;
  }
  .pane-assign strong { color: var(--text-1); }
  .pane-err-strip {
    padding: 5px 11px;
    font-size: 11.5px;
    font-family: var(--mono);
    background: var(--danger-bg);
    color: #fca5a5;
    border-top: 1px solid rgba(239, 68, 68, 0.4);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }

  /* Active Swarm Job Summary Card */
  .job-card {
    background: var(--bg-2);
    border: 1px solid var(--border-1);
    border-radius: 11px;
    padding: 12px 14px;
    margin-bottom: 12px;
  }
  .job-card-head {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 10px;
    flex-wrap: wrap;
    margin-bottom: 8px;
  }
  .job-workers-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
    gap: 8px;
    margin: 8px 0;
  }
  .job-worker-box {
    background: var(--bg-1);
    border: 1px solid var(--border-1);
    border-radius: 8px;
    padding: 7px 9px;
    font-size: 11.5px;
  }
  .merge-rec-box {
    margin-top: 8px;
    padding: 8px 10px;
    background: var(--bg-1);
    border: 1px solid var(--border-1);
    border-radius: 8px;
    font-size: 12px;
  }
  .merge-rec-box pre {
    margin: 6px 0 0;
    font-family: var(--mono);
    font-size: 11.5px;
    white-space: pre-wrap;
    color: var(--text-1);
  }

  /* Live Shells Tab */
  .live-shell-card {
    background: var(--bg-2);
    border: 1px solid var(--border-1);
    border-radius: 12px;
    overflow: hidden;
  }
  .live-bar {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    flex-wrap: wrap;
    padding: 10px 12px;
    border-bottom: 1px solid var(--border-1);
  }
  .live-roles {
    display: flex;
    gap: 5px;
    flex-wrap: wrap;
  }
  .live-role-btn {
    border: 1px solid var(--border-1);
    background: var(--bg-1);
    color: var(--text-2);
    padding: 5px 11px;
    border-radius: 8px;
    font-size: 12px;
    font-weight: 600;
    cursor: pointer;
  }
  .live-role-btn.active {
    background: var(--accent-bg);
    border-color: var(--accent);
    color: var(--accent);
  }
  .live-meta-bar {
    padding: 6px 12px;
    font-family: var(--mono);
    font-size: 11.5px;
    color: var(--text-2);
    background: var(--bg-1);
    border-bottom: 1px solid var(--border-1);
  }
  .live-term {
    margin: 0;
    padding: 13px 15px;
    background: #070c17;
    color: #e2e8f0;
    font-family: var(--mono);
    font-size: 12.5px;
    line-height: 1.45;
    height: 500px;
    overflow: auto;
    white-space: pre;
  }
  .keys-bar {
    display: flex;
    align-items: center;
    gap: 5px;
    flex-wrap: wrap;
    padding: 8px 12px;
    background: var(--bg-2);
    border-top: 1px solid var(--border-1);
  }
  .key-btn {
    border: 1px solid var(--border-2);
    background: var(--bg-1);
    color: var(--text-1);
    padding: 4px 9px;
    border-radius: 6px;
    font-family: var(--mono);
    font-size: 11.5px;
    cursor: pointer;
  }
  .key-btn:hover { border-color: var(--accent); color: var(--accent); }
  .live-input-form {
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 9px 12px;
    background: var(--bg-1);
    border-top: 1px solid var(--border-1);
  }
  .live-prompt-label {
    font-family: var(--mono);
    font-weight: 700;
    color: var(--accent);
    font-size: 12.5px;
    white-space: nowrap;
  }
  .live-input-form input {
    flex: 1;
    background: var(--bg-2);
    border: 1px solid var(--border-1);
    border-radius: 8px;
    padding: 8px 10px;
    font-family: var(--mono);
    font-size: 13px;
    outline: none;
  }
  .live-input-form input:focus { border-color: var(--accent); }

  .plain-summary {
    background: var(--bg-2);
    border: 1px solid var(--border-1);
    border-radius: 9px;
    padding: 9px 12px;
    margin-bottom: 12px;
    font-family: var(--mono);
    font-size: 12px;
    line-height: 1.5;
    white-space: pre-wrap;
    color: var(--text-1);
  }

  .mini-btn {
    border: 1px solid var(--border-1);
    background: var(--bg-1);
    color: var(--text-2);
    padding: 3px 8px;
    border-radius: 6px;
    font-size: 11.5px;
    cursor: pointer;
  }
  .mini-btn:hover { color: var(--text-1); border-color: var(--border-2); }
  .mini-btn.danger:hover { color: var(--danger); border-color: var(--danger); }

  .refresh-select {
    background: var(--bg-2);
    border: 1px solid var(--border-1);
    border-radius: 8px;
    padding: 6px 8px;
    font-size: 12px;
  }

  .banner {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    padding: 9px 13px;
    border-radius: 9px;
    margin-bottom: 12px;
    font-size: 12.5px;
  }
  .banner-err { background: var(--danger-bg); border: 1px solid var(--danger); color: var(--danger); }
  .banner-ok { background: var(--success-bg); border: 1px solid var(--success); color: var(--success); }
  .banner-warn { background: var(--warn-bg); border: 1px solid var(--warn); color: var(--warn); }

  /* Telemetry Strip */
  .telemetry-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
    gap: 9px;
    margin-bottom: 14px;
  }
  .tel-card {
    background: var(--bg-2);
    border: 1px solid var(--border-1);
    border-radius: var(--radius);
    padding: 10px 13px;
  }
  .tel-label {
    font-size: 11px;
    text-transform: uppercase;
    letter-spacing: 0.05em;
    color: var(--text-3);
    font-weight: 600;
  }
  .tel-val {
    font-size: 15px;
    font-weight: 700;
    margin: 3px 0 2px;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .tel-sub {
    font-size: 11.5px;
    color: var(--text-2);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }

  /* Voice & Dispatch Console */
  .console-card {
    background: var(--bg-2);
    border: 1px solid var(--border-1);
    border-radius: 12px;
    padding: 13px 15px;
    margin-bottom: 14px;
  }
  .console-top {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    flex-wrap: wrap;
    margin-bottom: 10px;
  }
  .role-pills {
    display: flex;
    align-items: center;
    gap: 5px;
    flex-wrap: wrap;
  }
  .role-pill-btn {
    border: 1px solid var(--border-1);
    background: var(--bg-1);
    color: var(--text-2);
    padding: 5px 10px;
    border-radius: 999px;
    font-size: 12px;
    font-weight: 600;
    cursor: pointer;
  }
  .role-pill-btn.active {
    background: var(--accent-bg);
    border-color: var(--accent);
    color: var(--accent);
  }
  .voice-hint {
    font-size: 11.5px;
    color: var(--text-2);
    margin-bottom: 8px;
  }
  .dispatch-row {
    display: flex;
    gap: 8px;
    align-items: stretch;
  }
  .dispatch-row textarea {
    flex: 1;
    min-height: 54px;
    max-height: 140px;
    resize: vertical;
    background: var(--bg-1);
    border: 1px solid var(--border-1);
    border-radius: 9px;
    padding: 9px 11px;
    outline: none;
    font-size: 13.5px;
  }
  .dispatch-row textarea:focus { border-color: var(--accent); }

  .console-controls {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    flex-wrap: wrap;
    margin-top: 9px;
  }
  .model-wrap {
    display: flex;
    flex-direction: column;
    gap: 3px;
    flex: 1 1 280px;
  }
  .model-wrap select {
    background: var(--bg-1);
    border: 1px solid var(--border-1);
    border-radius: 8px;
    padding: 6px 9px;
  }
  .parser-bar {
    display: flex;
    align-items: center;
    gap: 8px;
    flex-wrap: wrap;
    margin-top: 9px;
    padding: 7px 10px;
    background: var(--bg-1);
    border: 1px solid var(--border-1);
    border-radius: 8px;
    font-size: 12px;
  }
  .preview-task {
    font-weight: 600;
    word-break: break-word;
  }

  .fallback-details {
    margin-top: 8px;
    font-size: 12px;
  }
  .fallback-details summary {
    cursor: pointer;
    color: var(--text-2);
    user-select: none;
  }
  .fallback-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(280px, 1fr));
    gap: 8px;
    margin-top: 7px;
  }
  .code-box {
    background: var(--bg-1);
    border: 1px solid var(--border-1);
    border-radius: 8px;
    padding: 8px 10px;
  }
  .code-box-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    margin-bottom: 5px;
    font-size: 11px;
    font-weight: 600;
    color: var(--text-2);
  }
  .code-box pre {
    margin: 0;
    font-family: var(--mono);
    font-size: 11.5px;
    white-space: pre-wrap;
    word-break: break-all;
    color: var(--text-1);
  }

  /* Tabs */
  .tabs {
    display: flex;
    gap: 6px;
    border-bottom: 1px solid var(--border-1);
    margin-bottom: 14px;
    padding-bottom: 8px;
    overflow-x: auto;
  }
  .tab-btn {
    border: 1px solid transparent;
    background: transparent;
    color: var(--text-2);
    padding: 6px 12px;
    border-radius: 8px;
    cursor: pointer;
    font-weight: 500;
    display: inline-flex;
    align-items: center;
    gap: 6px;
    white-space: nowrap;
  }
  .tab-btn:hover { background: var(--bg-2); color: var(--text-1); }
  .tab-btn.active {
    background: var(--accent-bg);
    color: var(--accent);
    font-weight: 600;
  }
  .tab-count {
    font-size: 11px;
    padding: 1px 6px;
    border-radius: 999px;
    background: var(--bg-3);
    color: var(--text-2);
  }
  .tab-btn.active .tab-count { background: var(--accent); color: #fff; }

  /* Terminal Wall — Bigger, wider, taller panes */
  .wall-toolbar {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 8px;
    margin-bottom: 10px;
    flex-wrap: wrap;
  }
  .wall-grid {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 14px;
  }
  .wall-grid.wall-wide {
    grid-template-columns: 1fr;
  }
  @media (max-width: 820px) {
    .wall-grid { grid-template-columns: 1fr; }
  }

  .pane-card {
    background: var(--bg-2);
    border: 1px solid var(--border-1);
    border-radius: 11px;
    overflow: hidden;
    display: flex;
    flex-direction: column;
  }
  .pane-card.pane-active { border-color: var(--accent); }
  .pane-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    padding: 9px 11px 6px;
  }
  .pane-title-group {
    display: flex;
    align-items: center;
    gap: 7px;
    flex-wrap: wrap;
  }
  .role-dot {
    width: 9px;
    height: 9px;
    border-radius: 50%;
    flex-shrink: 0;
  }
  .role-dot-lead { background: var(--role-lead); }
  .role-dot-worker1 { background: var(--role-w1); }
  .role-dot-worker2 { background: var(--role-w2); }
  .role-dot-shell { background: var(--role-shell); }
  .role-dot-ops { background: var(--role-ops); }

  .pane-actions { display: flex; gap: 4px; }
  .pane-sub {
    display: flex;
    justify-content: space-between;
    gap: 8px;
    padding: 0 11px 7px;
    font-size: 11.5px;
    color: var(--text-2);
  }
  .pane-path {
    font-family: var(--mono);
    font-size: 11px;
    color: var(--text-3);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    max-width: 50%;
  }
  .pane-term {
    margin: 0;
    padding: 11px 13px;
    background: #0b1120;
    color: #e2e8f0;
    font-family: var(--mono);
    font-size: 12px;
    line-height: 1.45;
    height: 320px;
    overflow: auto;
    white-space: pre;
    border-top: 1px solid var(--border-1);
    border-bottom: 1px solid var(--border-1);
  }
  .wall-grid.wall-wide .pane-term {
    height: 420px;
  }
  .pane-foot {
    display: flex;
    justify-content: space-between;
    padding: 6px 11px;
    font-size: 11px;
    color: var(--text-3);
  }

  /* Swarm tasks & worktrees */
  .meta-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(280px, 1fr));
    gap: 12px;
    margin-top: 14px;
  }
  .section-card {
    background: var(--bg-2);
    border: 1px solid var(--border-1);
    border-radius: var(--radius);
    padding: 12px 14px;
  }
  .section-card h3 {
    margin: 0 0 9px;
    font-size: 13.5px;
    font-weight: 700;
  }
  .meta-row {
    display: flex;
    justify-content: space-between;
    gap: 10px;
    padding: 7px 0;
    border-bottom: 1px solid var(--border-1);
  }
  .meta-row:last-child { border-bottom: none; }
  .meta-right { text-align: right; }
  .wt-item { padding: 4px 0; font-size: 12px; }

  /* Dispatch Log */
  .log-list { display: flex; flex-direction: column; gap: 8px; }
  .log-card {
    background: var(--bg-2);
    border: 1px solid var(--border-1);
    border-radius: var(--radius);
    padding: 11px 13px;
  }
  .log-head {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 8px;
    flex-wrap: wrap;
    margin-bottom: 6px;
  }
  .log-badges, .log-actions { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
  .log-task { font-weight: 600; font-size: 13.5px; word-break: break-word; }
  .log-detail { margin-top: 5px; font-size: 12px; }
  .ok-text { color: var(--success); }
  .err-text { color: var(--danger); }

  /* Badges & Pills */
  .pill {
    display: inline-flex;
    align-items: center;
    padding: 2px 8px;
    border-radius: 999px;
    font-size: 11px;
    font-weight: 700;
    text-transform: uppercase;
  }
  .pill-role-lead { background: rgba(56, 189, 248, 0.16); color: var(--role-lead); }
  .pill-role-worker1 { background: rgba(52, 211, 153, 0.16); color: var(--role-w1); }
  .pill-role-worker2 { background: rgba(192, 132, 252, 0.16); color: var(--role-w2); }
  .pill-role-shell { background: rgba(251, 191, 36, 0.16); color: var(--role-shell); }

  .badge {
    display: inline-flex;
    align-items: center;
    padding: 2px 7px;
    border-radius: 999px;
    font-size: 10.5px;
    font-weight: 700;
  }
  .badge-live { background: var(--accent-bg); color: var(--accent); }
  .badge-cmd { background: var(--bg-3); color: var(--text-2); font-family: var(--mono); }
  .badge-ok { background: var(--success-bg); color: var(--success); }
  .badge-warn { background: var(--warn-bg); color: var(--warn); }
  .badge-err { background: var(--danger-bg); color: var(--danger); }
  .badge-neutral { background: var(--bg-3); color: var(--text-2); }

  /* Diagnostics & Settings */
  .diag-table {
    width: 100%;
    border-collapse: collapse;
    font-size: 12.5px;
  }
  .diag-table td {
    padding: 7px 6px;
    border-bottom: 1px solid var(--border-1);
  }
  .diag-table td:first-child { color: var(--text-2); width: 42%; font-weight: 600; }

  .meter-track {
    width: 100%;
    height: 12px;
    background: var(--bg-1);
    border: 1px solid var(--border-1);
    border-radius: 999px;
    overflow: hidden;
    margin: 10px 0 6px;
  }
  .meter-fill {
    height: 100%;
    width: 0%;
    background: linear-gradient(90deg, #22c55e, #38bdf8, #f59e0b);
    transition: width 0.06s linear;
  }

  .field-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
    gap: 10px;
  }
  .field label {
    display: block;
    font-size: 11.5px;
    font-weight: 600;
    color: var(--text-2);
    margin-bottom: 4px;
  }
  .field input, .field select {
    width: 100%;
    background: var(--bg-1);
    border: 1px solid var(--border-1);
    border-radius: 8px;
    padding: 7px 9px;
    outline: none;
  }
  .field input:focus, .field select:focus { border-color: var(--accent); }

  .muted { color: var(--text-2); }
  .small { font-size: 11.5px; }
  code {
    font-family: var(--mono);
    background: var(--bg-3);
    padding: 1px 5px;
    border-radius: 4px;
    font-size: 11.5px;
  }

  .empty-box {
    text-align: center;
    padding: 32px 18px;
    background: var(--bg-2);
    border: 1px dashed var(--border-2);
    border-radius: var(--radius);
  }
  .empty-title { font-weight: 700; margin-bottom: 5px; }

  /* Full-screen Pane Expand Modal */
  .modal-backdrop {
    display: none;
    position: fixed;
    inset: 0;
    background: rgba(0, 0, 0, 0.65);
    align-items: center;
    justify-content: center;
    padding: 16px;
    z-index: 100;
  }
  .modal-backdrop.open { display: flex; }
  .modal-lg {
    background: var(--bg-1);
    border: 1px solid var(--border-1);
    border-radius: 12px;
    width: 100%;
    max-width: 980px;
    height: 86vh;
    display: flex;
    flex-direction: column;
    overflow: hidden;
  }
  .modal-head {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 10px;
    padding: 12px 15px;
    border-bottom: 1px solid var(--border-1);
  }
  .modal-head h2 { margin: 0; font-size: 15.5px; }
  .modal-term {
    flex: 1;
    margin: 0;
    padding: 13px 15px;
    background: #0b1120;
    color: #e2e8f0;
    font-family: var(--mono);
    font-size: 12px;
    line-height: 1.45;
    overflow: auto;
    white-space: pre-wrap;
    word-break: break-word;
  }
  .modal-send {
    display: flex;
    gap: 8px;
    padding: 10px 14px;
    border-top: 1px solid var(--border-1);
    background: var(--bg-2);
  }
  .modal-send input {
    flex: 1;
    background: var(--bg-1);
    border: 1px solid var(--border-1);
    border-radius: 8px;
    padding: 7px 10px;
    outline: none;
  }

  .toast {
    position: fixed;
    bottom: 18px;
    right: 18px;
    background: var(--text-1);
    color: var(--bg-1);
    padding: 8px 14px;
    border-radius: 8px;
    font-size: 12.5px;
    font-weight: 600;
    opacity: 0;
    pointer-events: none;
    transform: translateY(8px);
    transition: opacity 0.16s, transform 0.16s;
    z-index: 200;
  }
  .toast.visible { opacity: 1; transform: translateY(0); }
  .toast.error { background: var(--danger); color: #fff; }
</style>
</head>
<body>
  <div class="wrap">
    <header class="topbar">
      <div class="brand">
        <div class="brand-icon">&pi;</div>
        <div>
          <h1>
            Pi Swarm Voice
            <span class="status-pill status-warn" id="connStatusPill">Connecting...</span>
          </h1>
          <div class="brand-sub" id="captureAgeBadge">Loading swarm snapshot...</div>
        </div>
      </div>
      <div class="topbar-actions">
        <select class="refresh-select" id="autoRefreshSelect" title="Auto-refresh terminal wall">
          <option value="0">Auto: Off</option>
          <option value="2">Auto: 2s (Live)</option>
          <option value="5">Auto: 5s</option>
          <option value="15">Auto: 15s</option>
          <option value="30">Auto: 30s</option>
          <option value="60" selected>Auto: 60s</option>
        </select>
        <span class="muted small" id="refreshCountdown"></span>
        <button class="btn" id="freeModeToggleBtn" type="button" title="Server-enforced local Qwen only ($0)">Free Mode: OFF</button>
        <button class="btn" id="speakToggleBtn" type="button" title="Speak voice confirmation when status/dispatch is confirmed">Voice Confirm: ON</button>
        <button class="btn" id="refreshBtn" type="button">Refresh Wall</button>
        <button class="btn btn-new-project" id="newProjectBtn" type="button" title="Start a fresh project — wipe Lead (or all panes) context back to 0% without killing tmux">+ New Project</button>
        <button class="btn" id="startSwarmBtn" type="button">Start Swarm</button>
        <button class="btn" id="openWtWallBtn" type="button">Open WT Wall</button>
        <button class="btn" id="openWtTabsBtn" type="button">WT Tabs</button>
      </div>
    </header>

    <div class="banner banner-err" id="connErrorBanner" style="display:none;">
      <span id="connErrorText"></span>
      <span class="small">Manual PowerShell/tmux fallbacks still work below.</span>
    </div>

    <section class="telemetry-grid">
      <div class="tel-card">
        <div class="tel-label">WSL2 tmux Swarm</div>
        <div class="tel-val" id="telSwarmVal">...</div>
        <div class="tel-sub" id="telSwarmSub">Checking session...</div>
      </div>
      <div class="tel-card">
        <div class="tel-label">Windows Ollama (12 GB VRAM)</div>
        <div class="tel-val" id="telOllamaVal">...</div>
        <div class="tel-sub" id="telOllamaSub">Checking localhost:11434...</div>
      </div>
      <div class="tel-card">
        <div class="tel-label">Moonshot Kimi / Fallback</div>
        <div class="tel-val" id="telKimiVal">...</div>
        <div class="tel-sub" id="telKimiSub">Kimi -> Qwen 27B -> Qwen 9B</div>
      </div>
      <div class="tel-card">
        <div class="tel-label">Dispatch Log (Honest)</div>
        <div class="tel-val" id="telLogVal">0 / 0</div>
        <div class="tel-sub" id="telLogSub">Confirmed-only status</div>
      </div>
    </section>

    <section class="console-card">
      <div class="console-top">
        <div style="display:flex; align-items:center; gap:8px; flex-wrap:wrap;">
          <button class="btn btn-voice" id="voiceBtn" type="button">&#127908; Push to Talk</button>
          <div class="mode-switch" role="group" aria-label="Console dispatch mode">
            <button class="mode-switch-btn active" id="modeSingleBtn" data-cmode="single" type="button">Single Pane</button>
            <button class="mode-switch-btn" id="modeSwarmBtn" data-cmode="swarm" type="button">Swarm Task (Multi-Pane)</button>
          </div>
        </div>
        <div class="role-pills" id="singleRolePills" role="group" aria-label="Target pane routing">
          <button class="role-pill-btn active" data-target="auto" type="button">Auto Parse</button>
          <button class="role-pill-btn" data-target="lead" type="button">lead</button>
          <button class="role-pill-btn" data-target="worker1" type="button">worker1</button>
          <button class="role-pill-btn" data-target="worker2" type="button">worker2</button>
          <button class="role-pill-btn" data-target="worker3" type="button">worker3</button>
          <button class="role-pill-btn" data-target="shell" type="button">shell</button>
        </div>
      </div>
      <div class="voice-hint" id="voiceModeHint"><strong>Fallback (reliable):</strong> click the task box and press <code>Win+H</code> for Windows dictation. Push to Talk uses the browser mic, which the host frame may block — it is not proven working until a transcript appears in the box.</div>
      <div class="banner banner-info" id="voiceFeedbackBanner" role="status" aria-live="polite" style="margin-top:8px; margin-bottom:8px; font-weight:600;">Ready · Backend: Herdr (tmux fallback) · Model: Basalt Qwen4 ($0) · Whisper OFF while Basalt serving</div>

      <div class="swarm-opts-row" id="swarmOptsRow" style="display:none;">
        <label>Repo <code>~/code/</code><input id="swarmRepoInput" type="text" placeholder="auto-from-spec (e.g. swarm-test-stats)" style="width:200px;" /></label>
        <span class="badge badge-ok">Local · $0.00</span>
        <span class="muted small">Initializes a structured task without changing panes. Start planning from WSL.</span>
      </div>

      <div class="dispatch-row">
        <textarea id="dispatchInput" placeholder='Speak, press Win+H, or type: "worker one, run pytest and summarize failures" (Ctrl+Enter to dispatch)'></textarea>
        <button class="btn btn-primary" id="dispatchBtn" type="button">Dispatch</button>
      </div>

      <div class="banner banner-warn" id="destructiveGuard" style="display:none; margin-top:9px; margin-bottom:0;">
        <span><strong>Safety Read-Back:</strong> Detected destructive verb (<span id="destructiveReason"></span>). Confirm before sending?</span>
        <div style="display:flex; gap:6px;">
          <button class="btn btn-danger" id="confirmDestructiveBtn" type="button">Confirm Dispatch</button>
          <button class="btn" id="cancelDestructiveBtn" type="button">Cancel</button>
        </div>
      </div>

      <div class="console-controls">
        <div class="model-wrap">
          <select id="modelSelect" aria-label="Model routing and fallback chain"></select>
          <div class="muted small" id="modelHint"></div>
        </div>
      </div>

      <div class="parser-bar" id="parserPreview"></div>

      <details class="fallback-details">
        <summary>Manual Copy-Paste Fallback (PowerShell &amp; tmux)</summary>
        <div class="fallback-grid">
          <div class="code-box">
            <div class="code-box-head">
              <span>PowerShell (Windows)</span>
              <button class="mini-btn" id="copyFbPsBtn" type="button">Copy</button>
            </div>
            <pre id="fbPsPreview"></pre>
          </div>
          <div class="code-box">
            <div class="code-box-head">
              <span>tmux / WSL2 Bash</span>
              <button class="mini-btn" id="copyFbTmuxBtn" type="button">Copy</button>
            </div>
            <pre id="fbTmuxPreview"></pre>
          </div>
        </div>
      </details>
    </section>

    <nav class="tabs" role="tablist">
      <button class="tab-btn active" data-tab="wall" type="button">Terminal Wall</button>
      <button class="tab-btn" data-tab="live" type="button">Live Shells</button>
      <button class="tab-btn" data-tab="log" type="button">Dispatch Log <span class="tab-count" id="tabCountLog">0</span></button>
      <button class="tab-btn" data-tab="mic" type="button">Mic Diagnostics &amp; Win+H</button>
      <button class="tab-btn" data-tab="settings" type="button">Connection &amp; Windows Terminal</button>
    </nav>

    <section id="tab-wall">
      <div class="alert-banner alert-stale" id="staleCaptureBanner" style="display:none;">
        <div><strong>CAPTURE STALE:</strong> <span id="staleCaptureText">Snapshot is outdated — pane busy states suppressed until refreshed.</span></div>
        <button class="mini-btn" id="staleRefreshBtn" type="button">Refresh Now</button>
      </div>
      <div class="alert-banner alert-solo" id="leadSoloBanner" style="display:none;">
        <div><strong>LEAD SOLO &mdash; NOT SPREAD:</strong> <span id="leadSoloText"></span></div>
        <div style="display:flex; gap:6px;">
          <button class="mini-btn" id="soloOpenLeadBtn" type="button">Open Lead Live</button>
          <button class="mini-btn" id="soloSwitchSwarmBtn" type="button">Use Swarm Task Mode</button>
        </div>
      </div>
      <div class="plain-summary" id="plainSummaryText">Loading plain-text swarm summary...</div>
      <div class="job-card" id="activeJobCard" style="display:none;"></div>
      <div class="wall-toolbar">
        <span class="muted small">Dynamic tmux discovery (<code>@pi_role</code> + <code>wall</code> panes + <code>ops</code>). Capture age labeled everywhere &mdash; stale captures never show BUSY.</span>
        <button class="mini-btn" id="wallLayoutToggleBtn" type="button">Layout: Wide 1-Column</button>
      </div>
      <div class="wall-grid" id="wallGrid"></div>
      <div class="meta-grid" id="swarmMetaSection" style="display:none;">
        <div class="section-card">
          <h3>Active <code>.swarm/*.json</code> Task States</h3>
          <div id="swarmTasksList"></div>
        </div>
        <div class="section-card">
          <h3>Git Worktrees (<code>~/code/.worktrees</code>)</h3>
          <div id="swarmWorktreesList"></div>
        </div>
      </div>
    </section>

    <section id="tab-live" style="display:none;">
      <div class="live-shell-card">
        <div class="live-bar">
          <div class="live-roles" role="group" aria-label="Select live shell pane">
            <button class="live-role-btn" data-live-role="lead" type="button">lead</button>
            <button class="live-role-btn" data-live-role="worker1" type="button">worker1</button>
            <button class="live-role-btn" data-live-role="worker2" type="button">worker2</button>
            <button class="live-role-btn active" data-live-role="shell" type="button">shell</button>
            <button class="live-role-btn" data-live-role="ops" type="button">ops</button>
          </div>
          <div style="display:flex; align-items:center; gap:6px; flex-wrap:wrap;">
            <button class="btn btn-live-on" id="liveStreamToggleBtn" type="button">&#9679; LIVE</button>
            <select class="refresh-select" id="liveRateSelect" title="Live poll speed">
              <option value="1000">1.0s</option>
              <option value="1500" selected>1.5s</option>
              <option value="3000">3.0s</option>
              <option value="5000">5.0s</option>
            </select>
            <button class="mini-btn" id="livePollNowBtn" type="button">Poll Now</button>
            <button class="mini-btn" id="liveCopyBtn" type="button">Copy</button>
            <button class="mini-btn" id="liveOpenWtBtn" type="button">Open Native WT</button>
          </div>
        </div>
        <div class="live-meta-bar" id="liveMetaLine">Connecting to live tmux pane...</div>
        <pre class="live-term" id="liveShellTerm">Connecting...</pre>
        <div class="keys-bar">
          <span class="muted small" style="margin-right:4px;">Keys:</span>
          <button class="key-btn" data-key="Enter" type="button">Enter</button>
          <button class="key-btn" data-key="C-c" type="button">Ctrl-C</button>
          <button class="key-btn" data-key="C-d" type="button">Ctrl-D</button>
          <button class="key-btn" data-key="Escape" type="button">Esc</button>
          <button class="key-btn" data-key="Tab" type="button">Tab</button>
          <button class="key-btn" data-key="Up" type="button">&uarr;</button>
          <button class="key-btn" data-key="Down" type="button">&darr;</button>
          <button class="key-btn" data-key="y_enter" type="button">y&crarr;</button>
          <button class="key-btn" data-key="n_enter" type="button">n&crarr;</button>
          <button class="key-btn" data-key="C-l" type="button">Ctrl-L</button>
        </div>
        <form class="live-input-form" id="liveShellForm">
          <span class="live-prompt-label" id="livePromptLabel">shell &gt;</span>
          <input id="liveShellInput" type="text" autocomplete="off" placeholder="Type command or Pi prompt and press Enter (Up/Down for history)..." />
          <button class="btn btn-primary" type="submit">Send</button>
        </form>
      </div>
    </section>

    <section id="tab-log" style="display:none;">
      <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:10px; gap:8px; flex-wrap:wrap;">
        <div class="muted small">Honesty rule: status only becomes <strong>CONFIRMED</strong> after capturing the target tmux pane and verifying output.</div>
        <button class="mini-btn danger" id="clearLogBtn" type="button">Clear Log</button>
      </div>
      <div class="log-list" id="dispatchLogList"></div>
    </section>

    <section id="tab-mic" style="display:none;">
      <div class="meta-grid" style="margin-top:0;">
        <div class="section-card">
          <h3>Voice &amp; Frame Diagnostics</h3>
          <table class="diag-table">
            <tr><td>In iframe</td><td id="diagInFrame">...</td></tr>
            <tr><td>Frame allows microphone</td><td id="diagFrameAllow">...</td></tr>
            <tr><td>Permissions API state</td><td id="diagPermState">...</td></tr>
            <tr><td>SpeechRecognition API</td><td id="diagSpeechApi">...</td></tr>
            <tr><td>Secure context</td><td id="diagSecureCtx">...</td></tr>
            <tr><td>Speech locale chain</td><td id="diagLocale">...</td></tr>
          </table>
          <div style="margin-top:10px; display:flex; gap:8px; flex-wrap:wrap;">
            <button class="btn" id="recheckDiagBtn" type="button">Re-check Diagnostics</button>
            <button class="btn btn-winh" id="focusWinHBtn" type="button">Focus Box for Win+H</button>
          </div>
        </div>
        <div class="section-card">
          <h3>Test Microphone (Live Level Meter)</h3>
          <div class="muted small">Separates OS/iframe microphone permission from browser speech-service blocking.</div>
          <div class="meter-track"><div class="meter-fill" id="micLevelFill"></div></div>
          <div class="small muted" id="micTestStatus" style="margin-bottom:10px;">Idle</div>
          <button class="btn" id="micTestBtn" type="button">Test Microphone (Live Level Meter)</button>
          <div class="banner banner-warn" style="margin-top:12px; margin-bottom:0;">
            <span><strong>Frame limit note:</strong> Sandboxed plugin iframes often refuse browser mic access before Windows is asked. Pressing <code>Win+H</code> types directly at the OS level and works reliably on the Legion — treat it as the primary route, not a last resort. Local Whisper stays off while Basalt is serving, so do not rely on it for dictation.</span>
          </div>
        </div>
      </div>
    </section>

    <section id="tab-settings" style="display:none;">
      <div class="section-card" style="margin-bottom:12px;">
        <h3>Connection &amp; Swarm Settings</h3>
        <div class="banner banner-ok" id="settingsSavedBanner" style="display:none;"></div>
        <div class="banner banner-warn" id="sshNoticeBox" style="display:none;">
          <span><strong>SSH / Tailscale limit:</strong> Remote SSH dispatch over the tailnet requires prior Tailscale approval and key-based SSH auth. Switch to <strong>Local WSL2</strong> when running directly on the Legion.</span>
        </div>
        <form id="settingsForm">
          <div class="field-grid">
            <div class="field">
              <label for="setMode">Dispatch Transport Mode</label>
              <select id="setMode">
                <option value="local-wsl">Local WSL2 (Direct on Legion — no tailnet needed)</option>
                <option value="ssh-tailscale">SSH over Tailscale (Remote)</option>
              </select>
            </div>
            <div class="field">
              <label for="setDistro">WSL2 Distro</label>
              <input id="setDistro" type="text" placeholder="Ubuntu" />
            </div>
            <div class="field">
              <label for="setUser">WSL / SSH Username</label>
              <input id="setUser" type="text" placeholder="sumow" />
            </div>
            <div class="field">
              <label for="setSshHost">Tailscale / SSH Host</label>
              <input id="setSshHost" type="text" placeholder="gaming" />
            </div>
            <div class="field">
              <label for="setSession">tmux Session Name</label>
              <input id="setSession" type="text" placeholder="pi" />
            </div>
            <div class="field">
              <label for="setRefresh">Auto-Refresh Interval (seconds, 0 = off)</label>
              <input id="setRefresh" type="number" min="0" max="600" />
            </div>
            <div class="field">
              <label for="setRepo">Default WSL Repo Path (ext4)</label>
              <input id="setRepo" type="text" placeholder="~/code" />
            </div>
            <div class="field">
              <label for="setBudget">Task Budget Cap (USD)</label>
              <input id="setBudget" type="number" step="0.05" min="0" />
            </div>
            <div class="field">
              <label for="setBackend">Swarm Pane Backend</label>
              <select id="setBackend">
                <option value="herdr">Herdr (Default, with automatic tmux fallback)</option>
                <option value="tmux">tmux only (Force fallback)</option>
              </select>
            </div>
            <div class="field">
              <label for="setHerdrWorkspace">Herdr Workspace Label</label>
              <input id="setHerdrWorkspace" type="text" placeholder="pi-swarm" />
            </div>
            <div class="field">
              <label for="setBasalt">Basalt Local URL (Whisper OFF while serving)</label>
              <input id="setBasalt" type="text" placeholder="http://127.0.0.1:8080" />
            </div>
            <div class="field">
              <label for="setOllama">Windows Ollama URL</label>
              <input id="setOllama" type="text" placeholder="http://localhost:11434" />
            </div>
          </div>
          <div style="margin-top:12px; display:flex; justify-content:space-between; align-items:center; gap:8px; flex-wrap:wrap;">
            <span style="display:flex; align-items:center; gap:10px; flex-wrap:wrap;"><button class="btn btn-primary" id="saveSettingsBtn" type="submit">Save Connection Settings</button><span id="settingsSaveStatus" role="status" aria-live="polite" style="font-weight:700;"></span></span>
            <button class="btn btn-danger" id="killSwarmBtn" type="button">Stop tmux Session (kill-all)</button>
          </div>
        </form>
      </div>

      <div class="section-card">
        <h3>Windows Terminal Tab Opener</h3>
        <div class="muted small" style="margin-bottom:10px;">Open a live native Windows Terminal window attached to your WSL2 Ubuntu <code>pi</code> tmux session, or copy the PowerShell one-liner.</div>
        <div style="display:flex; gap:8px; flex-wrap:wrap; margin-bottom:10px;">
          <button class="btn btn-primary" id="openWtWallBtn2" type="button">Launch WT: 4-Pane Wall</button>
          <button class="btn" id="openWtTabsBtn2" type="button">Launch WT: Multi-Tab (Wall + Ops + Shell)</button>
        </div>
        <div class="fallback-grid">
          <div class="code-box">
            <div class="code-box-head">
              <span>PowerShell — 4-Pane Wall</span>
              <button class="mini-btn" id="copyWtWallBtn" type="button">Copy</button>
            </div>
            <pre id="wtWallCmdText"></pre>
          </div>
          <div class="code-box">
            <div class="code-box-head">
              <span>PowerShell — Multi-Tab (Wall + Ops + Shell)</span>
              <button class="mini-btn" id="copyWtTabsBtn" type="button">Copy</button>
            </div>
            <pre id="wtTabsCmdText"></pre>
          </div>
        </div>
      </div>
    </section>
  </div>

  <!-- Full-Screen Pane Expand Modal -->
  <div class="modal-backdrop" id="expandModal" role="dialog" aria-modal="true">
    <div class="modal-lg">
      <div class="modal-head">
        <div>
          <h2 id="expandTitle">Pane</h2>
          <div class="muted small" id="expandMeta"></div>
        </div>
        <div style="display:flex; gap:6px; flex-wrap:wrap;">
          <button class="mini-btn" id="expandRefreshBtn" type="button">Refresh</button>
          <button class="mini-btn" id="expandCopyBtn" type="button">Copy Snapshot</button>
          <button class="mini-btn danger" id="expandCtrlCBtn" type="button">Ctrl-C</button>
          <button class="mini-btn" id="expandCloseBtn" type="button">&times; Close</button>
        </div>
      </div>
      <pre class="modal-term" id="expandTerm"></pre>
      <form class="modal-send" id="expandSendForm">
        <input id="expandSendInput" type="text" placeholder="Send prompt or command directly to this pane..." />
        <button class="btn btn-primary" type="submit">Send</button>
      </form>
    </div>
  </div>

  <!-- New Project (Wipe Context) Modal -->
  <div class="modal-backdrop" id="newProjectModal" role="dialog" aria-modal="true" aria-labelledby="newProjectTitle">
    <div class="modal-sm">
      <div class="modal-head">
        <div>
          <h2 id="newProjectTitle">New Project &mdash; Fresh 0% Context</h2>
          <div class="muted small">Respawns Pi in-place without killing tmux or deleting files.</div>
        </div>
        <button class="mini-btn" id="newProjectCloseBtn" type="button">&times; Close</button>
      </div>
      <form id="newProjectForm">
        <div class="modal-body">
          <div class="muted small">Wipe accumulated conversation context so Lead (and optionally workers) start from scratch with 0% context usage. Git repos and commits on disk are untouched.</div>
          <label class="scope-option">
            <input type="radio" name="newProjectScope" value="lead" checked />
            <div>
              <strong>Lead only (recommended quick wipe)</strong>
              <div class="muted small">Wipes Lead's context to 0% immediately; keeps worker1, worker2, and shell as-is.</div>
            </div>
          </label>
          <label class="scope-option">
            <input type="radio" name="newProjectScope" value="all" />
            <div>
              <strong>All 4 wall panes (full clean slate)</strong>
              <div class="muted small">Wipes Lead, Worker1, Worker2, and Shell to 0% context and clears active swarm task state.</div>
            </div>
          </label>
          <div class="field">
            <label for="newProjectSlugInput">Optional Project Folder under <code>~/code/</code></label>
            <input id="newProjectSlugInput" type="text" placeholder="leave blank to stay in ~/code (e.g. my-new-app)" autocomplete="off" />
          </div>
        </div>
        <div class="modal-foot">
          <button class="btn" id="newProjectCancelBtn" type="button">Cancel</button>
          <button class="btn btn-primary" id="newProjectConfirmBtn" type="submit">Start Fresh (0% Context)</button>
        </div>
      </form>
    </div>
  </div>

  <div class="toast" id="toast"></div>

  <script>
${clientJs}
  </script>
</body>
</html>`;

fs.writeFileSync(path.join(distDir, "app.html"), html, "utf-8");
console.log("Built dist/server.js and dist/app.html (" + html.length + " bytes)");
