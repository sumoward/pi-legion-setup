#!/bin/bash
# Prompt 6: start the authenticated Whisper proxy (local/Tailscale only).
# The proxy itself refuses 0.0.0.0/LAN/public binds and requires
# WHISPER_AUTH_TOKEN (>=32 chars) from the environment.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WHISPER_PROXY_HOST="${WHISPER_PROXY_HOST:-127.0.0.1}"
WHISPER_PROXY_PORT="${WHISPER_PROXY_PORT:-8766}"
UPSTREAM_URL="${UPSTREAM_URL:-http://127.0.0.1:8765}"
exec python3 "${SCRIPT_DIR}/../../scripts/whisper_proxy.py" \
  --host "${WHISPER_PROXY_HOST}" --port "${WHISPER_PROXY_PORT}" --upstream "${UPSTREAM_URL}"
