#!/bin/bash
# Usage: mac_render.sh <audio-folder-id> <editkit-folder-id> <finals-folder-id> [suffix]
set -euo pipefail
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
HERE="$(cd "$(dirname "$0")" && pwd)"
WORK="$HOME/MoonieXHQ/Work/bl-ep81"
PY=""
for c in python3.12 python3.11 python3.13 python3; do
  command -v "$c" >/dev/null && "$c" -c 'import sys; sys.exit(sys.version_info < (3,10))' && { PY="$c"; break; }
done
[ -n "$PY" ] || { echo "need python >= 3.10"; exit 1; }
command -v ffmpeg >/dev/null || { echo "ffmpeg missing"; exit 1; }
[ -x "$WORK/.venv/bin/python" ] || "$PY" -m venv "$WORK/.venv"
"$WORK/.venv/bin/python" -c 'import cv2, numpy, playwright' 2>/dev/null || "$WORK/.venv/bin/pip" install -q --no-cache-dir numpy opencv-python-headless playwright
"$WORK/.venv/bin/python" -m playwright install chromium >/dev/null
caffeinate -i "$WORK/.venv/bin/python" "$HERE/mac_render.py" --work "$WORK" \
  --audio-folder "$1" --kit-folder "$2" --finals-folder "$3" --suffix "${4:-v2}"
