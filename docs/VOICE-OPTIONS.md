# Voice Options (Windows Pi + WSL2 Swarm)

## 1. Zero-Setup Today: Windows Voice Typing (`Win+H`)
Works immediately on Windows 11 with **both** Windows Pi and Windows Terminal (attached to WSL2 tmux):
1. Click inside the focused Pi pane (or Windows Pi window).
2. Press **`Win+H`** to start dictation.
3. Speak your prompt naturally, then press **Enter**.
4. **Focused-pane-only safety**: Because `Win+H` types only into the currently focused window/pane, background swarm agents in other tmux windows never accidentally receive voice input.

## 2. Local Free Speech-to-Text (STT) — Phase 2 Upgrade
With an **RTX 5070 Ti (12 GB VRAM)**, local Whisper runs near-instantly and keeps voice audio 100% private on-device:
- **`faster-whisper` or `whisper.cpp` (CUDA)**: Use `distil-large-v3` or `medium.en` (~1.5–3 GB VRAM).
- **Push-to-talk hotkey**: Bind a single key (e.g. F9 or Ctrl+Space) to record while held, transcribe locally, and paste into the active tmux pane (`tmux send-keys -t pi`).
- **VRAM note**: If `qwen3.8:27b` is loaded in Ollama (~11 GB VRAM), run Whisper on CPU (`int8`, Ryzen 9 9955HX 16-core is plenty fast for short voice prompts) to avoid evicting the LLM from VRAM.

## 3. Spoken Summary Replies (TTS) — Strip Code First
Never read raw diffs or code blocks aloud. Use a small post-processor before TTS:
1. Strip fenced code blocks (` ```...``` `) and inline paths/hashes.
2. Summarize to 1–3 plain sentences ("Tests passed on branch pi/feat-auth; draft PR #42 is ready for review.").
3. Speak locally for free:
   - **Windows built-in**: PowerShell `System.Speech.Synthesis.SpeechSynthesizer` (zero install, offline).
   - **Higher-quality local TTS**: **Piper TTS** (fast neural voices, CPU-friendly, zero cloud cost).

## 4. Candidate Pi Voice Extensions (Audit First)
- `privateer-speak` (`/talk`, `/speak`) and `aldoborrero/pi-agent-kit` voice module — **NOT installed**. Audit via `scripts\audit-extension.ps1` first to verify audio stays local and no unapproved cloud endpoints are called.
