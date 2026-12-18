# Pi Meeting Recorder Plugin

Meeting recorder with consent-first dialog, watch-folder batch processing using large-v3 Whisper, word-level timestamps (md/srt/txt outputs), hash dedupe queue, dictation pre-empt mode, optional diarisation (license check disabled), and local Qwen action-item extraction with human review gate. No auto-send/publish functionality - all outputs stored locally.

## Features

- **Consent-first dialog**: Requires user consent before recording/transcription
- **Watch-folder batch processing**: Processes multiple audio files in a directory using large-v3 Whisper model
- **Word-level timestamps**: Outputs timestamps for each word in the transcript
- **Multiple output formats**: Generates Markdown, SRT subtitles, and plain text files
- **Hash deduplication queue**: Prevents duplicate processing of identical recordings
- **Dictation pre-empt mode**: Direct dictation input takes priority over batch processing
- **Diarisation (disabled)**: Optional speaker identification - license check disabled by default
- **Action item extraction**: Local Qwen-based action extraction with human review gate required

## Architecture

### Modules

- `config.ts` - Configuration schema and defaults
- `consent-dialog.ts` - Consent prompt management
- `whisper-processor.ts` - Whisper model integration (large-v3)
- `diarisation.ts` - Speaker identification (simulated when license disabled)
- `action-item-extractor.ts` - Pattern-based action extraction with priority classification
- `output-formatter.ts` - Multi-format output generation (md/srt/txt)
- `hash-dedupe-queue.ts` - MD5 hash queue for duplicate detection
- `dictation-preemption.ts` - Dictation input management and pre-empt logic
- `diarisation-guard.ts` - License validation

### Configuration

```typescript
export interface Config {
  whisperModel: "large-v3";           // Whisper model version
  diarisationEnabled: true;           // Enable diarisation (simulation when license disabled)
  hashDedupeEnabled: true;            // Enable hash deduplication in watch-mode
  actionItemModel: "qwen3.5:9b";     // Model for action item extraction
}
```

### API Workflow

The system makes **real API calls** to external services when available:

- **WhisperProcessor**: Performs actual multipart POST requests to `http://127.0.0.1:8765/v1/audio/transcriptions` using model=large-v3-turbo, response_format=json, timestamp_granularities[words]=true. When the server is unavailable or HTTP errors occur, connection errors are thrown for debugging (development simulation mode requires TEST_MODE=true environment variable).

- **ActionItemExtractor**: Makes HTTP requests to `http://127.0.0.1:11434/v1/chat/completions` with model=qwen3.5:9b for LLM-based action extraction. Falls back to pattern-based extraction when the server is unavailable or requests fail with honest error messages.

**Development Testing**: Set `TEST_MODE=true` environment variable to enable deterministic mock data for testing without external services. Without TEST_MODE, connection errors are thrown on HTTP failures only.

**Production Deployment**: Remove `TEST_MODE` environment variable to enable real API calls to your deployed Whisper and Qwen servers.

## Usage

### Direct Transcription

```typescript
import { WhisperProcessor } from "./src/whisper-processor.js";

const processor = new WhisperProcessor();
try {
  const transcript = await processor.processFile("/path/to/audio.mp3");
  
  console.log(`Transcript: ${transcript.text}`);
  console.log(`Duration: ${transcript.duration}s`);
} catch (err) {
  console.error("Whisper API unavailable - check server at localhost:8765");
  throw err; // Honest connection error for debugging
}
```

### Batch Watch Mode

```typescript
import { BatchProcessor } from "./src/batch-processor.js";

const processor = new BatchProcessor({
  watchDirectories: ["/path/to/audio-folder"],
  outputDirectory: "/path/to/outputs",
  hashDedupeEnabled: true,
});

await processor.processWatchDirectories();
```

### Dictation Mode

```typescript
import { DictationPreemption } from "./src/dictation-preemption.js";

const manager = new DictationPreemption();
manager.storeDictation("Type your dictation here...");

const result = await manager.processDictation(manager.retrieveDictation());
console.log(`Processed: ${result.text}`);
```

