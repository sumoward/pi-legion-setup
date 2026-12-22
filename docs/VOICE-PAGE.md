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
Dispatch is Herdr-aware: the role (lead|worker1|worker2|worker3|shell) is
resolved in the active Herdr pi-swarm workspace first; tmux is only a
fallback when Herdr is unavailable, and the page reports which
backend/pane received the text. The Dry-run check button resolves the
destination without sending. Voice POST endpoints are loopback-only:
on a non-loopback bind they are refused (403), so dispatch is never
unauthenticated off-loopback.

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

## Feedback states (2026-12-22)

Default target is **worker3**. The page shows a state badge
(idle / recording / transcribing / ready / sending / sent / failed),
a persistent confirmation after a real send (`✓ Sent to worker3 via
herdr pane … at HH:MM:SS`), and a timestamped activity log underneath
(recording on/off, transcribing, transcript ready, sending, sent,
failed). Whisper status refresh no longer overwrites the confirmation.
Replies appear in the target swarm pane; the page does not receive
replies, and says so.
