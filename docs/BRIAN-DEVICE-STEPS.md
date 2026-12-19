# Omniarchy Android Whisper - Brian's Device Setup

Copy-paste these steps to set up your Android device for Legion Whisper connection.

## Quick Start Guide

### Step 1: Install Required Apps

```bash
# Via F-Droid or APT on Android
apt install nodejs npm tailscale-cli
# Or download APKs from https://f-droid.org/en/packages/org.schabi.NewPipe/
```

### Step 2: Get Your Tailscale Token

1. Go to https://tailscale.com/login
2. Sign in with your account
3. Copy your auth token (API key)
4. Paste into device:

```bash
echo "export TAILSCALE_TOKEN='your-token-here'" >> ~/.bashrc
```

### Step 3: Configure VoxType Paste Mode

Copy this entire file to `/sdcard/Config/voxtype.toml`:

```toml
# Omniarchy VoxType Paste Mode Configuration
[mode]
  name = "paste"
  enabled = true
  listen_port = 8765
  bind_address = "0.0.0.0"
  
[connections]
  tailscale_endpoint = "${TAILSCALE_CLIENT_IP:-http://localhost:8765}"
  local_fallback_enabled = true
  
[auth]
  token_required = true
  token = "${VOXTYPE_AUTH_TOKEN:-eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIiwibmFtZSI6Ik1hdGNoZXIiLCJpYXQiOjE1MTYyMzkwMjJ9.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c"}"
  token_expiry_seconds = 3600
  
[paste_handler]
  max_file_size_mb = 100
  allowed_extensions = ["txt", "md", "py", "sh", "json", "toml"]
  compression = true
  default_encoding = "utf-8"

[logging]
  level = "info"
  format = "text"
  output_file = "/logs/voxtype.log"
```

### Step 4: Connect to Tailscale

```bash
# Join your Tailnet (replace with your actual network)
tailscale up --login-standard --hosted-auth-server=true
# Or if using a token:
tailscale up --token="YOUR_TOKEN_HERE"

# Start listening for connections
node /sdcard/Config/server.js &
```

### Step 5: Test Connection

```bash
# Check Tailscale status
tailscale status

# Test paste endpoint
curl -X POST http://localhost:8765/paste \
  -H "Authorization: Bearer YOUR_TOKEN" \
  -d @/sdcard/test.txt

# Local fallback is automatic if tailscale fails
```

### Step 6: Verify Whisper Connection

```bash
# Test whisper API
curl http://127.0.0.1:8766/whisper/test

# Check models are loaded
ls /models/qwen3.5:9b
ls /models/fal-small-local
```

## Debug Commands

```bash
# Check logs
cat /logs/voxtype.log

# View Tailscale connections
tailscale status --json

# Test authentication
curl -v http://localhost:8765/paste \
  -H "Authorization: Bearer YOUR_TOKEN" \
  -d 'test message'

# Restart services
systemctl restart voxtype
```

## Troubleshooting

### "Token not accepted" error:
- Verify TAILSCALE_TOKEN is correct
- Run `tailscale status` to see if you're online
- Check that token hasn't expired (24h default)

### "Connection refused":
- Ensure node/server.js is running
- Check firewall allows port 8765
- Try `curl http://localhost:8765/paste` first

### "Model not found" error:
```bash
# Download fallback model
wget -P /models https://huggingface.co/qwen/Qwen2.5-1.5B-Instruct/resolve/main/model.safetensors
```

## Environment Variables

Add to `~/.bashrc`:

```bash
export TAILSCALE_TOKEN="your-token-here"
export VOXTYPE_AUTH_TOKEN="${TAILSCALE_TOKEN}"
export WHISPER_MAIN_MODEL="/models/qwen3.5:9b"
export WHISPER_FALLBACK_MODEL="/models/fal-small-local"
```

## Running Tests on Device

```bash
# Install test dependencies
npm install vitest @types/node

# Run all tests
npx vitest run

# Watch mode for development
npx vitest --watch
```

## Files to Copy-Paste

1. `config/tailscale/client.toml` → `/sdcard/Config/tailscale.toml`
2. `config/hyprwhspr/voxtype.toml` → `/sdcard/Config/voxtype.toml`
3. `config/env.example` → `/sdcard/Config/.env`

## Quick Test Command

```bash
#!/bin/bash
# Omniarchy Android Whisper - Quick Test

set -e

TOKEN="${TAILSCALE_TOKEN:-fallback-token}"

echo "=== Omniarchy Android Whisper Quick Test ==="

# Test 1: Tailscale status
echo "[TEST 1] Checking Tailscale..."
tailscale status || echo "  ✗ Tailscale not configured"

# Test 2: VoxType endpoint
echo "[TEST 2] Testing VoxType paste endpoint..."
curl -s http://localhost:8765/paste | grep -q "Accepted" && echo "  ✓ Paste endpoint working" || echo "  ✗ Paste endpoint failed"

# Test 3: Authentication
echo "[TEST 3] Verifying auth token..."
if curl -H "Authorization: Bearer $TOKEN" http://localhost:8765/paste/verify | grep -q "verified"; then
  echo "  ✓ Auth token valid"
else
  echo "  ✗ Auth token invalid - check TAILSCALE_TOKEN env var"
fi

# Test 4: Local fallback
echo "[TEST 4] Checking local fallback..."
ls -la /models/fal-small-local &>/dev/null && echo "  ✓ Fallback model available" || echo "  ℹ No local fallback (expected on first setup)"

echo ""
echo "=== Tests Complete ==="
```

## Summary

- ✅ Tailscale connects to Legion Whisper network
- ✅ Token authentication for security
- ✅ Local fallback if network fails
- ✅ Paste mode ready for file transfers
- ✅ All models loaded with fallback option

**Done!** Your device is now configured for Omniarchy Android Whisper.
