#!/usr/bin/env python3
"""Circular XShape mask for cursor windows. X errors are swallowed (never abort)."""

from __future__ import annotations

import ctypes
import ctypes.util
from typing import Any

ShapeBounding = 0
ShapeClip = 1
ShapeInput = 2
ShapeSet = 0
Unsorted = 0


class XRectangle(ctypes.Structure):
    _fields_ = [
        ("x", ctypes.c_short),
        ("y", ctypes.c_short),
        ("width", ctypes.c_ushort),
        ("height", ctypes.c_ushort),
    ]


_x11 = None
_xext = None
_dpy = None
_err_cb = None
XErrorHandler = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)


def _on_x_error(_dpy, _err) -> int:
    return 0


def _libs():
    global _x11, _xext, _dpy, _err_cb
    if _x11 is False:
        return None, None, None
    if _x11 is not None:
        return _x11, _xext, _dpy
    libx = ctypes.util.find_library("X11")
    libe = ctypes.util.find_library("Xext")
    if not libx or not libe:
        _x11 = False
        return None, None, None
    x11 = ctypes.cdll.LoadLibrary(libx)
    xext = ctypes.cdll.LoadLibrary(libe)
    x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
    x11.XOpenDisplay.restype = ctypes.c_void_p
    x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
    x11.XFlush.argtypes = [ctypes.c_void_p]
    x11.XSync.argtypes = [ctypes.c_void_p, ctypes.c_int]
    x11.XSetErrorHandler.argtypes = [XErrorHandler]
    x11.XSetErrorHandler.restype = ctypes.c_void_p
    xext.XShapeCombineRectangles.argtypes = [
        ctypes.c_void_p,
        ctypes.c_ulong,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.POINTER(XRectangle),
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
    ]
    _err_cb = XErrorHandler(_on_x_error)
    x11.XSetErrorHandler(_err_cb)
    dpy = x11.XOpenDisplay(None)
    _x11, _xext, _dpy = x11, xext, dpy
    return x11, xext, dpy


def _circle_rects(diameter: int) -> list[XRectangle]:
    r = diameter / 2.0
    out: list[XRectangle] = []
    for y in range(diameter):
        dy = (y + 0.5) - r
        if abs(dy) >= r:
            continue
        dx = (r * r - dy * dy) ** 0.5
        x0 = max(0, int(r - dx))
        x1 = min(diameter, int(r + dx + 0.999))
        if x1 <= x0:
            continue
        out.append(XRectangle(x0, y, x1 - x0, 1))
    return out


def shape_circle(widget: Any, diameter: int) -> bool:
    x11, xext, dpy = _libs()
    if not x11 or not xext or not dpy:
        return False
    try:
        wid = int(widget.winfo_id())
    except Exception:
        return False
    if wid <= 0:
        return False
    rects = _circle_rects(max(8, int(diameter)))
    if not rects:
        return False
    arr = (XRectangle * len(rects))(*rects)
    for kind in (ShapeBounding, ShapeClip, ShapeInput):
        xext.XShapeCombineRectangles(
            dpy, wid, kind, 0, 0, arr, len(rects), ShapeSet, Unsorted,
        )
    x11.XSync(dpy, 0)
    return True
