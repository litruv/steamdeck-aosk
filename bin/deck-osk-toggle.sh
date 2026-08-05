#!/usr/bin/env bash
# Toggle Deck OSK. Prefer signaling a warm daemon (instant); otherwise start one.
set -euo pipefail
export DISPLAY="${DISPLAY:-:0}"
export WAYLAND_DISPLAY="${WAYLAND_DISPLAY:-wayland-0}"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"

APP=/home/deck/.local/share/deck-osk/deck-osk.py
LOCK=/tmp/deck-osk.lock
TOGGLE=/tmp/deck-osk.toggle

# If any deck-osk.py is alive, stamp-toggle (never start a second GUI)
if pgrep -f '/deck-osk\.py' >/dev/null 2>&1; then
  date +%s%N > "$TOGGLE"
  exit 0
fi

rm -f "$LOCK"
# Cold start — show immediately; stays warm after hide
exec /usr/bin/python3 "$APP"
