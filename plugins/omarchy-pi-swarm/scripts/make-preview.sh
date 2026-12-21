#!/bin/bash
# Render the marketplace preview.png from preview.svg (root preview is
# required by the marketplace; the PNG is a binary, so it is generated on
# the Dell / in the standalone plugin repo, not committed from here).
set -euo pipefail
cd "$(dirname "$0")/.."
if command -v rsvg-convert >/dev/null; then
  rsvg-convert -w 1200 -h 630 preview.svg -o preview.png
elif command -v inkscape >/dev/null; then
  inkscape preview.svg --export-type=png --export-filename=preview.png -w 1200 -h 630
else
  echo "Install librsvg (rsvg-convert) or inkscape, or screenshot the real panel on Omarchy (preferred)." >&2
  exit 1
fi
echo "Wrote preview.png — a real Omarchy screenshot is still preferred for submission."
