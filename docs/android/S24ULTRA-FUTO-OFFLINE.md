# Android S24 Ultra FUTO - Offline Small.en + Token Auth Configuration

## Overview

This configuration enables offline-first AI processing on Android S24 Ultra (FUTO variant) with:
- **Local/Offline small English models** (small.en via Ollama-compatible endpoints)
- **Token-only authentication** (no secrets committed to repo)
- **Record-to-Legion integration** for Whisper voice transcription
- **Android-specific optimizations** (storage, caching, permissions)

## Architecture

```
┌─────────────────┐     ┌──────────────────┐     ┌─────────────────┐
│ Android S24 Ul. │────>│ Local Ollama/    │────>│ Legion Whisper   │
│ FUTO            │     │ Proxy Endpoint   │     │ (Token Auth)     │
└─────────────────┘     └──────────────────┘     └─────────────────┘
         │                    │                        │
         ▼                    ▼                        ▼
    Recording           Transcription             Response
        │                  │                         │
        └──────────────────┴─────────────────────────┘
```

## Quick Start

### 1. Prerequisites

- Android S24 Ultra with root/adb access or sideloaded app
- Ollama server running (local or remote endpoint)
- API token for authentication (set in TOKEN env var)

### 2. Setup Steps

```bash
# 1. Clone and prepare
git clone <repo> /sdcard/Download/prompt6
cd /sdcard/Download/prompt6

# 2. Copy config (from Legion main repo if needed)
cp -r /path/to/config/* /sdcard/Download/prompt6/config/

# 3. Create .env file (DO NOT COMMIT)
cp .env.example.s24ultra /sdcard/Download/prompt6/.env
vi /sdcard/Download/prompt6/.env  # Set TOKEN value here

# 4. Download model
curl -L https://ollama.ai/library/qwen3.5:9b > qwen3.5:9b.gguf
ollama serve qwen3.5:9b &

# 5. Start service
chmod +x /sdcard/Download/prompt6/run.sh
./run.sh &
```

### 3. Environment Variables

| Variable | Required | Description |
|----------|----------|-------------|
| `TOKEN` | **Yes** | Authentication token for API access |
| `OLLAMA_URL` | Yes | Ollama endpoint (local: http://127.0.0.1:11434) |
| `FAL_KEY` | Yes | Fal.ai key for Whisper STT service |

**Security**: Only `TOKEN` should be set in environment. All other values are derived or use defaults.

## Configuration Files

### `/config/models.s24ultra.json`
- Primary model: `qwen3.5:9b` (small.en)
- Voice STT: `faster-whisper:base-english` via Fal.ai
- Fallback routing enabled
- Android-specific storage paths

### `/config/record-to-legion.yaml`
- Recording format, sample rate, bitrate settings
- Token auth configuration
- Legion integration endpoints
- Android permissions (RECORD_AUDIO, READ_MEDIA_AUDIO)

## Usage Patterns

### Voice Dictation to Code Generation

```bash
# Record audio → Transcribe → Generate code
./scripts/record-to-legion.sh "Record: implement fibonacci" > /sdcard/Download/prompt6/output.py

# View result
cat /sdcard/Download/prompt6/output.py
```

### Batch Processing

```bash
# Process multiple recordings
find /sdcard/Download/prompt6/recordings -name "*.flac" | \
  xargs ./scripts/process-batch.sh
```

## Offline Mode

To run completely offline:
1. Download `qwen3.5:9b.gguf` to local storage
2. Configure `OLLAMA_URL` to point to local endpoint
3. Use cached/locally hosted model weights

### Caching Strategy

- Cache limit: 2GB (`cache_limit_mb`: 2048)
- Storage rotation: oldest recordings moved to archive after 7 days
- Model weights cached in `/sdcard/Download/prompt6/cache/models/`

## Security

- ✅ Token-only authentication (no secrets in code)
- ✅ Environment variables required for execution
- ✅ Protected paths deny `.env`, `.pi/auth.json`, `*.pem`, `*.key`
- ❌ Never commit `.env` or token files to git
- ❌ No hardcoded API keys in repository

## Troubleshooting

### Model not loading
```bash
# Check Ollama is running
curl http://127.0.0.1:11434/api/tags

# Pull model if missing
ollama pull qwen3.5:9b
```

### Token auth failure
- Verify `TOKEN` is set in environment
- Check expiration date of token
- Regenerate token if expired

### Recording permission errors
```bash
# Grant permissions manually (Android 12+)
adb shell pm grant com.prompt6 RECORD_AUDIO
adb shell pm grant com.prompt6 READ_MEDIA_AUDIO
```

## File Structure

```
/sdcard/Download/prompt6/
├── config/                    # Model routing, fallback configs
│   ├── models.s24ultra.json
│   └── record-to-legion.yaml
├── docs/android/              # Android-specific documentation
│   └── S24ULTRA-FUTO-OFFLINE.md
├── scripts/                   # Processing scripts
├── recordings/                # Audio recordings (FLAC/OPUS)
├── cache/                     # Model weights, temporary files
├── .env                       # User-specific (gitignored)
└── run.sh                     # Startup script
```

## License

MIT. No external dependencies require attribution.
