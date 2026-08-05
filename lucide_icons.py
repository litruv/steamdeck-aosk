#!/usr/bin/env python3
"""Lucide (ISC) keycap icons rendered via Rsvg/cairo for Tk.

SPDX-License-Identifier: MIT
"""

from __future__ import annotations

import io
from pathlib import Path

import tkinter as tk

ICONS_DIR = Path(__file__).resolve().parent / "icons"

ICON_FOR: dict[str, str] = {
    "Backspace": "delete",
    "Bksp": "delete",
    "Enter": "corner-down-left",
    "Return": "corner-down-left",
    "Tab": "arrow-right-to-line",
    "Shift": "arrow-big-up",
    "Caps Lock": "case-lower",
    "Caps": "case-lower",
    "Delete": "x",
    "Del": "x",
    "Page Up": "chevrons-up",
    "PgUp": "chevrons-up",
    "Page Down": "chevrons-down",
    "PgDn": "chevrons-down",
    "Home": "arrow-up-to-line",
    "End": "arrow-down-to-line",
    "←": "arrow-left",
    "→": "arrow-right",
    "↑": "arrow-up",
    "↓": "arrow-down",
    "Win": "start",
    "Super": "start",
    "Space": "space",
}


def icon_name_for(label: str, shifted: bool = False) -> str | None:
    base = label.rstrip("0123456789")
    name = ICON_FOR.get(label) or ICON_FOR.get(base)
    if name == "case-lower" and shifted:
        return "case-upper"
    return name


class LucideRenderer:
    def __init__(self) -> None:
        self._cache: dict[tuple[str, int, str], tk.PhotoImage] = {}
        self._ok = True
        self._max = 48

    @staticmethod
    def _quantize(color: str) -> str:
        c = color.lstrip("#")
        if len(c) != 6:
            return color.lower()
        r, g, b = int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)
        r, g, b = (r & 0xF0) | 0x08, (g & 0xF0) | 0x08, (b & 0xF0) | 0x08
        return f"#{r:02x}{g:02x}{b:02x}"

    def image(self, name: str, size: int, color: str) -> tk.PhotoImage | None:
        if not self._ok or size < 8:
            return None
        color = self._quantize(color)
        key = (name, size, color)
        hit = self._cache.get(key)
        if hit is not None:
            self._cache.pop(key)
            self._cache[key] = hit
            return hit
        path = ICONS_DIR / f"{name}.svg"
        if not path.is_file():
            return None
        try:
            import cairo
            import gi

            gi.require_version("Rsvg", "2.0")
            from gi.repository import Rsvg
        except Exception:
            self._ok = False
            return None
        svg = path.read_text(encoding="utf-8").replace("currentColor", color)
        try:
            handle = Rsvg.Handle.new_from_data(svg.encode())
            surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, size, size)
            ctx = cairo.Context(surface)
            scale = size / 24.0
            ctx.scale(scale, scale)
            vp = Rsvg.Rectangle()
            vp.x = 0
            vp.y = 0
            vp.width = 24
            vp.height = 24
            handle.render_document(ctx, vp)
            buf = io.BytesIO()
            surface.write_to_png(buf)
            img = tk.PhotoImage(data=buf.getvalue())
        except Exception:
            return None
        while len(self._cache) >= self._max:
            old_key, old_img = next(iter(self._cache.items()))
            self._cache.pop(old_key)
            try:
                old_img.tk.call("image", "delete", str(old_img))
            except Exception:
                pass
        self._cache[key] = img
        return img


def _hex_rgb(color: str) -> tuple[float, float, float]:
    c = color.lstrip("#")
    return int(c[0:2], 16) / 255.0, int(c[2:4], 16) / 255.0, int(c[4:6], 16) / 255.0


def circle_cursor(size: int, fill: str, ring: str, pip: str, pressed: bool = False) -> tk.PhotoImage | None:
    """Anti-aliased round thumb cursor with transparent corners (no square widget fill)."""
    try:
        import cairo
    except Exception:
        return None
    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, size, size)
    ctx = cairo.Context(surface)
    cx = cy = size / 2.0
    radius = size / 2.0 - 1.25
    fr, fg, fb = _hex_rgb(fill)
    rr, rg, rb = _hex_rgb(ring)
    pr, pg, pb = _hex_rgb(pip)
    ctx.arc(cx, cy, radius, 0, 6.283185307179586)
    ctx.set_source_rgba(fr, fg, fb, 0.92)
    ctx.fill_preserve()
    ctx.set_source_rgba(rr, rg, rb, 1.0)
    ctx.set_line_width(4.0 if pressed else 2.75)
    ctx.stroke()
    ctx.arc(cx, cy, radius * (0.28 if pressed else 0.22), 0, 6.283185307179586)
    ctx.set_source_rgba(pr, pg, pb, 1.0)
    ctx.fill()
    buf = io.BytesIO()
    surface.write_to_png(buf)
    return tk.PhotoImage(data=buf.getvalue())
