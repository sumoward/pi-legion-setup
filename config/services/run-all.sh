#!/bin/bash
# Prompt 6: start the authenticated Whisper proxy (local/Tailscale only).
# The proxy itself refuses 0.0.0.0/LAN/public binds and requires
# WHISPER_AUTH_TOKEN (>=32 chars) from the environment.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WHISPER_PROXY_HOST="${WHISPER_PROXY_HOST:-127.0.0.1}"
WHISPER_PROXY_PORT="${WHISPER_PROXY_PORT:-8766}"
UPSTREAM_URL="${UPSTREAM_URL:-http://127.0.0.1:8765}"
token="${WHISPER_AUTH_TOKEN:-}"
if (( ${#token} < 32 )); then
  echo "Error: WHISPER_AUTH_TOKEN env var must be set (>=32 chars)" >&2
  exit 2
fi

octet='(0|[1-9][0-9]?|1[0-9]{2}|2[0-4][0-9]|25[0-5])'
bind_host="^(127[.]${octet}|100[.](6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7]))[.]${octet}[.]${octet}$"
if [[ "$WHISPER_PROXY_HOST" != localhost && ! "$WHISPER_PROXY_HOST" =~ $bind_host ]]; then
  echo "Error: WHISPER_PROXY_HOST must be IPv4 loopback, localhost or a Tailscale CGNAT /10 address" >&2
  exit 2
fi

exec python3 "${SCRIPT_DIR}/../../scripts/whisper_proxy.py" \
  --host "${WHISPER_PROXY_HOST}" --port "${WHISPER_PROXY_PORT}" --upstream "${UPSTREAM_URL}"
