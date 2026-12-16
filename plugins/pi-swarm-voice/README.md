# Pi Swarm Voice (Antigravity Plugin)

Interactive voice and control dashboard skin for the **Pi Legion** local multi-agent coding swarm (`WSL2 Ubuntu tmux` + `Windows Ollama Qwen` + `Moonshot Kimi API` + `Windows Terminal` + `git worktrees`).

## Features

- **Voice / Win+H / Typed Dispatch**: Tap-to-speak Web Speech API (`en-IE -> en-GB -> en-US`) with automatic fallback to OS-level **Win+H** dictation when sandboxed iframes block microphone access.
- **Natural Window + Task Parsing**: Parses phrases like `"worker one, run the tests"` or `"lead: review the diff"` into `lead | worker1 | worker2 | shell`.
- **Cost-Aware Model Routing**: Per-dispatch model selection including `fallback/builder` (`Kimi K3.1 Pro -> Qwen 27B -> Qwen 9B`), `fallback/free` (`Qwen 27B -> Qwen 9B`), or individual cloud/local tiers.
- **4-Pane Terminal Wall**: Point-in-time `tmux capture-pane` snapshots for `lead`, `worker1`, `worker2`, and `shell` with full-screen Expand modal, quick-send, Ctrl-C interrupt, and configurable auto-refresh.
- **Honest Confirmed-Only Dispatch Log**: Only marks a dispatch `CONFIRMED` after re-capturing the target pane; includes one-click copy-paste PowerShell and tmux fallback commands for every dispatch.
- **Mic Diagnostics & Level Meter**: Live frame/permission diagnostics plus Web Audio microphone level test.
- **Connection Settings & Windows Terminal Opener**: Switch between `Local WSL2` (direct on the Legion) and `SSH / Tailscale` (requires tailnet approval), plus one-click Windows Terminal 4-pane wall or multi-tab launcher.

## Building

```powershell
bun install
bun run build
```
