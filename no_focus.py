#!/usr/bin/env python3
"""Prevent the OSK window from taking keyboard focus (X11/XWayland)."""

from __future__ import annotations

import ctypes
import ctypes.util
from typing import Any


def set_no_input_focus(window_id: int) -> bool:
    """Set WM_HINTS.input = False on an X11 window id."""
    if window_id <= 0:
        return False
    lib = ctypes.util.find_library("X11")
    if not lib:
        return False
    X11 = ctypes.CDLL(lib)

    class XWMHints(ctypes.Structure):
        _fields_ = [
            ("flags", ctypes.c_long),
            ("input", ctypes.c_int),
            ("initial_state", ctypes.c_int),
            ("icon_pixmap", ctypes.c_ulong),
            ("icon_window", ctypes.c_ulong),
            ("icon_x", ctypes.c_int),
            ("icon_y", ctypes.c_int),
            ("icon_mask", ctypes.c_ulong),
            ("window_group", ctypes.c_ulong),
        ]

    InputHint = 1 << 0

    X11.XOpenDisplay.argtypes = [ctypes.c_char_p]
    X11.XOpenDisplay.restype = ctypes.c_void_p
    X11.XCloseDisplay.argtypes = [ctypes.c_void_p]
    X11.XGetWMHints.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    X11.XGetWMHints.restype = ctypes.POINTER(XWMHints)
    X11.XSetWMHints.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(XWMHints)]
    X11.XSetWMHints.restype = ctypes.c_int
    X11.XFree.argtypes = [ctypes.c_void_p]
    X11.XFlush.argtypes = [ctypes.c_void_p]

    dpy = X11.XOpenDisplay(None)
    if not dpy:
        return False
    try:
        hints_p = X11.XGetWMHints(dpy, window_id)
        if hints_p:
            hints_p.contents.flags |= InputHint
            hints_p.contents.input = 0
            X11.XSetWMHints(dpy, window_id, hints_p)
            X11.XFree(hints_p)
        else:
            hints = XWMHints()
            hints.flags = InputHint
            hints.input = 0
            X11.XSetWMHints(dpy, window_id, ctypes.byref(hints))
        X11.XFlush(dpy)
        return True
    finally:
        X11.XCloseDisplay(dpy)


def apply_tk_no_focus(root: Any) -> None:
    """takefocus off + X11 input hint on the toplevel."""
    try:
        root.configure(takefocus=0)
    except Exception:
        pass

    def _walk(w: Any) -> None:
        try:
            w.configure(takefocus=0)
        except Exception:
            pass
        for child in w.winfo_children():
            _walk(child)

    _walk(root)

    def _set_hint() -> None:
        try:
            root.update_idletasks()
            wid = int(root.winfo_id())
            # Tk may be reparented; also try the toplevel frame
            set_no_input_focus(wid)
            # Parent (WM frame) sometimes holds the hint that matters
            try:
                import subprocess

                out = subprocess.check_output(
                    ["xprop", "-id", str(wid), "_NET_WM_PID"],
                    stderr=subprocess.DEVNULL,
                    text=True,
                )
                _ = out
            except Exception:
                pass
            # Walk up via xwininfo tree — set on this id is usually enough for XWayland Tk
        except Exception:
            pass

    try:
        root.after(100, _set_hint)
        root.after(500, _set_hint)
    except Exception:
        _set_hint()
