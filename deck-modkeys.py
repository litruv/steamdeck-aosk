#!/usr/bin/env python3
"""Floating modifier / special-key bar for Steam Deck desktop.

Use with Steam+X OSK: trackpads type on Steam's keyboard; click these
buttons (touchscreen or R-pad mouse) for Ctrl/Alt/etc.

Modifiers are sticky toggles. SPDX-License-Identifier: MIT
"""

from __future__ import annotations

import atexit
import sys
import tkinter as tk
from tkinter import font as tkfont

from evdev import UInput
from evdev import ecodes as e

KEYS = {
    "Ctrl": e.KEY_LEFTCTRL,
    "Alt": e.KEY_LEFTALT,
    "Super": e.KEY_LEFTMETA,
    "Shift": e.KEY_LEFTSHIFT,
    "Esc": e.KEY_ESC,
    "Tab": e.KEY_TAB,
    "Bksp": e.KEY_BACKSPACE,
    "Enter": e.KEY_ENTER,
    "Del": e.KEY_DELETE,
    "↑": e.KEY_UP,
    "↓": e.KEY_DOWN,
    "←": e.KEY_LEFT,
    "→": e.KEY_RIGHT,
    "Home": e.KEY_HOME,
    "End": e.KEY_END,
    "PgUp": e.KEY_PAGEUP,
    "PgDn": e.KEY_PAGEDOWN,
}

STICKY = {"Ctrl", "Alt", "Super", "Shift"}

CAP_CODES = list(dict.fromkeys(KEYS.values())) + [
    e.KEY_F1, e.KEY_F2, e.KEY_F3, e.KEY_F4, e.KEY_F5, e.KEY_F6,
    e.KEY_F7, e.KEY_F8, e.KEY_F9, e.KEY_F10, e.KEY_F11, e.KEY_F12,
]


class ModKeysApp:
    def __init__(self) -> None:
        self.ui = UInput({e.EV_KEY: CAP_CODES}, name="deck-modkeys")
        atexit.register(self.ui.close)
        self.down: set[str] = set()

        self.root = tk.Tk()
        self.root.title("Deck Mod Keys")
        self.root.attributes("-topmost", True)
        try:
            self.root.attributes("-type", "utility")
        except tk.TclError:
            pass
        self.root.configure(bg="#1e1e2e")
        self.root.resizable(False, False)

        # Place as a thin bar near the top of the free area (above typical OSK)
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        bar_h = 56
        # Sit just above a ~360px bottom keyboard
        y = max(0, sh - 360 - bar_h - 8)
        self.root.geometry(f"{sw}x{bar_h}+0+{y}")

        fnt = tkfont.Font(family="JetBrainsMono Nerd Font", size=11, weight="bold")
        try:
            fnt.actual()
        except Exception:
            fnt = tkfont.Font(size=11, weight="bold")

        row = tk.Frame(self.root, bg="#1e1e2e")
        row.pack(fill=tk.BOTH, expand=True, padx=4, pady=4)

        order = [
            "Ctrl", "Alt", "Super", "Shift",
            "Esc", "Tab", "Bksp", "Enter", "Del",
            "←", "↓", "↑", "→",
            "Home", "End", "PgUp", "PgDn",
        ]
        self.buttons: dict[str, tk.Button] = {}
        for name in order:
            btn = tk.Button(
                row,
                text=name,
                font=fnt,
                fg="#cdd6f4",
                bg="#313244",
                activebackground="#cba6f7",
                activeforeground="#1e1e2e",
                relief=tk.FLAT,
                padx=8,
                pady=6,
                command=lambda n=name: self.on_key(n),
            )
            btn.pack(side=tk.LEFT, padx=2, fill=tk.Y)
            self.buttons[name] = btn

        close = tk.Button(
            row,
            text="✕",
            font=fnt,
            fg="#f38ba8",
            bg="#313244",
            relief=tk.FLAT,
            padx=10,
            command=self.root.destroy,
        )
        close.pack(side=tk.RIGHT, padx=2)

        self.root.bind("<Escape>", lambda _e: self.root.destroy())
        self.root.protocol("WM_DELETE_WINDOW", self.root.destroy)

    def tap(self, code: int) -> None:
        self.ui.write(e.EV_KEY, code, 1)
        self.ui.syn()
        self.ui.write(e.EV_KEY, code, 0)
        self.ui.syn()

    def set_key(self, code: int, pressed: bool) -> None:
        self.ui.write(e.EV_KEY, code, 1 if pressed else 0)
        self.ui.syn()

    def style(self, name: str, active: bool) -> None:
        btn = self.buttons[name]
        if active:
            btn.configure(bg="#cba6f7", fg="#1e1e2e")
        else:
            btn.configure(bg="#313244", fg="#cdd6f4")

    def on_key(self, name: str) -> None:
        code = KEYS[name]
        if name in STICKY:
            if name in self.down:
                self.down.discard(name)
                self.set_key(code, False)
                self.style(name, False)
            else:
                self.down.add(name)
                self.set_key(code, True)
                self.style(name, True)
            return
        self.tap(code)

    def run(self) -> None:
        self.root.mainloop()
        # Release sticky keys on exit
        for name in list(self.down):
            self.set_key(KEYS[name], False)
        self.down.clear()


def main() -> int:
    # Single instance
    import fcntl
    from pathlib import Path

    lock = Path("/tmp/deck-modkeys.lock")
    fp = lock.open("w")
    try:
        fcntl.flock(fp, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        # Already running — bring existing to front by exiting; toggle script kills
        return 0
    fp.write(str(__import__("os").getpid()))
    fp.flush()
    ModKeysApp().run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
