# Pi Swarm Voice page (local, outside the Muse frame)

## Why

Native tap-to-speak inside the Pi Swarm Monitor space is refused by
Muse's host frame: the embedded space gets no microphone delegation, so
`getUserMedia`/SpeechRecognition fail instantly with no prompt, however
correct Windows microphone settings are. Artifact code cannot grant
itself that permission, and no microphone-permission declaration exists
for spaces. Win+H dictation works because OS dictation types into the
focused box, bypassing the frame; it stays the in-space fallback.

## The working route

Open in Chrome on the Legion (outside Muse):

    http://127.0.0.1:8792/voice

(Once merged, the dashboard serves the same page at
`http://127.0.0.1:8790/voice`.)

Record → Stop & transcribe → check text → Send to swarm. Audio is
16 kHz mono WAV, forwarded only to local Whisper, never stored.
Dispatch runs `~/pi-swarm.sh send <lead|worker1|worker2|shell> <text>`;
the Dry-run check button validates without sending.

## Whisper while Basalt holds the GPU

GPU Whisper (:8765, CUDA) cannot co-reside with Basalt Qwen4
(~424 MiB VRAM free). Run the same service on CPU instead — zero VRAM,
large-v3-turbo int8, ~4.5 s for a 3 s clip on the Legion:

```bash
cd /mnt/c/Users/sumow/.gemini/antigravity/scratch/legion-local-ai/whisper-service
WSLENV=WHISPER_DEVICE:WHISPER_COMPUTE_TYPE:WHISPER_PORT \
WHISPER_DEVICE=cpu WHISPER_COMPUTE_TYPE=int8 WHISPER_PORT=8766 \
setsid ./.venv/Scripts/python.exe server.py > /tmp/whisper-cpu.log 2>&1 < /dev/null &
```

Note: WSL environment variables do not reach Windows executables
without `WSLENV` — without it the service starts on CUDA :8765.

The voice page tries :8765 (GPU) first, then :8766 (CPU), and shows
which one answered. If neither is up it says so plainly and Win+H
into the transcript box still works.
