# Pi Swarm Voice — Muse space as voice interface to the WSL Pi swarm

Built 16 December 2026. **Pi Swarm Voice** is a Muse web space (full-stack artifact, slug `pi-swarm-voice`) — not a Pi extension and not a Windows app. It is the voice/control layer; Pi in WSL2 is the execution layer. Brian talks to Muse / the space, and watches the swarm work in tmux on the Legion.

## Why this shape

- Pi has no built-in voice, sub-agents, permissions or MCP; tmux in WSL2 gives one Pi per window with visible state.
- Muse already has voice chat, the user's context, and Tailscale access to the Legion, so it is the natural dispatcher — no separate always-on service to maintain on Windows.
- The space gives a persistent, glanceable surface (dispatch log, terminal wall) that a voice call alone cannot.

## Architecture

```text
Brian (voice / Win+H dictation / typing)
  -> Pi Swarm Voice space (Muse)
       parse: "<window>, <task>"  e.g. "worker one, run the tests"
       windows: lead | worker1 | worker2 | shell  (tmux session `pi`)
       model chain selectable per dispatch
  -> dispatch record (queued -> sent -> confirmed/failed, never faked)
  -> Muse agent: SSH over Tailscale to WSL Ubuntu on the Legion
       tmux send-keys to pi:<window>  (+ /model switch first if requested)
       tmux capture-pane for every window on the way back
  -> terminal wall in the space: real pane snapshots, running command,
     active marker, capture age; Expand = full-screen pane
  -> also: copy-paste PowerShell to open one Windows Terminal window
     with a live tab per swarm window on the Legion screen
```

Key honesty rules baked in: the log only says "confirmed" after Muse has seen the pane; snapshots are refreshed captures, not a live stream, and the app says so; every dispatch also carries exact clean copy-paste PowerShell/tmux commands as a manual fallback.

## Voice input and the microphone frame limit

In-app browser speech recognition is refused inside Muse's sandboxed frame before Windows is ever asked — which is why correct Windows microphone privacy settings made no difference and no permission prompt appeared. The app now:

- starts recognition directly on tap (an earlier mic "preflight" spent the tap and raced capture),
- detects whether the host frame allows microphone access and shows a Voice diagnostics readout (in-frame, frame-allows-microphone, permission state, recognition support, secure context),
- on a promptless refusal, switches permanently to **Windows dictation (Win+H)** as the big primary button — OS-level typing into the task box that bypasses the frame block entirely,
- offers a "Test microphone" live level meter to separate mic permission from speech-service blocking, and falls back en-IE -> en-GB/en-US.

Win+H is verified working on the Legion. A later option is local Whisper in WSL for app-independent speech-to-text.

## Dispatch over SSH / Tailscale

- Legion WSL Ubuntu user `sumow`, tmux session `pi`, windows `lead/worker1/worker2/shell`.
- Muse reaches the Legion over the tailnet (gaming host) and SSHes into WSL; the first tailnet connection needs Brian's approval, and the WSL username is stored in the space's Connection settings (save shows an explicit "Saved" banner — an earlier build saved correctly but rendered confirmation off-screen).
- One SSH call captures all panes (`tmux capture-pane -S -200` per window); auto-refresh is 1 minute, with manual "Refresh terminal view".
- No secrets in the space or this repo: the Moonshot key lives only in the Windows `MOONSHOT_API_KEY` environment variable, referenced as `$MOONSHOT_API_KEY` in Pi `models.json`.

## Model chain and roles

Selectable per dispatch, designed chain **Kimi K3.1 Pro -> Qwen 27B -> Qwen 9B** (`@erikenz/pi-model-fallback`, virtual model `fallback/builder`, 30-minute cooldown on 429/quota/balance/overload; install audit-first, pending at time of writing).

Sensible routing on 12 GB VRAM (one local model resident at a time):

| Window | Role | Model |
|---|---|---|
| lead | plan, review, hard debug | Kimi K3.1 Pro (advisor gates, not every edit) |
| worker1 | executor | Qwen 9B (fits GPU, fast, free) |
| worker2 | reviewer / heavy / offline | Qwen 27B (spills to RAM; queue, don't parallel with 9B) |
| shell | tests, git, logs | none |

One Windows Ollama serves both Windows Pi and WSL Pi; no second Ollama in WSL.

## Safety

Audit every Pi extension before `pi install` (packages run with user permissions); Purpose Gate + Tilldone + Damage Control first, permission system before unattended runs; git checkpoint before dispatch; budget cap per task; no auto-merge/push; destructive verbs need read-back confirmation.

## Status / not yet proven

Space built and probe-verified (parsing, queueing, save feedback, diagnostics, terminal wall rendering). End-to-end SSH dispatch to the real swarm is the first live test ("Check status" / Refresh) once the tailnet approval is granted. Enhancements roadmap: `.swarm/*.json` task state, real git worktrees per agent, cost meter, hash-diff snapshots, advisor-flow (Qwen executes, Kimi gates).
