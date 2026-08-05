#!/usr/bin/env bash
set -euo pipefail
PLUGIN=steam-osk-avoid
EFFECT=steam-osk-noanim
MAIN="$HOME/.local/share/kwin-wayland/scripts/steam-osk-avoid/contents/code/main.js"
[[ -f "$MAIN" ]] || MAIN="$HOME/.local/share/kwin/scripts/steam-osk-avoid/contents/code/main.js"
[[ -f "$MAIN" ]] || exit 0
for _ in $(seq 1 50); do
  qdbus org.kde.KWin /Scripting >/dev/null 2>&1 && break
  sleep 0.2
done
if ! qdbus org.kde.KWin /Effects org.kde.kwin.Effects.isEffectLoaded "$EFFECT" 2>/dev/null | grep -qi true; then
  qdbus org.kde.KWin /Effects org.kde.kwin.Effects.loadEffect "$EFFECT" >/dev/null 2>&1 || true
fi
if qdbus org.kde.KWin /Scripting org.kde.kwin.Scripting.isScriptLoaded "$PLUGIN" 2>/dev/null | grep -qi true; then
  exit 0
fi
qdbus org.kde.KWin /Scripting org.kde.kwin.Scripting.loadScript "$MAIN" "$PLUGIN" >/dev/null
qdbus org.kde.KWin /Scripting org.kde.kwin.Scripting.start >/dev/null || true
