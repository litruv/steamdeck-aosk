#!/usr/bin/env bash
# Keep Deck OSK warm in the background so Meta+K is instant.
set -euo pipefail
export DISPLAY="${DISPLAY:-:0}"
export WAYLAND_DISPLAY="${WAYLAND_DISPLAY:-wayland-0}"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"

APP=/home/deck/.local/share/deck-osk/deck-osk.py
LOCK=/tmp/deck-osk.lock

# Wait for display
for _ in $(seq 1 50); do
  if [[ -n "${DISPLAY:-}" ]] || [[ -n "${WAYLAND_DISPLAY:-}" ]]; then
    break
  fi
  sleep 0.2
done

if [[ -f "$LOCK" ]]; then
  pid=$(head -n1 "$LOCK" 2>/dev/null || true)
  if [[ -n "${pid:-}" ]] && kill -0 "$pid" 2>/dev/null; then
    exit 0
  fi
  rm -f "$LOCK"
fi

exec /usr/bin/python3 "$APP" --hidden
