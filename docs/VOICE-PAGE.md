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

From the repository root in Legion WSL, run
`python3 swarm-history/server.py` and open
[http://127.0.0.1:8790/voice](http://127.0.0.1:8790/voice) in Chrome
outside Muse. Port `8792` is the build ledger’s default.

Record → Stop & transcribe → check text → Send to swarm. Audio is
16 kHz mono WAV, forwarded only to local Whisper, never stored.
Dispatch is Herdr-aware: the role (lead|worker1|worker2|worker3|shell) is
resolved in the Herdr `pi-swarm` workspace first. If that workspace exists
but lacks the selected role, dispatch refuses rather than sending to tmux.
Tmux is a fallback only when Herdr or its swarm workspace is unavailable.
The page reports which backend and pane received the text. The Dry-run check
button resolves the destination without sending. Voice POST endpoints are loopback-only:
on a non-loopback bind they are refused (403), so dispatch is never
unauthenticated off-loopback.

Requests are also checked against cross-site and DNS-rebinding attacks:
`Host` must be `localhost`, `127.0.0.1`, `[::1]`, the exact `--host`
address, a Tailscale Serve MagicDNS FQDN (`<node>.<tailnet>.ts.net`, when
bound on loopback), or an explicit `--allow-host` / `SWARM_ALLOWED_HOSTS`
entry (403 otherwise). A voice POST that sends `Origin` must match either
this server's own loopback origin and port, or the same Tailscale Serve
`https://` host and port (`--allow-host` entries match exact host and port).
`dispatch` and `new-project` need `Content-Type: application/json`;
`transcribe` needs `audio/*` or `application/octet-stream` (415 otherwise).
With curl, set it with `-H`.

Clear any multi-line draft at the lead's Pi prompt before selecting
**New Project**. After confirmation, it clears the current input line and
sends Pi's `/new` command only to the lead, regardless of the selected dispatch
target. The action appears in the activity log; check the lead pane for the fresh conversation.
Workers and the unsent transcript are unchanged.
The larger transcript and scrollable activity panes sit side by side on
wide screens and stack on narrow screens.

## Whisper while Basalt holds the GPU

GPU Whisper (:8765, CUDA) cannot co-reside with Basalt Qwen4
(~424 MiB VRAM free). Run the same service on CPU instead — zero VRAM,
large-v3-turbo int8, ~4.5 s for a 3 s clip on the Legion.
`LegionWhisperCpu.cmd` in the Windows Startup folder does this at sign-in.
To start it by hand:

```bash
cd /mnt/c/Users/sumow/.gemini/antigravity/scratch/legion-local-ai/whisper-service
WSLENV=WHISPER_DEVICE:WHISPER_COMPUTE_TYPE:WHISPER_PORT \
WHISPER_DEVICE=cpu WHISPER_COMPUTE_TYPE=int8 WHISPER_PORT=8766 \
setsid ./.venv/Scripts/python.exe server.py --cpu > /tmp/whisper-cpu.log 2>&1 < /dev/null &
```

Note: WSL environment variables do not reach Windows executables
without `WSLENV` — without it the service starts on CUDA :8765.

The voice page asks both :8765 (GPU) and :8766 (CPU), uses the first that
is up, and shows which one answered. If neither is up it says so plainly and Win+H
into the transcript box still works.

## Feedback states (2026-12-22)

The default is **worker3** if present, otherwise **lead**, then the first
available role in `worker1`, `worker2` order. The shell is never selected
as the default. The page shows a state badge
(idle / recording / transcribing / ready / sending / sent / failed),
a persistent confirmation after a real send (`✓ Sent to worker3 via
herdr pane … at HH:MM:SS`), and a timestamped activity log underneath
(recording on/off, transcribing, transcript ready, sending, sent,
failed). Whisper status refresh no longer overwrites the confirmation.
Replies appear in the target swarm pane; the page does not receive
replies, and says so.
