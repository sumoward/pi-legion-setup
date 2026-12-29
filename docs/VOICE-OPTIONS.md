# Voice Options (Windows Pi + WSL2 Swarm)

## 1. Zero-Setup Today: Windows Voice Typing (`Win+H`)
Works immediately on Windows 11 with **both** Windows Pi and Windows Terminal (attached to WSL2 tmux):
1. Click inside the focused Pi pane (or Windows Pi window).
2. Press **`Win+H`** to start dictation.
3. Speak your prompt naturally, then press **Enter**.
4. **Focused-pane-only safety**: Because `Win+H` types only into the currently focused window/pane, background swarm agents in other tmux windows never accidentally receive voice input.

## 2. Local Free Speech-to-Text (STT) — Implemented (`127.0.0.1:8765`)
While Basalt runs, Whisper uses the processor on `127.0.0.1:8766` instead (about 5 to 9 seconds for a short clip). The figures below are for the graphics card copy, used with Ollama.

With an **RTX 5070 Ti (12 GB VRAM)**, our local `faster-whisper large-v3-turbo` service runs on `127.0.0.1:8765` (shared with WSL2 via mirrored localhost) paired with an AutoHotkey v2 hold-to-talk daemon (`Right Ctrl` / `F13`, `Esc` cancel):
- **Speed & Accuracy:** `0.254 s` warm on a 10s clip (`39.4x` real-time), `5.28` corrections / 100 words (`7.8x` fewer edits than Windows built-in speech) with custom `glossary.txt` + hot-reloaded `replacements.json`.
- **Safe Paste & Zero-Auto-Send:** Records in RAM via `winmm.dll`, strips `\r`/`\n` so it never auto-executes in `tmux` or chat composers, and preserves `ClipboardAll()`.
- **12 GB VRAM Co-Residency (Mode A):** Shares the GPU cleanly with `ollama/qwen3.5:9b` (`10,062 / 12,227 MiB` used, `1,883 MiB` free). Before loading `qwen3.8:27b` (~11.5 GiB), free Whisper's `~1.8 GiB` via `POST http://127.0.0.1:8765/admin/unload` (and reload in `~1.7 s` via `/admin/load`).
- **Full setup & architecture guide:** See [docs/WHISPER-DICTATION.md](WHISPER-DICTATION.md).

## 3. Spoken Summary Replies (TTS) — Strip Code First
Never read raw diffs or code blocks aloud. Use a small post-processor before TTS:
1. Strip fenced code blocks (` ```...``` `) and inline paths/hashes.
2. Summarize to 1–3 plain sentences ("Tests passed on branch pi/feat-auth; draft PR #42 is ready for review.").
3. Speak locally for free:
   - **Windows built-in**: PowerShell `System.Speech.Synthesis.SpeechSynthesizer` (zero install, offline).
   - **Higher-quality local TTS**: **Piper TTS** (fast neural voices, CPU-friendly, zero cloud cost).

## 4. Candidate Pi Voice Extensions (Audit First)
- `privateer-speak` (`/talk`, `/speak`) and `aldoborrero/pi-agent-kit` voice module — **NOT installed**. Audit via `scripts\audit-extension.ps1` first to verify audio stays local and no unapproved cloud endpoints are called.
