#!/usr/bin/env bash
# Steam OSK (trackpad typing) + modifier bar (mouse/touch Ctrl/Alt/…).
set -euo pipefail
export DISPLAY="${DISPLAY:-:0}"
export WAYLAND_DISPLAY="${WAYLAND_DISPLAY:-wayland-0}"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"

# Toggle off if modkeys already up and user re-triggers
if pgrep -f 'deck-modkeys.py' >/dev/null 2>&1; then
  pkill -f 'deck-modkeys.py' || true
fi

# Open Steam keyboard (trackpads work here)
steam steam://open/keyboard >/dev/null 2>&1 || true

# Modifier bar — click with R-pad / touchscreen
sleep 0.35
exec /home/deck/.local/bin/deck-modkeys-toggle.sh
