#!/usr/bin/env python3
"""iPad-style pointer morph: SDF rounded-rect (circle when r = min(w,h)/2)."""

from __future__ import annotations

import io
import math

import cairo
import tkinter as tk

_cache: dict[tuple, tk.PhotoImage] = {}


def _rgb(color: str) -> tuple[float, float, float]:
    c = color.lstrip("#")
    return int(c[0:2], 16) / 255.0, int(c[2:4], 16) / 255.0, int(c[4:6], 16) / 255.0


def roundrect_blob(
    width: float,
    height: float,
    radius: float,
    fill: str,
    ring: str,
    pressed: bool = False,
) -> tk.PhotoImage | None:
    w = max(8, int(math.ceil(width)))
    h = max(8, int(math.ceil(height)))
    r = max(1.0, min(radius, min(w, h) * 0.5 - 0.5))
    key = (w, h, int(round(r * 2)), fill, ring, pressed)
    hit = _cache.get(key)
    if hit is not None:
        return hit
    pad = 3
    sw, sh = w + pad * 2, h + pad * 2
    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, sw, sh)
    ctx = cairo.Context(surface)
    ctx.set_operator(cairo.OPERATOR_CLEAR)
    ctx.paint()
    ctx.set_operator(cairo.OPERATOR_OVER)
    x0, y0 = float(pad), float(pad)
    x1, y1 = x0 + w, y0 + h
    rr = r
    ctx.new_path()
    ctx.arc(x0 + rr, y0 + rr, rr, math.pi, math.pi * 1.5)
    ctx.arc(x1 - rr, y0 + rr, rr, math.pi * 1.5, math.pi * 2.0)
    ctx.arc(x1 - rr, y1 - rr, rr, 0.0, math.pi * 0.5)
    ctx.arc(x0 + rr, y1 - rr, rr, math.pi * 0.5, math.pi)
    ctx.close_path()
    fr, fg, fb = _rgb(fill)
    alpha = 0.92 if pressed else 0.78
    ctx.set_source_rgba(fr, fg, fb, alpha)
    ctx.fill_preserve()
    rr_, rg_, rb_ = _rgb(ring)
    ctx.set_source_rgba(rr_, rg_, rb_, 0.95)
    ctx.set_line_width(2.8 if pressed else 2.0)
    ctx.stroke()
    if min(w, h) <= 48:
        pr = min(w, h) * (0.14 if pressed else 0.11)
        ctx.arc((x0 + x1) * 0.5, (y0 + y1) * 0.5, pr, 0.0, math.pi * 2.0)
        ctx.set_source_rgba(rr_, rg_, rb_, 0.9 if not pressed else 0.35)
        ctx.fill()
    buf = io.BytesIO()
    surface.write_to_png(buf)
    try:
        img = tk.PhotoImage(data=buf.getvalue())
    except tk.TclError:
        return None
    _cache[key] = img
    if len(_cache) > 256:
        _cache.clear()
        _cache[key] = img
    return img
