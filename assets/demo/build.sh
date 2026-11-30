#!/usr/bin/env bash
# Render every README demo GIF: {without,with}-bridge × {zh,en} -> assets/<board>-<lang>.gif
# Needs Chromium (or CHROME_BIN), Node >= 22, Python 3 with Pillow + numpy.
set -euo pipefail
cd "$(dirname "$0")"
FPS=${FPS:-12.5}
SPEED=${SPEED:-1.5}
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
for board in without-bridge with-bridge; do
  for lang in zh en; do
    node render.mjs "$board.html" "$work/$board-$lang" "$FPS" "$lang" "$SPEED"
    python3 encode.py "$work/$board-$lang" "../$board-$lang.gif" "$FPS"
  done
done
