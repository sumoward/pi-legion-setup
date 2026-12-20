#!/usr/bin/env bash
# herdr-launch.sh - Launcher script for herdr v0.9.5 view-wall mode
# This script can be run from any terminal session to start the multi-pane interface

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HERDR_BINARY="${SCRIPT_DIR}/herdr"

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

die() {
    printf 'herdr-launch: %s\n' "$1" >&2
    exit 2
}

session_name=""
version_only=false
while (( $# )); do
    case "$1" in
        -h|--help) usage; exit 0 ;;
        -v|--version) version_only=true; shift ;;
        -s|--session)
            [[ -n "${2:-}" && "$2" != -* ]] || die "$1 needs a session name"
            [[ -z "$session_name" ]] || die "only one session name is allowed"
            session_name="$2"; shift 2 ;;
        -c|--config)
            [[ -n "${2:-}" && -f "$2" && -r "$2" ]] || die "$1 needs a readable config file"
            export HERDR_CONFIG_PATH="$2"
            shift 2 ;;
        -*) die "unknown option: $1" ;;
        *)
            [[ -z "$session_name" ]] || die "only one session name is allowed"
            session_name="$1"; shift ;;
    esac
done

[[ -x "$HERDR_BINARY" ]] || die "install the Herdr binary at $HERDR_BINARY first"
if "$version_only"; then
    exec "$HERDR_BINARY" --version
fi
exec "$HERDR_BINARY" --session "${session_name:-view-wall}"
