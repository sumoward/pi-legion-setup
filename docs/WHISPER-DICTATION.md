# Local Whisper Dictation (`127.0.0.1:8765`) + Hold-to-Talk

> **On the Legion today** Basalt fills the graphics card, so Whisper runs on the processor at
> `127.0.0.1:8766`. The hotkey works the same; short clips take about 5 to 9 seconds. The
> speeds, memory figures and `:8765` commands below are for GPU Whisper, which only runs when
> Ollama is the model server.

Pi Legion includes a **100% local, zero-cloud, CUDA-accelerated Whisper service** (`faster-whisper large-v3-turbo`) paired with a **Windows hold-to-talk hotkey** (`Right Ctrl` or `F13`, `Esc` to cancel) that works across **Pi Swarm Voice**, **Windows Terminal (`tmux`)**, **editors**, **browsers/Gmail**, and **Muse** — and is directly reachable from **WSL2 Ubuntu** over mirrored localhost networking.

---

## 1. Why Local Whisper Beats `Win+H` & Cloud Dictation for Pi Legion

| Capability | Local Whisper (`127.0.0.1:8765` + Hotkey) | Windows `Win+H` / Built-In Speech | Cloud Dictation Apps |
|---|---|---|---|
| **Domain & Name Accuracy** | **`5.28` corrections / 100 words** (`94.7%` strict accuracy; `7.8x` fewer edits) | `41.20` corrections / 100 words (mangles `tmux`, `Ollama`, `Qwen`, `Kimi`, Irish names) | Good, but requires cloud upload |
| **Privacy & Cost** | **100% offline/local, zero disk audio, \$0/mo** | Cloud-assisted by default | \$10–\$15/mo + sends audio off-device |
| **Speed (Warm GPU)** | **`0.254 s`** on 10s clip (`39.4x` real-time); `~0.5–0.7 s` E2E paste | ~0.4–1.0 s + frequent timeouts | Network round-trip |
| **Terminal / `tmux` / WebView Safety** | **Strips all `\r`/`\n` (never auto-sends)** + `ClipboardAll()` save/restore | Frequently fails in WebViews/`tmux` | Varies |
| **Shared Infrastructure** | Standard OpenAI `/v1/audio/transcriptions` API shared by Windows + WSL2 | UI typing only | Locked to vendor app |

### Custom Vocabulary & Hot-Reloading Replacements
- **`glossary.txt`**: Passes a concise `initial_prompt` glossary (`Pi swarm`, `tmux`, `Ollama`, `Qwen`, `Kimi`, `Omarchy`, `Muse`, plus custom proper nouns) into `faster-whisper` decoding.
- **`replacements.json`**: Hot-reloaded post-processor (longest-phrase-first regex) that fixes recurring phonetic or spacing variants immediately on save without restarting the server.

---

## 2. How It Was Set Up (Windows 11 + Smart App Control + WSL2)

```mermaid
flowchart LR
    Mic["Windows Mic\n(Blue Snowball / Realtek)"] --> AHK["AutoHotkey v2.0.34\nHold RCtrl / F13 | Esc Cancel\n(winmm.dll RAM PCM)"]
    AHK -->|"POST 127.0.0.1:8765\n(zero temp files)"| Whisper["Windows Whisper Service\nfaster-whisper large-v3-turbo\nCUDA float16 (~1.6–1.8 GiB VRAM)"]
    WSL["WSL2 Ubuntu / Pi Swarm\n(networkingMode=mirrored)"] -->|"http://127.0.0.1:8765"| Whisper
    Whisper -->|"Single-line text\n(no Enter/newlines)"| Paste["ClipboardAll Save -> Paste -> Restore"]
```

### Architecture & Supply-Chain Choices
1. **Windows-Native Service (`127.0.0.1:8765`):**
   - Windows owns the physical microphone endpoints (`Blue Snowball` / `Realtek`) whereas WSL2 has no PulseAudio capture sources.
   - Because `.wslconfig` uses `networkingMode=mirrored`, WSL2 Ubuntu reaches `http://127.0.0.1:8765` directly with **zero firewall rules** and **zero LAN/public exposure** (`0.0.0.0` is hard-blocked in code).
