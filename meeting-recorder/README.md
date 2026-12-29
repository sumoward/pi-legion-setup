# Meeting Recorder (Prompt 5)

Meeting + batch transcription against the local Whisper service. No cloud, no auto-send/publish.

## How it works

1. `WhisperProcessor` (`src/whisper-processor.ts`) reads an audio file and POSTs it as real
   binary `FormData` to `http://127.0.0.1:8765/v1/audio/transcriptions` with
   `model=large-v3` (override with `MEETING_WHISPER_MODEL`), `response_format=verbose_json`,
   and `timestamp_granularities[]=word`. If you set `WHISPER_URL`, use a trusted local
   endpoint. If the request to the default address fails, the CPU copy on `:8766` is tried.
   Timeouts and HTTP errors are rejected. So are redirects and connection failures on an address you set.
2. `OutputFormatter` produces Markdown, plain text, and proper SRT
   (`HH:MM:SS,mmm --> HH:MM:SS,mmm` cues, no WEBVTT header) from the word timestamps.
3. `BatchProcessor` scans watch folders and filters by audio extension. When enabled,
   content-hash deduplication skips repeated clips before uploading to Whisper.
   When calling `MeetingRecorderSystem`, set `MEETING_HASH_DEDUPE_ENABLED=true` to enable
   deduplication. After successful transcription, each clip is written as
   `<audio-filename>.md`, `.srt`, and `.txt` in the configured output directory. If
   any file already exists, the new set gets a shared numeric suffix such as `.2`
   before the output extension. With
   multiple watch folders, outputs are grouped in `watch-1`, `watch-2`, and so on.
   A failed transcription rejects the batch rather than reporting partial success.
   The standalone `processTranscriptForOutput` helper writes
   `<audio-filename>.md` with word timestamps to the supplied directory
   (the current directory by default).
4. `ActionItemExtractor` detects action items using text patterns for human review.
   It does not call Qwen, Ollama, or any other model. Nothing is sent automatically.
5. Before sending each recording to Whisper, interactive runs name the file and ask
   whether all participants consent. No, an empty answer, EOF, or a timeout prevents
   upload and stops the batch, but transcripts already approved and transcribed are
   saved. For non-interactive runs, set `MEETING_TRANSCRIPTION_CONSENT=yes` only for
   audio that participants have already consented to transcribe. This gate covers
   transcription, not audio capture.

## Verify

```bash
npm install
npm run typecheck   # tsc --noEmit, zero errors expected
npm test            # behaviour tests; Whisper HTTP stubbed via injected fetch in tests only
npm run smoke -- <speech-audio-file>   # real POST to local Whisper; prints word timestamps,
                                       # elapsed time, realtime factor and a 1-hour estimate
```

Run the smoke test in an interactive terminal with a consented speech file.
The bundled `tests/test-audio.wav` is two seconds of silence and cannot
verify word timestamps.

## Status

The Prompt 5 transcription fix is on main (merge `1dccbeb`). The automated suite uses
a stubbed Whisper response; live consent, capture and transcription still require host verification.
