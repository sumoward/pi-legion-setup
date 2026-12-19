# Usage Examples: Android S24 Ultra FUTO Offline Setup

## Example 1: Basic Recording to Whisper Transcription

```bash
#!/bin/bash
# record-to-transcribe.sh - Record audio and transcribe using Whisper

RECORDING_DIR="/sdcard/Download/prompt6/recordings"
OUTPUT_DIR="/sdcard/Download/prompt6/transcripts"

mkdir -p "$RECORDING_DIR" "$OUTPUT_DIR"

# Record to file (using Android media recorder or mic)
recorder_record --output "$RECORDING_DIR/${NOW:-%Y%m%d_%H%M%S}.flac" \
    --duration 30s \
    --sample-rate 48000

# Transcribe with token-authenticated Whisper
transcribe_audio "$RECORDING_DIR/*.flac" \
    --endpoint "${LLM_ENDPOINT:-http://127.0.0.1:11434}" \
    --model "whisper-fal" \
    --token "$TOKEN" \
    --output-format json \
    --output "$OUTPUT_DIR"

echo "Transcription complete: $OUTPUT_DIR/*.txt"
```

## Example 2: Code Generation from Voice Prompt

```bash
#!/bin/bash
# voice-to-code.sh - Speak code requirements, get implementation

PROMPT_FILE="/sdcard/Download/prompt6/prompts/user-prompt.txt"
CODE_OUTPUT="/sdcard/Download/prompt6/generated"

mkdir -p "$CODE_OUTPUT"

# Record your prompt
echo "Speak your coding request..."
while true; do
    read -p "Press Enter when done speaking, or Ctrl+C to cancel... " < /dev/tty
    break
done

# Process with small.en model
generate_from_prompt \
    --input "$PROMPT_FILE" \
    --model "qwen3.5:9b" \
    --endpoint "${OLLAMA_URL}" \
    --token "$TOKEN" \
    --output "$CODE_OUTPUT/$(basename $PROMPT_FILE).py" \
    --max-tokens 2048

echo "Generated code saved to: $CODE_OUTPUT"
```

## Example 3: Batch Process Multiple Recordings

```bash
#!/bin/bash
# process-batch.sh - Transcribe all recordings in a directory

RECORDINGS_DIR="${1:-/sdcard/Download/prompt6/recordings}"
OUTPUT_PREFIX="${2:-transcript_}"

find "$RECORDINGS_DIR" -name "*.flac" | \
while read recording; do
    basename=$(basename "$recording" .flac)
    
    echo "Processing: $basename"
    
    whisper_transcribe \
        --input "$recording" \
        --output "${OUTPUT_PREFIX}${basename}.txt" \
        --model "small.en" \
        --token "$TOKEN" \
        --timeout 60s
    
    # Archive old recordings (older than 7 days)
    if [ $(stat -c %Y "$recording") -lt $(( $(date +%s) - 604800 )) ]; then
        mv "$recording" /sdcard/Download/prompt6/archive/
    fi
done

echo "Batch processing complete."
```

## Example 4: Monitor Service Status

```bash
#!/bin/bash
# monitor-service.sh - Check Ollama and Whisper service health

OLLAMA_URL="${OLLAMA_URL:-http://127.0.0.1:11434}"

echo "=== Service Health Check ==="

# Check Ollama model availability
echo -n "Ollama tags: "
curl -s "$OLLAMA_URL/api/tags" | jq -r '.[].name' 2>/dev/null || echo "Ollama not responding"

# Verify token auth works
echo -n "Token validation: "
curl -s -H "Authorization: Bearer $TOKEN" \
     "$OLLAMA_URL/api/tags" > /dev/null 2>&1 && \
    echo "✓ Valid" || \
    echo "✗ Invalid/Expired"

# Check model loading status
echo -n "Active models: "
curl -s "$OLLAMA_URL/api/tags" | jq -r '.[].name' 2>/dev/null

echo "=== Health check complete ==="
```

## Example 5: Quick Start from CLI