2. **Windows 11 Smart App Control Compatibility:**
   - Uses pinned Python `faster-whisper==1.2.1` + `ctranslate2==4.9.3` (CUDA `float16` on Blackwell `sm_120`) + `onnxruntime==1.32.0` (Silero VAD with `min_speech_duration_ms=80` so short opening commands like `"Shell,"` or `"Lead,"` are not clipped).
   - Registers Ollama's signed NVIDIA CUDA 12/13 runtime DLLs (`%LOCALAPPDATA%\Programs\Ollama\lib\ollama\cuda_v12|v13`) instead of installing a duplicate multi-GB CUDA Toolkit.
   - Uses a pure-`numpy` WAV decoder (`<1 ms`) plus OS-signed **Windows Media Foundation** (`mfplat.dll` / `mfreadwrite.dll`) for compressed audio — avoiding unsigned `PyAV` FFmpeg DLLs blocked by Smart App Control.
3. **Pinned Model Revision & Hash:**
   - `dropbox-dash/faster-whisper-large-v3-turbo` pinned to revision `0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf` (`model.bin` SHA-256 `e76620f83d5f5b69efd3d87e3dc180c1bd21df9fbebacfd4335e5e1efcc018da`), verified against `model-manifest.json`.
4. **Hold-to-Talk Hotkey (`AutoHotkey v2.0.34`, User Scope):**
   - Captures 16 kHz mono 16-bit PCM directly in RAM via `winmm.dll` (`waveInOpen` / `waveInStart`).
   - **Hold `Right Ctrl`** (`>=240 ms`; quick taps and `RCtrl+<Key>` chords pass through normally) or **`F13`**; press **`Esc`** while holding to abort with zero HTTP POST and zero clipboard touch.
   - Strips all `\r`/`\n` characters before pasting so dictating into `tmux`, Pi Swarm Voice, or chat boxes **never triggers an accidental `Enter` / auto-send**.
5. **Non-Admin Reboot Autostart:**
   - Two user-scope `.cmd` launchers in `%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\` (`LegionWhisperService.cmd` -> windowless `pythonw.exe` watchdog, and `LegionWhisperDictation.cmd` -> `AutoHotkey64.exe`) bring both components back automatically ~2–3 seconds after Windows login.
   - **Since 2026-12-29:** `LegionWhisperService.cmd` exits unless it is passed `gpu`, which only `scripts/backend_profile.py` does when it switches to Ollama. GPU Whisper cannot share the GPU with Basalt. At login `LegionWhisperCpu.cmd` starts the CPU copy on `127.0.0.1:8766` instead (`server.py --cpu`; the flag tells profile switches to leave it running). The hotkey tries `:8765`, then `:8766`.

---

## 3. How It Plays Nicely with 12 GB VRAM (`RTX 5070 Ti` + Ollama)

On Windows 11 WDDM with an external monitor, desktop compositing uses `~1.25 GiB`, leaving **`~10.45 GiB` usable VRAM** out of `12,227 MiB` physical VRAM.

| Mode / Workload | Resident GPU Engines | Measured Total GPU Used | Free VRAM Headroom | Co-Residency Verdict |
|---|---|---|---|---|
| **Whisper Alone** | `large-v3-turbo` (`float16`) | `2,697–3,086 MiB` (`1,597–1,845 MiB` delta) | `8,859–9,248 MiB` | Instant `<0.3s` dictation |
| **Mode A (Everyday Swarm)** | **`Ollama qwen3.5:9b` (`6.12 GiB`, 32K ctx) + `Whisper large-v3-turbo`** | **`10,062 MiB` / `12,227 MiB`** | **`1,883 MiB` (`1.84 GiB`)** | **100% VRAM, zero CPU spill** |
| **Heavy (`qwen3.8:27b` or Big Engines)** | `qwen3.8:27b` alone (`8.55 GiB` VRAM + `10.41 GiB` RAM) | `11,479 MiB` / `12,227 MiB` | `466 MiB` | **Unload Whisper first** |

### Instant On-Demand VRAM Yielding (No Service Stop Needed)
- **Before loading `qwen3.8:27b` (or larger local models):**
  ```powershell
  Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8765/admin/unload"
  # Drops Whisper VRAM delta to 0 MiB (~10.4 GiB free) in <0.2s
  ```
- **Restore Whisper into VRAM (`~1.7 s`):**
  ```powershell
  Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8765/admin/load"
  ```
- **Check live health, VRAM delta, and WSL2 connectivity:**
  ```powershell
  Invoke-RestMethod -Uri "http://127.0.0.1:8765/health"
  ```
  ```bash
  # From WSL2 Ubuntu (via mirrored localhost)
  curl -fsS http://127.0.0.1:8765/health
  ```
