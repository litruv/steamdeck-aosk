# Steam Deck AOSK (Advanced OSK)

Trackpad-driven on-screen keyboard for Steam Deck desktop (KDE / Wayland via XWayland).

Finger typing uses the Neptune pads over hidraw; mouse and touchscreen drive the same morph/press animation. Keys are injected with uinput.

## Layout

| Path | Role |
|------|------|
| `deck-osk.py` | Main daemon / UI |
| `neptune_hid.py` | Pad + haptic HID |
| `metaball.py` | Blob morph rendering |
| `touchscreen.py` | Direct FTS3528 touch (bypasses XWayland cursor routing) |
| `steam_blank_input.py` | Keyboard actionset + lizard grab while visible |
| `layouts/` | KLE-style layouts |
| `icons/` | Lucide SVGs |
| `bin/` | Toggle / daemon helpers |

## Quick start (SteamOS)

```bash
# From this tree (or after install into ~/.local/share/deck-osk)
python3 deck-osk.py --hidden   # warm daemon
bin/deck-osk-toggle.sh         # show / hide (Meta+K if bound)
```

User settings live in `settings.json` (created at runtime; not committed).

## License

MIT (see SPDX headers in sources). Steamworks `libsteam_api.so` is Valve’s; not shipped here.
