#!/usr/bin/env bash
set -euo pipefail

export PATH="$HOME/.npm-global/bin:$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin:$PATH"
supervisor="$(dirname "$(realpath "${BASH_SOURCE[0]}")")/pi_supervisor.py"
if [[ ! -f "$supervisor" ]]; then
  supervisor="$HOME/.local/share/pi-swarm/supervisor/pi_supervisor.py"
fi
exec python3 "$supervisor" "$@"
