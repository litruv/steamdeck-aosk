#!/usr/bin/env python3
"""
Open / dismiss Steam's floating gamepad keyboard via Steamworks
(ISteamUtils::ShowFloatingGamepadTextInput) — uses Steam Input trackpads.

SPDX-License-Identifier: MIT
"""

from __future__ import annotations

import ctypes
import os
import sys
from ctypes import c_bool, c_char_p, c_int, c_uint32, c_void_p
from pathlib import Path

ROOT = Path(__file__).resolve().parent
LIB_PATH = ROOT / "steamworks" / "libsteam_api.so"

# Spacewar — free Steamworks test AppID (always available while Steam is running)
APP_ID = "480"

# EFloatingGamepadTextInputMode
MODE_SINGLE = 0
MODE_MULTILINE = 1
MODE_EMAIL = 2
MODE_NUMERIC = 3


class SteamErrMsg(ctypes.Structure):
    _fields_ = [("msg", ctypes.c_char * 1024)]


def load_api() -> ctypes.CDLL:
    if not LIB_PATH.is_file():
        raise FileNotFoundError(f"missing {LIB_PATH}")
    # Ensure Steam finds the client
    os.environ.setdefault("SteamAppId", APP_ID)
    os.environ.setdefault("SteamGameId", APP_ID)
    # steam_appid.txt next to cwd / lib also helps
    (ROOT / "steamworks" / "steam_appid.txt").write_text(APP_ID + "\n")
    return ctypes.CDLL(str(LIB_PATH))


def init_steam(api: ctypes.CDLL) -> c_void_p:
    # Prefer flat init (newer redistributable)
    if hasattr(api, "SteamAPI_InitFlat"):
        api.SteamAPI_InitFlat.argtypes = [ctypes.POINTER(SteamErrMsg)]
        api.SteamAPI_InitFlat.restype = c_int  # ESteamAPIInitResult
        err = SteamErrMsg()
        rc = api.SteamAPI_InitFlat(ctypes.byref(err))
        # k_ESteamAPIInitResult_OK == 0
        if rc != 0:
            msg = bytes(err.msg).split(b"\0", 1)[0].decode(errors="replace")
            raise RuntimeError(f"SteamAPI_InitFlat failed ({rc}): {msg}")
    elif hasattr(api, "SteamAPI_Init"):
        api.SteamAPI_Init.argtypes = []
        api.SteamAPI_Init.restype = c_bool
        if not api.SteamAPI_Init():
            raise RuntimeError("SteamAPI_Init failed — is Steam running?")
    else:
        raise RuntimeError("No SteamAPI_Init* in libsteam_api.so")

    api.SteamAPI_SteamUtils_v010.argtypes = []
    api.SteamAPI_SteamUtils_v010.restype = c_void_p
    utils = api.SteamAPI_SteamUtils_v010()
    if not utils:
        raise RuntimeError("SteamAPI_SteamUtils_v010 returned NULL")
    return utils


def show_keyboard(
    api: ctypes.CDLL,
    utils: c_void_p,
    mode: int = MODE_MULTILINE,
    x: int = 0,
    y: int = 0,
    w: int = 1280,
    h: int = 200,
) -> bool:
    api.SteamAPI_ISteamUtils_ShowFloatingGamepadTextInput.argtypes = [
        c_void_p, c_int, c_int, c_int, c_int, c_int
    ]
    api.SteamAPI_ISteamUtils_ShowFloatingGamepadTextInput.restype = c_bool
    return bool(
        api.SteamAPI_ISteamUtils_ShowFloatingGamepadTextInput(utils, mode, x, y, w, h)
    )


def dismiss_keyboard(api: ctypes.CDLL, utils: c_void_p) -> bool:
    fn = getattr(api, "SteamAPI_ISteamUtils_DismissFloatingGamepadTextInput", None)
    if not fn:
        return False
    fn.argtypes = [c_void_p]
    fn.restype = c_bool
    return bool(fn(utils))


def focused_text_rect() -> tuple[int, int, int, int]:
    """Best-effort: leave top ~half free so Steam parks OSK on the bottom."""
    try:
        import tkinter as tk

        r = tk.Tk()
        r.withdraw()
        sw, sh = r.winfo_screenwidth(), r.winfo_screenheight()
        r.destroy()
        # Tell Steam the "text field" is the top band → keyboard avoids covering it
        return (0, 0, sw, max(120, sh // 2))
    except Exception:
        return (0, 0, 1280, 400)


def main(argv: list[str]) -> int:
    os.chdir(ROOT / "steamworks")  # steam_appid.txt discovery
    action = (argv[1] if len(argv) > 1 else "toggle").lower()

    api = load_api()
    utils = init_steam(api)

    if action in ("dismiss", "close", "hide"):
        ok = dismiss_keyboard(api, utils)
        print("dismiss", ok)
        return 0 if ok else 1

    x, y, w, h = focused_text_rect()
    mode = MODE_MULTILINE
    if action == "numeric":
        mode = MODE_NUMERIC
    elif action == "email":
        mode = MODE_EMAIL
    elif action == "single":
        mode = MODE_SINGLE

    if action == "toggle":
        # If already open, dismiss; else show
        # Heuristic: try dismiss first only when user asks toggle and we detect OSK via env
        pass

    ok = show_keyboard(api, utils, mode=mode, x=x, y=y, w=w, h=h)
    print("show", ok, f"mode={mode} field={x},{y} {w}x{h}")
    if not ok:
        print(
            "ShowFloatingGamepadTextInput returned false.\n"
            "Need Steam running in desktop mode on Deck.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv))
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        raise SystemExit(2)
