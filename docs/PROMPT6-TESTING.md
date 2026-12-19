# Prompt 6 Local Whisper Proxy Testing Guide

## Services

### Upstream (Fake) Service
- Location: `scripts/upstream_whisper.py`
- Port: 8765
- Purpose: Mock Whisper endpoint for unit testing proxy forwarding

### Proxy Service  
- Location: `scripts/whisper_proxy.py`
- Port: 8766 (configurable via --port)
- Authentication: Bearer token from env var `WHISPER_AUTH_TOKEN`

## Environment Setup

```bash
cd /home/sumow/code/.worktrees/pi-legion-setup/prompt6-local-fix-worker1

# Generate a valid token (at least 32 chars recommended)
export WHISPER_AUTH_TOKEN="$(head -c 32 /dev/urandom | xxd -p)"

# Start upstream service
python3 scripts/upstream_whisper.py --port 8765 &

# Start proxy service
python3 scripts/whisper_proxy.py --port 8766
```

## Testing Checklist

### Unit Tests (Pass)
- `python3 -m unittest tests/test_whisper_proxy.py`

### Integration Tests

1. **Health endpoint with valid auth**
   ```bash
   curl http://localhost:8766/health -H "Authorization: Bearer $WHISPER_AUTH_TOKEN"
   ```
   Expected: `{"status":"ok"}`

2. **Health endpoint without auth**  
   ```bash
   curl http://localhost:8766/health
   ```
   Expected: 401 Unauthorized

3. **Unknown path returns 404**
   ```bash
   curl http://localhost:8766/nonexistent
   ```
   Expected: 404 Not Found

4. **Forwarding test to upstream**
   ```bash
   curl -X POST -H "Authorization: Bearer $WHISPER_AUTH_TOKEN" \
        -d @test.wav http://localhost:8766/v1/audio/transcriptions
   ```

## Security Constraints Verified

- [x] Port 8765 reserved for upstream only
- [x] Only loopback IP (127.0.0.1) allowed
- [x] Token validation via HMAC.compare_digest (constant-time)
- [x] No cloud/Fal API usage
- [x] Max body size limit 50MiB
- [x] Unknown routes return 404

## Cleanup

```bash
pkill -f upstream_whisper.py
pkill -f whisper_proxy.py
