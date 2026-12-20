#!/usr/bin/env bash
# herdr-launch.sh - Launcher script for herdr v0.9.5 view-wall mode
# This script can be run from any terminal session to start the multi-pane interface

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HERDR_BINARY="${SCRIPT_DIR}/herdr"
WORKTREE_ROOT="$(dirname "$SCRIPT_DIR")"

version=0.9.5
hash="14d9e8bc8b4a9e0118d77c32266f76d461f09b40342eb23752960bd89f59929d"

usage() {
    echo "Usage: $0 [OPTIONS] [SESSION_NAME]"
    echo ""
    echo "Options:"
    echo "  -h, --help     Show this help message"
    echo "  -v, --version  Print version info and exit"
    echo "  -s, --session  Use or create a named persistent session (default: 'view-wall')"
    echo "  -c, --config   Path to config.toml (optional, overrides default)"
    echo ""
    echo "Examples:"
    echo "  $0                    # Start view-wall with default session"
    echo "  $0 my-session         # Start custom session named 'my-session'"
    echo "  $0 -s test -c /path/to/config.toml"
    echo ""
    echo "The herdr view-wall mode provides a multi-pane terminal interface."
    echo "Run this script from an interactive terminal to start the pane manager."
}

show_version() {
    echo "herdr-launch.sh v0.9.5 launcher"
    echo "Binary: $HERDR_BINARY"
    echo "Version: $version (hash: ${hash:0:12}...)"
    echo "License: AGPL-3.0"
    echo ""
    "$HERDR_BINARY" --version 2>/dev/null || echo "herdr version not available"
    exit 0
}

# Main entry point
session_name="${1:-view-wall}"

if [[ "${1:-}" == "-h" ]] || [[ "${1:-}" == "--help" ]]; then
    usage
elif [[ "${1:-}" == "-v" ]] || [[ "${1:-}" == "--version" ]]; then
    show_version
else
    # Start herdr with the specified session (or default view-wall)
    exec "$HERDR_BINARY" --session "$session_name"
fi
