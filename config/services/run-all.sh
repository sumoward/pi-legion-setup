#!/bin/bash
# Omniarchy Android Whisper - Run All Services Script

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONFIG_DIR="${SCRIPT_DIR}"
ENV_FILE="${CONFIG_DIR}/.env"

# Source environment if exists
if [ -f "${ENV_FILE}" ]; then
    export $(cat "${ENV_FILE}" | grep -v '^#' | xargs)
fi

echo "=== Omniarchy Android Whisper Services ==="
echo "Checking configurations..."

# Start Tailscale client
if command -v tailscale &> /dev/null; then
    echo "Starting Tailscale..."
    if [ ! -f "${TAILSCALE_TOKEN:-}" ]; then
        echo "ERROR: TAILSCALE_TOKEN not set. Copy paste the token from config/env.example"
        exit 1
    fi
    tailscale up --token="${TAILSCALE_TOKEN:-}" --auth-mode=token
else
    echo "Tailscale not installed - skipping"
fi

# Start VoxType Paste Mode Server
echo "Starting VoxType Paste Mode Server..."
VOXTYPE_HOST="${VOXTYPE_HOST:-0.0.0.0}"
VOXTYPE_PORT="${VOXTYPE_PORT:-8765}"
VOXTYPE_AUTH_TOKEN="${VOXTYPE_AUTH_TOKEN:-fallback-token-12345}"

echo "  Listening on ${VOXTYPE_HOST}:${VOXTYPE_PORT}"
echo "  Token: ${VOXTYPE_AUTH_TOKEN}"
node "${SCRIPT_DIR}/../../extensions/voxtype/server.js" &
VOXTYPE_PID=$!

# Start Legion Whisper API Server (local fallback)
echo "Starting Legion Whisper Fallback..."
python3 -m http.server 8766 --bind 127.0.0.1 &
LEGION_PID=$!

echo ""
echo "=== Services Started ==="
echo "  VoxType:   http://${VOXTYPE_HOST}:${VOXTYPE_PORT}/paste"
echo "  Legion API: http://127.0.0.1:8766/whisper"
echo "  Tailscale: tailscale status"
echo ""
echo "Press Ctrl+C to stop all services"

# Wait for interrupt
trap "kill ${VOXTYPE_PID} ${LEGION_PID} 2>/dev/null; echo 'Services stopped'" INT TERM

# Keep running
sleep infinity