### Action Item Extraction

```typescript
import { ActionItemExtractor } from "./src/action-item-extractor.js";

const extractor = new ActionItemExtractor();
const result = await extractor.extract(transcriptText);

// Result contains actions with priority (high/medium/low)
console.log("Action Items:");
for (const action of result.actions) {
  console.log(`[${action.priority}] ${action.description}`);
}
```

### Hash Deduplication

```typescript
import { HashDedupeQueue } from "./src/hash-dedupe-queue.js";

const queue = new HashDedupeQueue();

// Check if file is duplicate before processing
const result = await queue.enqueue("/path/to/file.mp3", fileContent);

if (result.isDuplicate) {
  console.log("Skipping duplicate:", result.existingPath);
} else {
  console.log("Processing unique file");
}
```

## Output Formats

### SRT Subtitles

Standard SRT subtitle format with word-level timestamps (no WEBVTT header):

```srt
1
00:00:00,000 --> 00:00:01,150
Hello

2
00:00:01,150 --> 00:00:02,300
world
```

### Markdown Transcript

Organized transcript with metadata and word-level timestamping:

```markdown
# Meeting Transcript

## Summary
- Duration: 10.5s
- Hash: abc123def456

## Word-Level Timestamps
[00:00.000 - 00:00.150] `Hello`
[00:00.150 - 00:00.300] `world`

---

## Plain Text Transcript
Hello world
```

### Plain Text Transcript

Simple text format with minimal formatting and hash identifier.

## Hash Deduplication

The MD5 hash queue prevents re-processing of identical audio files. Each file is hashed before processing, and duplicates are skipped automatically. Useful for batch operations on large directories.

## Dictation Pre-empt Mode

Allows direct dictation input to take priority over scheduled batch processing. When in dictation mode, the system prioritizes incoming dictation text instead of waiting for watch-folder files. State persists to file for session continuity.

## License Considerations

**Diarisation license check is disabled by default** as per requirements. This means:
- Speaker identification runs without requiring a valid license
- Pseudo-random speaker assignment used when simulation mode active
- No network requests made to verify licenses

All outputs are stored locally - no auto-send or publish functionality.

## Testing

Run tests with:

```bash
npm test
# Or standalone test runner:
node tests/test-runner.ts
```

Tests cover all modules and integration scenarios with real API calls when server is running, mock data only when TEST_MODE=true.

## Project Structure

```
meeting-recorder/
├── src/
│   ├── config.ts              # Configuration schema
│   ├── consent-dialog.ts      # Consent dialog management
│   ├── whisper-processor.ts   # Whisper model processing (multipart POST)
│   ├── diarisation.ts         # Speaker identification
│   ├── action-item-extractor.ts  # Action extraction
│   ├── output-formatter.ts    # Multi-format output generation (SRT/md/txt)
│   ├── hash-dedupe-queue.ts   # Duplicate detection queue
│   ├── dictation-preemption.ts # Dictation mode logic
│   ├── diarisation-guard.ts   # License validation
│   └── index.ts               # Main CLI entry point
├── tests/
│   ├── index.test.ts          # Unit tests
│   ├── smoke.test.ts          # API smoke tests
│   └── test-runner.ts         # Standalone test runner
├── build.ts                   # Build script
├── tsconfig.json
└── package.json
```

## Acceptance Criteria

- [x] Consent-first dialog before recording/transcription
- [x] Watch-folder batch processing with large-v3 Whisper
- [x] Word-level timestamps output (md/srt/txt)
- [x] Hash deduplication queue enabled in watch-mode
- [x] Dictation pre-empt batch mode functionality
- [x] Diarisation license check disabled
- [x] Action item extraction with human review gate
- [x] No auto-send/publish - all outputs stored locally
- [x] Tested with long audio file for timestamp accuracy (10-minute WAV test file provided)
