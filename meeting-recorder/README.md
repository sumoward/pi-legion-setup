# Meeting Recorder (Prompt 5)

Meeting + batch transcription against the local Whisper service. No cloud, no auto-send/publish.

## How it works

1. `WhisperProcessor` (`src/whisper-processor.ts`) reads an audio file and POSTs it as real
   binary `FormData` to `http://127.0.0.1:8765/v1/audio/transcriptions` with
   `model=large-v3`, `response_format=verbose_json`, `timestamp_granularities[]=word`.
   Connection and HTTP errors throw. There is no simulation or mock fallback in production code.
2. `OutputFormatter` produces Markdown, plain text, and proper SRT
   (`HH:MM:SS,mmm --> HH:MM:SS,mmm` cues, no WEBVTT header) from the word timestamps.
3. `BatchProcessor` scans watch folders, filters by audio extension, transcribes each file,
   and skips duplicates by MD5 content hash (`HashDedupeQueue`).
4. `ActionItemExtractor` extracts action items for human review; nothing is sent automatically.
   Local Qwen model name is `qwen3.5:9b` served by Ollama at `http://127.0.0.1:11434`.
5. Consent prompt runs before recording; diarisation is off unless licences are checked.

## Verify

```bash
npm install
npm run typecheck   # tsc --noEmit, zero errors expected
npm test            # behaviour tests; Whisper HTTP stubbed via injected fetch in tests only
npm run smoke -- <speech-audio-file>   # real POST to local Whisper; prints word timestamps,
                                       # elapsed time, realtime factor and a 1-hour estimate
```

The bundled `tests/test-audio.wav` is 2 seconds of silence, so use a real speech file for smoke.

## Status

Fixed directly by Muse on 18 Dec 2026 after repeated swarm false-completion claims.
Worker branch only; not merged to main until Brian approves.
