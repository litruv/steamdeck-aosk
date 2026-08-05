#!/usr/bin/env python3
"""Parse Keyboard Layout Editor (KLE) raw JSON into OSK rows.

SPDX-License-Identifier: MIT
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from evdev import ecodes as e

from lucide_icons import ICON_FOR


@dataclass
class KleKey:
    label: str
    sticky: str | None  # mod sticky name if modifier
    width: float
    action: int | str
    shift_tap: tuple[int, bool] | None = None  # (code, needs_shift) for symbol keys
    text: str = ""
    shift_text: str = ""
    icon: str | None = None
    fn_text: str = ""
    fn_action: int | str | None = None


LEGEND_CODE: dict[str, int] = {
    "Esc": e.KEY_ESC,
    "Escape": e.KEY_ESC,
    "Tab": e.KEY_TAB,
    "Backspace": e.KEY_BACKSPACE,
    "Enter": e.KEY_ENTER,
    "Return": e.KEY_ENTER,
    "Caps Lock": e.KEY_CAPSLOCK,
    "Delete": e.KEY_DELETE,
    "Insert": e.KEY_INSERT,
    "Page Up": e.KEY_PAGEUP,
    "Page Down": e.KEY_PAGEDOWN,
    "Home": e.KEY_HOME,
    "End": e.KEY_END,
    "←": e.KEY_LEFT,
    "→": e.KEY_RIGHT,
    "↑": e.KEY_UP,
    "↓": e.KEY_DOWN,
    "1": e.KEY_1, "2": e.KEY_2, "3": e.KEY_3, "4": e.KEY_4, "5": e.KEY_5,
    "6": e.KEY_6, "7": e.KEY_7, "8": e.KEY_8, "9": e.KEY_9, "0": e.KEY_0,
    "-": e.KEY_MINUS, "=": e.KEY_EQUAL,
    "[": e.KEY_LEFTBRACE, "]": e.KEY_RIGHTBRACE, "\\": e.KEY_BACKSLASH,
    ";": e.KEY_SEMICOLON, "'": e.KEY_APOSTROPHE, "`": e.KEY_GRAVE,
    ",": e.KEY_COMMA, ".": e.KEY_DOT, "/": e.KEY_SLASH,
}
for _c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
    LEGEND_CODE[_c] = getattr(e, f"KEY_{_c}")
    LEGEND_CODE[_c.lower()] = getattr(e, f"KEY_{_c}")

FN_ROW: dict[str, tuple[int, str]] = {
    "1": (e.KEY_F1, "f1"), "2": (e.KEY_F2, "f2"), "3": (e.KEY_F3, "f3"),
    "4": (e.KEY_F4, "f4"), "5": (e.KEY_F5, "f5"), "6": (e.KEY_F6, "f6"),
    "7": (e.KEY_F7, "f7"), "8": (e.KEY_F8, "f8"), "9": (e.KEY_F9, "f9"),
    "0": (e.KEY_F10, "f10"), "-": (e.KEY_F11, "f11"), "=": (e.KEY_F12, "f12"),
}

FN_SETTINGS: dict[str, tuple[str, str]] = {
    "Esc": ("layer:settings", "settings"),
}

SHIFT_LEGEND: dict[str, tuple[int, bool]] = {
    "!": (e.KEY_1, True), "@": (e.KEY_2, True), "#": (e.KEY_3, True),
    "$": (e.KEY_4, True), "%": (e.KEY_5, True), "^": (e.KEY_6, True),
    "&": (e.KEY_7, True), "*": (e.KEY_8, True), "(": (e.KEY_9, True),
    ")": (e.KEY_0, True), "_": (e.KEY_MINUS, True), "+": (e.KEY_EQUAL, True),
    "{": (e.KEY_LEFTBRACE, True), "}": (e.KEY_RIGHTBRACE, True),
    "|": (e.KEY_BACKSLASH, True), ":": (e.KEY_SEMICOLON, True),
    '"': (e.KEY_APOSTROPHE, True), "~": (e.KEY_GRAVE, True),
    "<": (e.KEY_COMMA, True), ">": (e.KEY_DOT, True), "?": (e.KEY_SLASH, True),
}

DISPLAY_SHORT = {
    "Backspace": "Bksp",
    "Page Up": "PgUp",
    "Page Down": "PgDn",
    "Caps Lock": "Caps",
    "Delete": "Del",
    "Insert": "Ins",
    "Win": "Super",
    "Control": "Ctrl",
}

MOD_CANON = {
    "Shift": "Shift",
    "Ctrl": "Ctrl",
    "Control": "Ctrl",
    "LCtrl": "Ctrl",
    "RCtrl": "RCtrl",
    "Right Ctrl": "RCtrl",
    "Right Control": "RCtrl",
    "Alt": "Alt",
    "Win": "Super",
    "Super": "Super",
    "Meta": "Super",
    "Gui": "Super",
}


def _legends(raw: str) -> tuple[str, str]:
    """Return (primary/bottom, secondary/top)."""
    parts = [p.strip() for p in raw.split("\n")]
    if len(parts) >= 2:
        return parts[1], parts[0]  # bottom, top
    return parts[0], ""


def parse_kle(data: list) -> list[list[KleKey]]:
    rows_out: list[list[KleKey]] = []
    mod_counts: dict[str, int] = {}

    for row in data:
        if not isinstance(row, list):
            continue
        keys: list[KleKey] = []
        next_w = 1.0
        for item in row:
            if isinstance(item, dict):
                if "w" in item:
                    next_w = float(item["w"])
                continue
            if not isinstance(item, str):
                continue

            w = next_w
            next_w = 1.0
            bottom, top = _legends(item)

            # Space
            if item == "" or bottom == "":
                keys.append(KleKey("Space", None, w, e.KEY_SPACE, icon=ICON_FOR["Space"]))
                continue

            # Fn stays on the same grid (F-keys on the number row)
            if bottom in ("Fn", "FN") or top in ("Fn", "FN") or item.strip() == "Fn":
                keys.append(KleKey("Fn", None, w, "fn", text="fn", shift_text="fn"))
                continue

            # Modifiers
            if bottom in MOD_CANON:
                canon = MOD_CANON[bottom]
                mod_counts[canon] = mod_counts.get(canon, 0) + 1
                label = canon if mod_counts[canon] == 1 else f"{canon}{mod_counts[canon]}"
                icon = ICON_FOR.get(canon) or ICON_FOR.get(bottom)
                text = "" if icon else canon.lower()
                keys.append(KleKey(label, canon, w, "mod", text=text, shift_text=text, icon=icon))
                continue

            # Dual Delete/Insert — prefer Delete as primary action
            if top and bottom:
                if top.lower() == "delete" and bottom.lower() == "insert":
                    keys.append(KleKey("Del", None, w, e.KEY_DELETE, icon=ICON_FOR["Del"]))
                    continue

            primary = bottom or top
            display = DISPLAY_SHORT.get(primary, primary)
            icon = ICON_FOR.get(primary) or ICON_FOR.get(display)

            if len(primary) == 1 and primary.isalpha():
                text, shift_text = primary.lower(), primary.upper()
            elif top and bottom and max(len(top), len(bottom)) <= 2:
                text, shift_text = bottom, top
            elif icon:
                text = shift_text = ""
            else:
                text = shift_text = display.lower() if display.isalpha() else display

            # Unique non-mod duplicates
            code = LEGEND_CODE.get(primary) or LEGEND_CODE.get(primary.upper())
            shift_tap = None
            if code is None and primary in SHIFT_LEGEND:
                code, _ = SHIFT_LEGEND[primary]
                shift_tap = SHIFT_LEGEND[primary]
            if code is None and top in SHIFT_LEGEND and bottom in LEGEND_CODE:
                code = LEGEND_CODE[bottom]
            if code is None:
                code = e.KEY_UNKNOWN

            label = display
            # ensure unique widget keys
            existing = {k.label for k in keys}
            for r in rows_out:
                existing.update(x.label for x in r)
            if label in existing:
                n = 2
                while f"{label}{n}" in existing:
                    n += 1
                label = f"{label}{n}"

            fn_action = fn_text = None
            fn_src = bottom if bottom in FN_ROW else (primary if primary in FN_ROW else "")
            if fn_src:
                fn_action, fn_text = FN_ROW[fn_src]
            else:
                set_src = primary if primary in FN_SETTINGS else (bottom if bottom in FN_SETTINGS else "")
                if set_src:
                    fn_action, fn_text = FN_SETTINGS[set_src]
            keys.append(KleKey(
                label, None, w, code, shift_tap, text, shift_text, icon,
                fn_text=fn_text or "", fn_action=fn_action,
            ))
        if keys:
            rows_out.append(keys)
    return rows_out


def load_kle_file(path: Path) -> list[list[KleKey]]:
    text = path.read_text(encoding="utf-8")
    text = re.sub(r",\s*]", "]", text)
    text = re.sub(r",\s*}", "}", text)
    data = json.loads(text)
    if isinstance(data, dict):
        raise ValueError("use KLE Raw Data array JSON, not the serialized download object")
    if not isinstance(data, list):
        raise ValueError("expected a JSON array")
    return parse_kle(data)