```bash
#!/bin/bash
# quickstart.sh - One-command setup and run

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

echo "Android S24 Ultra FUTO Offline Setup"
echo "====================================="

# Set up environment source
if [ -f "$SCRIPT_DIR/.env" ]; then
    source "$SCRIPT_DIR/.env"
    echo "✓ Loaded .env (TOKEN authenticated)"
else
    echo "✗ .env not found. Copy .env.example.s24ultra to .env and set TOKEN."
    exit 1
fi

# Validate required vars
if [ -z "$TOKEN" ]; then
    echo "✗ TOKEN environment variable is required!"
    exit 1
fi

# Start Ollama if not running
ollama serve qwen3.5:9b &
OLLAMA_PID=$!
echo "✓ Ollama started (PID: $OLLAMA_PID)"

# Wait for service ready
sleep 10

# Run main loop
exec "$SCRIPT_DIR/run.sh"
```

## Example 6: Emergency Stop & Cleanup

```bash
#!/bin/bash
# stop-and-cleanup.sh - Graceful shutdown of offline services

STOP_SIGNAL="SIGINT"
TARGET_PIDS="$OLLAMA_PID $WHISPER_PID"

echo "Stopping services..."

for pid in $TARGET_PIDS; do
    if kill -0 "$pid" 2>/dev/null; then
        kill "$pid"
        echo "Stopped process: $pid"
    fi
done

# Clear transient cache
rm -rf /sdcard/Download/prompt6/temp/* \
      /sdcard/Download/prompt6/cache/*.tmp \
      2>/dev/null || true

echo "Cleanup complete. Files saved in: /sdcard/Download/prompt6/"
```

## Example 7: Manual Model Download (Offline)

```bash
#!/bin/bash
# download-models.sh - Fetch models when online, cache for offline use

MODELS_DIR="/sdcard/Download/prompt6/cache/models"
mkdir -p "$MODELS_DIR"

echo "Downloading small.en model (qwen3.5:9b)..."
wget -O "$MODELS_DIR/qwen3.5:9b.gguf" \
    "https://ollama.ai/library/qwen3.5:9b/download" \
    --continue

echo "Model cached at: $MODELS_DIR/qwen3.5:9b.gguf"
echo "Size: $(du -h "$MODELS_DIR/qwen3.5:9b.gguf" | cut -f1)"

echo "Run 'ollama serve' with local path to use offline"
```

## Example 8: Configuration Validation

```bash
#!/bin/bash
# validate-config.sh - Check config files for errors

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

CONFIG_FILES=(
    "$SCRIPT_DIR/config/models.s24ultra.json"
    "$SCRIPT_DIR/config/record-to-legion.yaml"
)

echo "Validating configuration files..."

for file in "${CONFIG_FILES[@]}"; do
    if [ -f "$file" ]; then
        echo "✓ $file exists"
        
        # Validate JSON
        if [[ "$file" == *.json ]]; then
            python3 -c "import json; json.load(open('$file'))" 2>/dev/null && \
                echo "  ✓ Valid JSON" || \
                echo "  ✗ Invalid JSON"
        fi
        
        # Validate YAML
        if [[ "$file" == *.yaml ]]; then
            python3 -c "import yaml; yaml.safe_load(open('$file'))" 2>/dev/null && \
                echo "  ✓ Valid YAML" || \
                echo "  ✗ Invalid YAML"
        fi
    else
        echo "✗ $file not found"
    fi
done

echo "Validation complete."
```

## API Endpoints Reference

### Ollama (Small.en LLM)
- `POST /api/generate` - Text completion
- `POST /api/chat` - Chat messages  
- `GET /api/tags` - List loaded models
- `DELETE /api/delete` - Remove model from memory

### Whisper (STT via Fal.ai)
- `POST /v1/transcriptions` - Audio transcription
- Supports: FLAC, OPUS, WAV, MP3
- Returns JSON with text and confidence scores

## Best Practices

1. **Always source .env**: Never hardcode tokens in scripts
2. **Cache model weights**: Download once, use offline indefinitely
3. **Archive old recordings**: Prevent storage bloat on SD card
4. **Validate config first**: Run `validate-config.sh` before deploying
5. **Monitor token expiry**: Set refresh reminder at 20% of validity

## Support

- Check OVERNIGHT-LOG.md for recent issues
- Review SAFETY-EXTENSIONS.md for security policies  
- See REBOOT-RECOVERY-CHECKLIST.txt for crash recovery
