#!/usr/bin/env python3
"""
Deck OSK — on-screen keyboard driven by raw Valve trackpads (hidraw).

- Steam Deck Neptune + Steam Controller 2 (Puck/Triton) pads
- Hover highlight + type on pad click or finger lift
- One-shot Ctrl / RCtrl / Alt / Super / Shift / Fn (stackable; consumed after the next key)
- Persistent daemon: Meta+K toggles show/hide instantly
- Touchscreen / mouse clicks still work

SPDX-License-Identifier: MIT
"""

from __future__ import annotations

import atexit
import fcntl
import json
import math
import os
import signal
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import tkinter as tk
from tkinter import font as tkfont
from evdev import UInput
from evdev import ecodes as e

from neptune_hid import BTN_B, BTN_R3, NeptuneReader, NeptuneState, PadHaptics, pad_norm
from no_focus import apply_tk_no_focus
from steam_blank_input import SteamBlankInput, restore_stale_osk_configs
from kle_import import KleKey, load_kle_file
from lucide_icons import LucideRenderer, icon_name_for
from metaball import (
    capsule_anchor,
    far_box_point,
    key_shape,
    lighten_hex,
    mix_hex,
    render_aa_blob,
    render_shared_blob,
)
from touchscreen import TouchscreenReader

# Catppuccin Mocha
BG = "#1e1e2e"
SURFACE = "#313244"
SURFACE2 = "#45475a"
TEXT = "#cdd6f4"
DIM_BG = "#181825"
DIM_FG = "#585b70"
MAUVE = "#cba6f7"
PEACH = "#fab387"
SKY = "#89dceb"
POINTER = "#a6e3a1"
RED = "#f38ba8"
GREEN = "#a6e3a1"

MODIFIERS = {
    "Ctrl": e.KEY_LEFTCTRL,
    "RCtrl": e.KEY_RIGHTCTRL,
    "Alt": e.KEY_LEFTALT,
    "Super": e.KEY_LEFTMETA,
    "Shift": e.KEY_LEFTSHIFT,
}

LAYOUTS_DIR = Path(__file__).resolve().parent / "layouts"
DEFAULT_LAYOUT = LAYOUTS_DIR / "default.json"
LOCK_PATH = Path("/tmp/deck-osk.lock")
STATE_PATH = Path("/tmp/deck-osk.state")  # "shown" | "hidden"
TOGGLE_PATH = Path("/tmp/deck-osk.toggle")  # touched by toggle script
SETTINGS_PATH = Path(__file__).resolve().parent / "settings.json"
HAPTIC_DB_MIN = -24
HAPTIC_DB_MAX = 8
HAPTIC_DB_STEP = 2

SHIFT_TAP = {
    "!": (e.KEY_1, True), "@": (e.KEY_2, True), "#": (e.KEY_3, True), "$": (e.KEY_4, True),
    "%": (e.KEY_5, True), "^": (e.KEY_6, True), "&": (e.KEY_7, True), "*": (e.KEY_8, True),
    "(": (e.KEY_9, True), ")": (e.KEY_0, True), "_": (e.KEY_MINUS, True), "+": (e.KEY_EQUAL, True),
    "{": (e.KEY_LEFTBRACE, True), "}": (e.KEY_RIGHTBRACE, True), "|": (e.KEY_BACKSLASH, True),
    ":": (e.KEY_SEMICOLON, True), '"': (e.KEY_APOSTROPHE, True), "~": (e.KEY_GRAVE, True),
    "<": (e.KEY_COMMA, True), ">": (e.KEY_DOT, True), "?": (e.KEY_SLASH, True),
}

POLL_MS = 4
TOUCH_PRESSURE = 120
LOCK_PRESSURE = 1000
PRESS_PRESSURE = 2400
KEY_RELEASE_PRESSURE = 900
# Cherry MX Blue-ish force/travel mapped onto trackpad pressure.
MX_F_PEAK = float(PRESS_PRESSURE)  # tactile peak / click
MX_F_CLICK = 1050.0  # force after the drop
MX_F_RESET = float(KEY_RELEASE_PRESSURE)  # release hysteresis
MX_F_BOTTOM = 9200.0
MX_X_BUMP = 0.40  # travel at the bump
MX_X_ACT = 0.62  # travel just after actuation
MX_X_BOTTOM = 0.97  # travel where bottom-out fires
PAD_SPAN = 0.65
PAD_ACTIVE_LO = 0.20
PAD_ACTIVE_HI = 0.80
CURSOR_D = 34
FINTERP_SPEED = 90.0
PAD_RAW_GATE = 0.0015
PAD_MINCUTOFF = 22.0
PAD_BETA = 0.7
PAD_DCUTOFF = 1.0
HAPTIC_TICK_GAP = 0.045
HOVER_STICK_PX = 6.0
META_REACH = 100.0
META_STRETCH = 72.0
META_SNAP = 16.0
GRAD_SPEED = 9.0
STICK_DEAD = 2800
STICK_MAX = 32767
STICK_SPEED = 1550.0  # px/s at full tilt
STICK_GAMMA = 1.18
REPEAT_DELAY = 0.55
REPEAT_GAP_START = 0.18
REPEAT_GAP_MIN = 0.055
MOD_HOLD_S = 0.32


def key_press_scale(travel: float) -> float:
    """Key size from MX-style travel: slow pretravel, fast drop past actuation."""
    t = max(0.0, min(1.0, travel))
    if t <= MX_X_BUMP:
        return 1.0 - 0.07 * (t / MX_X_BUMP)
    if t <= MX_X_ACT:
        u = (t - MX_X_BUMP) / (MX_X_ACT - MX_X_BUMP)
        u = u * u
        return 0.93 - 0.16 * u
    u = (t - MX_X_ACT) / (1.0 - MX_X_ACT)
    return 0.77 - 0.08 * u


def thumb_press_scale(travel: float) -> float:
    return 1.0 - 0.12 * max(0.0, min(1.0, travel))


def _euro_alpha(cutoff: float, dt: float) -> float:
    tau = 1.0 / (2.0 * math.pi * max(1e-6, cutoff))
    return 1.0 / (1.0 + tau / max(1e-6, dt))


@dataclass
class EuroAxis:
    hat: float | None = None
    dhat: float = 0.0

    def reset(self) -> None:
        self.hat = None
        self.dhat = 0.0

    def step(self, value: float, dt: float) -> float:
        if self.hat is None or dt <= 0:
            self.hat = value
            self.dhat = 0.0
            return value
        deriv = (value - self.hat) / dt
        ad = _euro_alpha(PAD_DCUTOFF, dt)
        self.dhat = ad * deriv + (1.0 - ad) * self.dhat
        cutoff = PAD_MINCUTOFF + PAD_BETA * abs(self.dhat)
        a = _euro_alpha(cutoff, dt)
        self.hat = a * value + (1.0 - a) * self.hat
        return self.hat


@dataclass
class KeyHit:
    label: str
    action: int | str
    sticky: str | None = None
    width: float = 1.0
    text: str = ""
    shift_text: str = ""
    icon: str | None = None
    fn_text: str = ""
    fn_action: int | str | None = None
    x: float = 0.0
    y: float = 0.0
    w: float = 0.0
    h: float = 0.0
    rect: int = 0
    text_id: int = 0
    img_id: int = 0
    img_ref: tk.PhotoImage | None = None
    lock_id: int = 0
    lock_img_ref: tk.PhotoImage | None = None
    style_ck: object = None


@dataclass
class PadCursor:
    name: str
    color: str
    hover: KeyHit | None = None
    was_touched: bool = False
    was_pressed: bool = False
    touch_key: KeyHit | None = None
    kx: float = 0.5
    ky: float = 0.5
    tx: float = 0.5
    ty: float = 0.5
    last_haptic_key: str = ""
    last_haptic_at: float = 0.0
    smooth_on: bool = False
    active: bool = False
    pressed: bool = False
    blob: int = 0
    blob_key: int = 0
    oval: int = 0
    pip: int = 0
    blob_img: tk.PhotoImage | None = None
    blob_ck: tuple | None = None
    morph_key: object | None = None
    fx: float = 0.0
    fy: float = 0.0
    mx: float = 0.0
    my: float = 0.0
    mw: float = float(CURSOR_D)
    mh: float = float(CURSOR_D)
    mr: float = float(CURSOR_D) * 0.5
    morph_on: bool = False
    gap_t: float = 0.0
    press_t: float = 0.0
    switch_down: bool = False
    was_key: bool = False
    rx: float = 0.5
    ry: float = 0.5
    filt_t: float = 0.0
    euro_x: EuroAxis = field(default_factory=EuroAxis)
    euro_y: EuroAxis = field(default_factory=EuroAxis)
    pressure: int = 0
    repeat_hit: KeyHit | None = None
    repeat_at: float = 0.0
    repeat_t0: float = 0.0
    oneshot_hold: bool = False
    mod_hold_name: str | None = None
    mod_hold_t0: float = 0.0
    bottomed: bool = False
    held_code: int | None = None
    held_temp_shift: bool = False
    blob_buried: bool = False
    grad_x0: float = 0.0
    grad_y0: float = 0.0
    grad_x1: float = 1.0
    grad_y1: float = 0.0
    grad_on: bool = False


def load_main_layout() -> list[list[KleKey]]:
    path = Path(os.environ.get("DECK_OSK_LAYOUT", str(DEFAULT_LAYOUT)))
    if not path.is_file():
        path = DEFAULT_LAYOUT
    return load_kle_file(path)


def all_keycodes(kle_rows: list[list[KleKey]]) -> list[int]:
    codes = set(MODIFIERS.values())
    for row in kle_rows:
        for k in row:
            if isinstance(k.action, int) and k.action != e.KEY_UNKNOWN:
                codes.add(k.action)
            if isinstance(k.fn_action, int):
                codes.add(k.fn_action)
    for code, _ in SHIFT_TAP.values():
        codes.add(code)
    codes.add(e.KEY_CAPSLOCK)
    codes.add(e.BTN_LEFT)
    codes.add(e.BTN_RIGHT)
    for i in range(1, 13):
        codes.add(getattr(e, f"KEY_F{i}"))
    return sorted(codes)


def _screen_hz() -> int:
    import re
    import subprocess

    try:
        out = subprocess.check_output(["xrandr"], stderr=subprocess.DEVNULL, text=True, timeout=0.4)
        starred = re.findall(r"([\d.]+)\s*\*", out)
        if starred:
            return max(30, min(144, int(round(float(starred[0])))))
    except Exception:
        pass
    try:
        out = subprocess.check_output(
            ["kscreen-doctor", "-o"], stderr=subprocess.DEVNULL, text=True, timeout=0.5,
        )
        m = re.search(r"(\d+(?:\.\d+)?)\s*Hz", out)
        if m:
            return max(30, min(144, int(round(float(m.group(1))))))
    except Exception:
        pass
    return 60


def finterp(current: float, target: float, dt: float, speed: float) -> float:
    if speed <= 0 or dt <= 0:
        return target
    dist = target - current
    if dist * dist < 1e-12:
        return target
    return current + dist * (1.0 - math.exp(-speed * dt))


def _invert_color(color: str) -> str:
    c = color.lstrip("#")
    if len(c) != 6:
        return BG
    r, g, b = int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)
    # Quantize so hover recolors don't explode the icon PhotoImage cache.
    r, g, b = 255 - r, 255 - g, 255 - b
    r, g, b = (r & 0xF0) | 0x08, (g & 0xF0) | 0x08, (b & 0xF0) | 0x08
    return f"#{r:02x}{g:02x}{b:02x}"


def _drop_photo(img: tk.PhotoImage | None) -> None:
    if img is None:
        return
    try:
        img.tk.call("image", "delete", str(img))
    except Exception:
        pass


def _write_state(shown: bool) -> None:
    try:
        STATE_PATH.write_text("shown\n" if shown else "hidden\n")
    except OSError:
        pass


class DeckOsk:
    # Physical target (~laptop keyboard footprint). Clamped to screen fraction.
    TARGET_W_MM = 360
    TARGET_H_MM = 98

    @staticmethod
    def _board_size(
        sw: int,
        sh: int,
        mm_w: int = 0,
        mm_h: int = 0,
        n_rows: int = 5,
    ) -> tuple[int, int]:
        """Size OSK from physical mm so 4K/TV panels don't get a giant board.

        Small screens (Deck / 720p / 800p) need a much larger screen fraction —
        the 55%×32% cap left a 704×256 board with a crushed bottom row.
        """
        if mm_w < 50 or mm_h < 50:
            # Assume ~96 DPI logical pixels when mm geometry is missing/bogus
            mm_w = max(1, int(sw * 25.4 / 96))
            mm_h = max(1, int(sh * 25.4 / 96))

        width = int(DeckOsk.TARGET_W_MM * sw / mm_w)
        height = int(DeckOsk.TARGET_H_MM * sh / mm_h)
        n_rows = max(3, n_rows)

        if sh <= 800:
            max_w_frac, max_h_frac = 0.96, 0.38
            min_w = min(sw - 24, 1100)
            min_h = min(sh - 48, 38 * n_rows + 16)
            max_w_abs, max_h_abs = sw - 16, int(sh * 0.40)
        elif sh <= 1080:
            max_w_frac, max_h_frac = 0.84, 0.42
            min_w, min_h = 900, 46 * n_rows + 36
            max_w_abs, max_h_abs = 1500, 520
        else:
            max_w_frac, max_h_frac = 0.55, 0.32
            min_w, min_h = 640, max(280, 42 * n_rows)
            max_w_abs, max_h_abs = 1600, 520

        width = max(min_w, min(width, int(sw * max_w_frac), max_w_abs))
        height = max(min_h, min(height, int(sh * max_h_frac), max_h_abs))
        return width, height

    def __init__(self, start_shown: bool = True) -> None:
        self.kle_rows = load_main_layout()
        self.ui = UInput(
            {
                e.EV_KEY: all_keycodes(self.kle_rows),
                e.EV_REL: [e.REL_X, e.REL_Y],
            },
            name="Deck OSK",
        )
        self.sticky: set[str] = set()
        self.locked_mods: set[str] = set()
        self.held_mods: set[str] = set()
        self._mod_was_oneshot: dict[str, bool] = {}
        self._mod_was_locked: dict[str, bool] = {}
        self.fn_held = False
        self.fn_locked = False
        self._fn_was_oneshot = False
        self._fn_was_locked = False
        self.layer = "abc"
        self.buttons: dict[str, KeyHit] = {}
        self.key_meta: dict[str, KleKey | None] = {}
        self.keys: list[KeyHit] = []
        self.cursors = {
            "L": PadCursor("L", PEACH),
            "R": PadCursor("R", SKY),
            "P": PadCursor("P", POINTER),
        }
        self._neptune: NeptuneReader | None = None
        self._haptics: PadHaptics | None = None
        self._neptune_err = ""
        self._steam_blank = SteamBlankInput()
        restore_stale_osk_configs()
        self._cleaning = False
        self._visible = False
        self._pads_started = False
        self._blank_active = False
        self._toggle_token = ""
        self._b_held = False
        self.fn_on = False
        self.caps_on = False
        self.haptic_db = 0
        self.haptics_on = True
        self.haptics_move = True
        self._temp_shift_n = 0
        self._load_settings()
        self._hz = 60
        self._frame_dt = 1.0 / 60.0
        self._frame_t = time.monotonic()
        self._r3_held = False
        self._mouse_fx = 0.0
        self._mouse_fy = 0.0
        self._last_st: NeptuneState | None = None
        self._ui_lock = threading.Lock()
        self._mouse_stop = threading.Event()
        self._icons = LucideRenderer()

        atexit.register(self._cleanup)
        signal.signal(signal.SIGTERM, self._on_signal)
        signal.signal(signal.SIGINT, self._on_signal)

        self.root = tk.Tk()
        self.root.title("Deck OSK")
        self.root.configure(bg=BG, takefocus=0)
        self.root.attributes("-topmost", True)
        # notification stacks above the Plasma panel (utility/splash sit under it).
        for wtype in ("notification", "utility"):
            try:
                self.root.attributes("-type", wtype)
                break
            except tk.TclError:
                continue
        self.root.resizable(False, False)

        self._hz = _screen_hz()
        self._frame_dt = 1.0 / float(self._hz)
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        try:
            mm_w = int(self.root.winfo_screenmmwidth())
            mm_h = int(self.root.winfo_screenmmheight())
        except tk.TclError:
            mm_w = mm_h = 0
        n_rows = max(3, len(self.kle_rows))
        self.width, self.height = self._board_size(sw, sh, mm_w, mm_h, n_rows)
        if sw <= 1280:
            self.width = sw
        self._compact = self.height <= 400
        self._place_x = 0 if self.width >= sw - 2 else (sw - self.width) // 2
        self._place_y = sh - self.height
        self.root.geometry(f"{self.width}x{self.height}+{self._place_x}+{self._place_y}")
        self.root.minsize(self.width, self.height)
        self.root.maxsize(self.width, self.height)

        # Font sizes track key cell height so labels fit the keys
        pad = 2 if self._compact else 4
        chrome = pad * 2
        key_h = max(28, (self.height - chrome) / float(n_rows))
        self._icon_px = max(16, min(28, int(key_h * 0.42)))
        font_pt = max(10, min(26, int(key_h * 0.30)))
        font_small_pt = max(9, min(20, int(key_h * 0.22)))
        try:
            self.font = tkfont.Font(family="JetBrainsMono Nerd Font", size=font_pt, weight="bold")
            self.font_small = tkfont.Font(
                family="JetBrainsMono Nerd Font", size=font_small_pt, weight="bold"
            )
            _ = self.font.actual("family")
        except Exception:
            self.font = tkfont.Font(size=font_pt, weight="bold")
            self.font_small = tkfont.Font(size=font_small_pt, weight="bold")

        self._board_pad = pad
        self.board = tk.Canvas(
            self.root, bg=BG, highlightthickness=0, bd=0, takefocus=0,
        )
        self.board.pack(fill=tk.BOTH, expand=True, padx=pad, pady=pad)
        self.frame = self.board
        for w in (self.board, self.root):
            w.bind("<ButtonPress-1>", self._board_down)
            w.bind("<B1-Motion>", self._board_drag)
            w.bind("<ButtonRelease-1>", self._board_up)
            w.bind("<Motion>", self._board_hover)
            w.bind("<Enter>", self._board_enter)
            w.bind("<Leave>", self._board_leave)
        self._mouse_oneshot_hold: bool = False
        self._mouse_mod_name: str | None = None
        self._mouse_mod_t0: float = 0.0
        self._pointer_down: bool = False
        self._pointer_hovering: bool = False
        self._pointer_from_touch: bool = False
        self._leave_job: str | None = None
        self._touch: TouchscreenReader | None = None
        self._touch_seq: int = -1
        self.build_layer()
        # Re-assert size after widgets pack (Tk otherwise grows to content)
        self._apply_geometry()
        self.root.update_idletasks()
        self._layout_keys()

        self.root.bind("<Escape>", lambda _e: self.hide())
        self.root.protocol("WM_DELETE_WINDOW", self.hide)
        apply_tk_no_focus(self.root)

        # Map once so geometry/fonts settle, then show or withdraw
        self.root.update_idletasks()
        try:
            if TOGGLE_PATH.is_file():
                self._toggle_token = TOGGLE_PATH.read_text()
        except OSError:
            pass
        if start_shown:
            self.show()
        else:
            self.root.withdraw()
            _write_state(False)
        self.root.after(50, self._keep_topmost)
        # Pre-open pads in background even when hidden (faster first show)
        self.root.after(30, self._start_pads)
        # Poll toggle file — avoids SIGUSR1 killing us mid-init
        self.root.after(40, self._poll_toggle)
        threading.Thread(target=self._mouse_loop, name="osk-rs-mouse", daemon=True).start()

    def _poll_toggle(self) -> None:
        try:
            if TOGGLE_PATH.is_file():
                token = TOGGLE_PATH.read_text()
                if token != self._toggle_token:
                    self._toggle_token = token
                    self.toggle()
        except OSError:
            pass
        try:
            self.root.after(40, self._poll_toggle)
        except tk.TclError:
            pass

    def _apply_geometry(self) -> None:
        try:
            self.root.geometry(
                f"{self.width}x{self.height}+{self._place_x}+{self._place_y}"
            )
            self.root.minsize(self.width, self.height)
            self.root.maxsize(self.width, self.height)
        except tk.TclError:
            pass

    def _keep_topmost(self) -> None:
        if self._visible:
            try:
                self.root.attributes("-topmost", True)
            except tk.TclError:
                pass
        try:
            self.root.after(2000, self._keep_topmost)
        except tk.TclError:
            pass

    def _start_blank_steam(self) -> None:
        if self._blank_active or not self._visible:
            return
        try:
            self._steam_blank.start()
            self._blank_active = True
        except Exception:
            pass

    def _stop_blank_steam(self) -> None:
        if not self._blank_active:
            return
        try:
            self._steam_blank.stop()
        except Exception:
            pass
        self._blank_active = False

    def _start_pads(self) -> None:
        if self._pads_started:
            return
        self._pads_started = True
        try:
            self._neptune = NeptuneReader()
            self._haptics = PadHaptics(self._neptune)
            self._haptics.gain_db = self.haptic_db
        except OSError as exc:
            self._neptune_err = str(exc)
        # Extra things here: keep the poll loop for mouse/touch blob animation
        # even when the Neptune pad reader is unavailable.
        self._poll_pads()

    def _on_signal(self, _signum: int, _frame: object) -> None:
        self._cleanup()
        try:
            self.root.destroy()
        except Exception:
            pass
        raise SystemExit(0)

    def _release_mouse_buttons(self) -> None:
        if not self._r3_held:
            return
        self._r3_held = False
        try:
            with self._ui_lock:
                self.ui.write(e.EV_KEY, e.BTN_LEFT, 0)
                self.ui.syn()
        except Exception:
            pass

    def _stick_axis(self, v: int) -> float:
        if abs(v) < STICK_DEAD:
            return 0.0
        sign = 1.0 if v > 0 else -1.0
        mag = (abs(v) - STICK_DEAD) / float(STICK_MAX - STICK_DEAD)
        mag = max(0.0, min(1.0, mag)) ** STICK_GAMMA
        return sign * mag

    def _mouse_loop(self) -> None:
        while not self._mouse_stop.is_set():
            dt = self._frame_dt
            st = self._last_st
            if self._visible and st is not None:
                try:
                    self._drive_stick_mouse(st, dt)
                except Exception:
                    pass
            self._mouse_stop.wait(max(0.001, dt))

    def _drive_stick_mouse(self, st: NeptuneState, dt: float) -> None:
        sx, sy = st.stick_r
        # Raw +Y is stick up; screen +Y is down.
        self._mouse_fx += self._stick_axis(sx) * STICK_SPEED * dt
        self._mouse_fy += -self._stick_axis(sy) * STICK_SPEED * dt
        dx = int(self._mouse_fx)
        dy = int(self._mouse_fy)
        self._mouse_fx -= dx
        self._mouse_fy -= dy
        r3 = bool(st.buttons & BTN_R3)
        with self._ui_lock:
            moved = False
            if dx:
                self.ui.write(e.EV_REL, e.REL_X, dx)
                moved = True
            if dy:
                self.ui.write(e.EV_REL, e.REL_Y, dy)
                moved = True
            if r3 != self._r3_held:
                self._r3_held = r3
                self.ui.write(e.EV_KEY, e.BTN_LEFT, 1 if r3 else 0)
                moved = True
            if moved:
                self.ui.syn()

    def _release_all_mods(self) -> None:
        for name in list(self.sticky) + list(self.locked_mods) + list(self.held_mods):
            try:
                self.set_mod(name, False)
            except Exception:
                pass
        self.sticky.clear()
        self.locked_mods.clear()
        self.held_mods.clear()
        self.fn_held = False
        self.fn_locked = False
        self._mod_was_oneshot.clear()
        self._mod_was_locked.clear()
        with self._ui_lock:
            for code in MODIFIERS.values():
                try:
                    self.ui.write(e.EV_KEY, code, 0)
                except Exception:
                    pass
            try:
                self.ui.syn()
            except Exception:
                pass

    def _cleanup(self) -> None:
        if self._cleaning:
            return
        self._cleaning = True
        try:
            self._stop_touchscreen()
        except Exception:
            pass
        try:
            self._stop_blank_steam()
        except Exception:
            pass
        try:
            self._mouse_stop.set()
            self._release_all_keys()
            self._release_all_mods()
            self._release_mouse_buttons()
            self.ui.close()
        except Exception:
            pass
        if self._haptics:
            try:
                self._haptics.close()
            except Exception:
                pass
            self._haptics = None
        if self._neptune:
            try:
                self._neptune.close()
            except Exception:
                pass
            self._neptune = None
        try:
            STATE_PATH.unlink(missing_ok=True)
        except Exception:
            pass

    def set_mod(self, name: str, pressed: bool) -> None:
        code = MODIFIERS[name]
        with self._ui_lock:
            self.ui.write(e.EV_KEY, code, 1 if pressed else 0)
            self.ui.syn()

    def _emit_key(self, code: int, pressed: bool) -> None:
        with self._ui_lock:
            self.ui.write(e.EV_KEY, code, 1 if pressed else 0)
            self.ui.syn()

    def _holder_state(self, holder: object) -> tuple[int | None, bool]:
        if isinstance(holder, PadCursor):
            return holder.held_code, holder.held_temp_shift
        if holder == "mouse":
            cur = self.cursors.get("P")
            if cur is not None:
                return cur.held_code, cur.held_temp_shift
        return None, False

    def _set_holder_state(self, holder: object, code: int | None, temp_shift: bool) -> None:
        if isinstance(holder, PadCursor):
            holder.held_code = code
            holder.held_temp_shift = temp_shift
            return
        if holder == "mouse":
            cur = self.cursors.get("P")
            if cur is not None:
                cur.held_code = code
                cur.held_temp_shift = temp_shift

    def _key_down(self, code: int, holder: object, *, with_shift: bool = False) -> None:
        if holder == "mouse":
            holder = self.cursors["P"]
        self._key_up(holder)
        temp_shift = bool(with_shift) and not self._shift_down()
        if temp_shift:
            if self._temp_shift_n == 0:
                self._emit_key(e.KEY_LEFTSHIFT, True)
            self._temp_shift_n += 1
        self._emit_key(code, True)
        self._set_holder_state(holder, code, temp_shift)

    def _key_up(self, holder: object) -> None:
        if holder == "mouse":
            holder = self.cursors["P"]
        code, temp_shift = self._holder_state(holder)
        if code is None:
            return
        # Explicit 0 + syn stops compositor auto-repeat immediately.
        with self._ui_lock:
            self.ui.write(e.EV_KEY, code, 0)
            self.ui.syn()
        self._set_holder_state(holder, None, False)
        if temp_shift:
            self._temp_shift_n = max(0, self._temp_shift_n - 1)
            if self._temp_shift_n == 0 and not self._shift_down():
                with self._ui_lock:
                    self.ui.write(e.EV_KEY, e.KEY_LEFTSHIFT, 0)
                    self.ui.syn()

    def _release_all_keys(self) -> None:
        for cur in self.cursors.values():
            self._key_up(cur)
        if self._temp_shift_n:
            self._temp_shift_n = 0
            if not self._shift_down():
                try:
                    self._emit_key(e.KEY_LEFTSHIFT, False)
                except Exception:
                    pass

    def tap(self, code: int, with_shift: bool = False) -> None:
        shift_held = self._shift_down()
        need_temp_shift = with_shift and not shift_held
        with self._ui_lock:
            if need_temp_shift:
                self.ui.write(e.EV_KEY, e.KEY_LEFTSHIFT, 1)
                self.ui.syn()
            self.ui.write(e.EV_KEY, code, 1)
            self.ui.syn()
            self.ui.write(e.EV_KEY, code, 0)
            self.ui.syn()
            if need_temp_shift:
                self.ui.write(e.EV_KEY, e.KEY_LEFTSHIFT, 0)
                self.ui.syn()

    def show(self) -> None:
        self._visible = True
        _write_state(True)
        try:
            self.root.deiconify()
            self._apply_geometry()
            self.root.lift()
            self.root.attributes("-topmost", True)
        except tk.TclError:
            pass
        apply_tk_no_focus(self.root)
        # Apply OSK Steam Input mapping (pads unbound; rest kept)
        self.root.after(0, self._start_blank_steam)
        self.root.after(0, self._keep_topmost)
        self.root.after(80, self._apply_geometry)
        self.root.after(100, self._layout_keys)
        self.root.after(120, self._start_touchscreen)
        self.root.after(16, self._touch_tick)

    def hide(self) -> None:
        """Hide without exiting — daemon stays warm for next Meta+K."""
        self._visible = False
        _write_state(False)
        self._b_held = True  # ignore B until release so show isn't instantly dismissed
        self._mouse_oneshot_hold = False
        self._mouse_mod_name = None
        self._pointer_down = False
        self._pointer_hovering = False
        self._pointer_from_touch = False
        self._cancel_leave()
        self._stop_touchscreen()
        self.fn_on = False
        self.fn_held = False
        self.fn_locked = False
        self.layer = "abc"
        self._stop_blank_steam()
        self._release_all_keys()
        self._release_all_mods()
        self._release_mouse_buttons()
        ptr = self.cursors.get("P")
        if ptr is not None:
            ptr.active = False
            ptr.pressed = False
            ptr.pressure = 0
            ptr.hover = None
            ptr.touch_key = None
            ptr.morph_key = None
            ptr.oneshot_hold = False
            ptr.mod_hold_name = None
        self.restyle_mods()
        self._hide_pad_dots()
        try:
            self.root.withdraw()
        except tk.TclError:
            pass

    def toggle(self) -> None:
        if self._visible:
            self.hide()
        else:
            self.show()

    def clear_frame(self) -> None:
        try:
            self.board.delete("all")
        except tk.TclError:
            pass
        self.buttons.clear()
        self.keys.clear()
        for c in self.cursors.values():
            c.hover = None
            c.touch_key = None
            c.blob = 0
            c.blob_key = 0
            c.oval = 0
            c.pip = 0
            c.blob_img = None
            c.blob_ck = None
            c.morph_on = False
            c.morph_key = None
            c.gap_t = 0.0
            c.press_t = 0.0
            c.switch_down = False
            c.was_key = False

    def build_layer(self) -> None:
        self.clear_frame()
        self.key_meta.clear()
        self._layout_keys()

    def _repeatable(self, hit: KeyHit | None) -> bool:
        resolved = self._resolved(hit)
        if resolved is None:
            return False
        _label, action, sticky = resolved
        if action in ("hide", "fn", "mod", "noop", "layer:settings", "layer:main", "haptic_toggle"):
            return False
        if sticky in MODIFIERS:
            return False
        if action in ("haptic_db+", "haptic_db-"):
            return True
        if action == e.KEY_CAPSLOCK or hit.label in ("Caps", "Caps Lock"):
            return False
        return isinstance(action, int) or hit.label in SHIFT_TAP

    def _repeat_gap(self, held_for: float, pressure: int = 0) -> float:
        t = max(0.0, held_for - REPEAT_DELAY)
        u = 1.0 - math.exp(-0.55 * t)
        gap = REPEAT_GAP_START + (REPEAT_GAP_MIN - REPEAT_GAP_START) * u
        if pressure > PRESS_PRESSURE:
            p = max(0.0, min(1.0, (pressure - PRESS_PRESSURE) / 5200.0))
            gap *= 1.0 - 0.22 * p
        return max(REPEAT_GAP_MIN * 0.85, gap)

    def _shift_down(self) -> bool:
        return "Shift" in self.sticky or "Shift" in self.locked_mods or "Shift" in self.held_mods

    def _fn_layer(self) -> bool:
        return self.fn_on or self.fn_held or self.fn_locked

    def _mod_lit(self, name: str) -> bool:
        return name in self.sticky or name in self.locked_mods or name in self.held_mods

    def _mod_token(self, hit: KeyHit | None) -> str | None:
        if hit is None:
            return None
        if hit.action == "fn":
            if self.layer == "settings":
                return None
            return "Fn"
        if hit.action == "mod" or hit.sticky in MODIFIERS:
            name = hit.sticky or hit.label
            if name in MODIFIERS:
                return name
        return None

    def _begin_mod(self, name: str) -> None:
        if name == "Fn":
            self._fn_was_oneshot = self.fn_on and not self.fn_held and not self.fn_locked
            self._fn_was_locked = self.fn_locked
            self.fn_held = True
            self.fn_on = True
            self.restyle_mods()
            return
        self._mod_was_oneshot[name] = name in self.sticky
        self._mod_was_locked[name] = name in self.locked_mods
        self.held_mods.add(name)
        self.set_mod(name, True)
        self.restyle_mods()

    def _end_mod(self, name: str, *, held_long: bool, consumed: bool = False) -> None:
        if consumed:
            if name == "Fn":
                self.fn_held = False
                if not self.fn_locked:
                    self.fn_on = False
                self.restyle_mods()
                return
            self.held_mods.discard(name)
            self._mod_was_oneshot.pop(name, None)
            self._mod_was_locked.pop(name, None)
            if name not in self.sticky and name not in self.locked_mods:
                self.set_mod(name, False)
            self.restyle_mods()
            return
        if name == "Fn":
            self.fn_held = False
            if self.layer == "settings":
                self.fn_on = False
                self.fn_locked = False
                self.restyle_mods()
                return
            if self._fn_was_locked:
                self.fn_locked = False
                self.fn_on = False
            elif held_long:
                self.fn_locked = True
                self.fn_on = False
            elif self._fn_was_oneshot:
                self.fn_on = False
            else:
                self.fn_on = True
            self.restyle_mods()
            return
        self.held_mods.discard(name)
        if self._mod_was_locked.get(name):
            self.locked_mods.discard(name)
            self.sticky.discard(name)
        elif held_long:
            self.sticky.discard(name)
            self.locked_mods.add(name)
        elif self._mod_was_oneshot.get(name):
            self.sticky.discard(name)
        else:
            self.sticky.add(name)
        self._mod_was_oneshot.pop(name, None)
        self._mod_was_locked.pop(name, None)
        if name not in self.held_mods and name not in self.sticky and name not in self.locked_mods:
            self.set_mod(name, False)
        elif name in self.sticky or name in self.locked_mods:
            self.set_mod(name, True)
        self.restyle_mods()

    def _release_oneshots(self) -> None:
        changed = False
        for name in list(self.sticky):
            self.sticky.discard(name)
            if name not in self.held_mods and name not in self.locked_mods:
                try:
                    self.set_mod(name, False)
                except Exception:
                    pass
                changed = True
        if self.fn_on and not self.fn_held and not self.fn_locked:
            self.fn_on = False
            changed = True
        if changed:
            self.restyle_mods()

    def _pointer(self) -> PadCursor:
        return self.cursors["P"]

    def _event_board_xy(self, ev: tk.Event) -> tuple[float, float] | None:
        # Extra things here: touchscreens often deliver root coords reliably while
        # widget-local x/y are wrong until the mouse has Enter'd the canvas.
        try:
            bx = float(ev.x_root) - float(self.board.winfo_rootx())
            by = float(ev.y_root) - float(self.board.winfo_rooty())
        except (TypeError, ValueError, tk.TclError, AttributeError):
            try:
                bx, by = float(ev.x), float(ev.y)
            except (TypeError, ValueError, tk.TclError, AttributeError):
                return None
        bw = max(1, self.board.winfo_width())
        bh = max(1, self.board.winfo_height())
        if bx < -8 or by < -8 or bx > bw + 8 or by > bh + 8:
            return None
        return max(0.0, min(bw - 1.0, bx)), max(0.0, min(bh - 1.0, by))

    def _cancel_leave(self) -> None:
        job = self._leave_job
        if job is None:
            return
        self._leave_job = None
        try:
            self.root.after_cancel(job)
        except (tk.TclError, ValueError):
            pass

    def _pointer_set_xy(self, x: float, y: float) -> None:
        cur = self._pointer()
        fw = max(1, self.board.winfo_width())
        fh = max(1, self.board.winfo_height())
        cur.kx = max(0.0, min(1.0, float(x) / fw))
        cur.ky = max(0.0, min(1.0, float(y) / fh))
        cur.tx, cur.ty = cur.kx, cur.ky
        cur.smooth_on = True

    def _pointer_press_force(self, cur: PadCursor) -> None:
        # Extra things here: mouse/touch has no pad force — synthesize an MX click.
        if self._pointer_down:
            t0 = getattr(self, "_pointer_t0", time.monotonic())
            held = time.monotonic() - t0
            extra = min(1.0, max(0.0, held - 0.18) / 0.55)
            cur.pressure = int(PRESS_PRESSURE + (MX_F_BOTTOM - PRESS_PRESSURE) * extra)
            cur.pressed = True
            cur.switch_down = True
        else:
            cur.pressure = 0
            cur.pressed = False
            if cur.switch_down and cur.press_t < MX_X_ACT:
                cur.switch_down = False

    def _start_touchscreen(self) -> None:
        # Extra things here: XWayland only delivers touch to this window while the
        # mouse cursor is over it — read the FTS digitizer directly instead.
        self._stop_touchscreen()
        try:
            sw = int(self.root.winfo_screenwidth())
            sh = int(self.root.winfo_screenheight())
        except tk.TclError:
            sw, sh = 1280, 800
        reader = TouchscreenReader(sw, sh)
        # Grab so taps aren't lost to the window under the (elsewhere) mouse cursor.
        if not reader.start(grab=True):
            return
        self._touch = reader
        self._touch_seq = -1
        self.root.after(16, self._touch_tick)

    def _touch_tick(self) -> None:
        if not self._visible:
            return
        try:
            self._drain_touchscreen()
            if self._touch is not None and (
                self._pointer_from_touch or self._pointer_down or self._pointer_hovering
                or any(c.active for c in self.cursors.values())
            ):
                now = time.monotonic()
                dt = now - self._frame_t
                if dt >= 0.008:
                    self._frame_t = now
                    self._step_pad_cursors(max(1e-4, min(0.05, dt)))
        except Exception as exc:
            try:
                with open("/tmp/deck-osk-touch.log", "a", encoding="utf-8") as fh:
                    fh.write(f"touch_tick err: {exc!r}\n")
            except OSError:
                pass
        if self._visible:
            self.root.after(16, self._touch_tick)

    def _stop_touchscreen(self) -> None:
        touch = self._touch
        self._touch = None
        self._touch_seq = -1
        if touch is not None:
            touch.stop()
        if self._pointer_from_touch and self._pointer_down:
            self._pointer_up_at(None)
        self._pointer_from_touch = False

    def _drain_touchscreen(self) -> None:
        touch = self._touch
        if touch is None or not self._visible:
            return
        seq, sample = touch.snapshot()
        if seq == self._touch_seq:
            return
        self._touch_seq = seq
        try:
            brx = float(self.board.winfo_rootx())
            bry = float(self.board.winfo_rooty())
            bw = max(1, self.board.winfo_width())
            bh = max(1, self.board.winfo_height())
            sw = max(1, int(self.root.winfo_screenwidth()))
            sh = max(1, int(self.root.winfo_screenheight()))
        except tk.TclError:
            return

        def board_xy(sx: float, sy: float) -> tuple[float, float, bool]:
            bx = sx - brx
            by = sy - bry
            inside = -12.0 <= bx < bw + 12.0 and -12.0 <= by < bh + 12.0
            return (
                max(0.0, min(bw - 1.0, bx)),
                max(0.0, min(bh - 1.0, by)),
                inside,
            )

        # Extra things here: auto-pick axis orientation so a finger on the OSK
        # counts even if the digitizer portrait mapping is flipped.
        rx, ry = float(sample.raw_x), float(sample.raw_y)
        xm, ym = float(max(1, touch.x_max)), float(max(1, touch.y_max))
        cands = [
            (ry * (sw - 1) / ym, (sh - 1) - rx * (sh - 1) / xm),
            (ry * (sw - 1) / ym, rx * (sh - 1) / xm),
            ((ym - ry) * (sw - 1) / ym, (sh - 1) - rx * (sh - 1) / xm),
            ((ym - ry) * (sw - 1) / ym, rx * (sh - 1) / xm),
            (rx * (sw - 1) / xm, (sh - 1) - ry * (sh - 1) / ym),
            (rx * (sw - 1) / xm, ry * (sh - 1) / ym),
        ]
        chosen: tuple[float, float, bool] | None = None
        for sx, sy in cands:
            bx, by, inside = board_xy(sx, sy)
            if inside:
                chosen = (bx, by, True)
                break
        if chosen is None:
            bx, by, inside = board_xy(float(sample.x), float(sample.y))
            chosen = (bx, by, inside)
        x, y, inside = chosen
        try:
            with open("/tmp/deck-osk-touch.log", "a", encoding="utf-8") as fh:
                fh.write(
                    f"drain down={sample.down} raw=({sample.raw_x},{sample.raw_y}) "
                    f"board=({x:.0f},{y:.0f}) inside={inside} "
                    f"geom={brx:.0f},{bry:.0f} {bw}x{bh}\n"
                )
        except OSError:
            pass

        if sample.down:
            if not inside and not self._pointer_from_touch:
                return
            if not self._pointer_from_touch or not self._pointer_down:
                self._pointer_from_touch = True
                self._pointer_down_at(x, y)
            else:
                self._pointer_move_at(x, y)
            return
        if self._pointer_from_touch:
            self._pointer_up_at((x, y) if inside else None)
            self._pointer_from_touch = False

    def _pointer_down_at(self, x: float, y: float) -> None:
        self._cancel_leave()
        cur = self._pointer()
        self._pointer_down = True
        self._pointer_hovering = True
        self._pointer_t0 = time.monotonic()
        self._pointer_set_xy(x, y)
        hit = self._hit_at_xy(x, y)
        cur.active = True
        cur.hover = hit
        cur.touch_key = hit
        cur.morph_key = hit
        self._pointer_press_force(cur)
        if hit is None:
            return
        mod = self._mod_token(hit)
        if mod is not None:
            self._begin_mod(mod)
            self._mouse_mod_name = mod
            self._mouse_mod_t0 = time.monotonic()
            cur.mod_hold_name = mod
            cur.mod_hold_t0 = self._mouse_mod_t0
            self._mouse_oneshot_hold = False
            return
        self._mouse_oneshot_hold = self._fire_down(hit, cur)
        cur.oneshot_hold = self._mouse_oneshot_hold

    def _pointer_move_at(self, x: float, y: float) -> None:
        cur = self._pointer()
        if not self._pointer_down and not cur.active:
            return
        self._cancel_leave()
        self._pointer_set_xy(x, y)
        hit = self._hit_at_xy(x, y)
        cur.hover = hit
        if hit is not None:
            cur.touch_key = hit
        self._pointer_press_force(cur)
        if self._mouse_mod_name is None:
            return
        self._sync_mod_slide(cur, hit)

    def _pointer_up_at(self, xy: tuple[float, float] | None) -> None:
        self._cancel_leave()
        cur = self._pointer()
        hit = None
        if xy is not None:
            x, y = xy
            self._pointer_set_xy(x, y)
            hit = self._hit_at_xy(x, y)
            cur.hover = hit
        else:
            hit = cur.hover
        self._pointer_down = False
        cur.pressed = False
        cur.pressure = 0
        if self._mouse_mod_name is not None:
            consumed = cur.held_code is not None
            if not consumed and hit is not None and self._mod_token(hit) is None:
                consumed = self._fire_down(hit, cur)
            self._key_up(cur)
            self._end_mod(
                self._mouse_mod_name,
                held_long=False if consumed else time.monotonic() - self._mouse_mod_t0 >= MOD_HOLD_S,
                consumed=consumed,
            )
            self._mouse_mod_name = None
            cur.mod_hold_name = None
        else:
            self._key_up(cur)
        if self._mouse_oneshot_hold or cur.oneshot_hold:
            self._mouse_oneshot_hold = False
            cur.oneshot_hold = False
            self._release_oneshots()
        cur.active = True
        # Don't leave a ghost blob at the old mouse position after a finger lift.
        self._pointer_hovering = False
        self._leave_job = self.root.after(100, self._board_leave_commit)

    def _board_down(self, ev: tk.Event) -> None:
        if self._pointer_from_touch:
            return
        xy = self._event_board_xy(ev)
        if xy is None:
            return
        self._pointer_down_at(*xy)

    def _board_drag(self, ev: tk.Event) -> None:
        if self._pointer_from_touch:
            return
        xy = self._event_board_xy(ev)
        if xy is None:
            return
        self._pointer_move_at(*xy)

    def _board_hover(self, ev: tk.Event) -> None:
        if self._pointer_down or self._pointer_from_touch:
            return
        # State bit: Motion with button down is reported as B1-Motion on Tk.
        if getattr(ev, "state", 0) & 0x0100:
            return
        xy = self._event_board_xy(ev)
        if xy is None:
            return
        x, y = xy
        self._cancel_leave()
        cur = self._pointer()
        self._pointer_hovering = True
        self._pointer_set_xy(x, y)
        hit = self._hit_at_xy(x, y)
        cur.active = True
        cur.pressed = False
        cur.pressure = 0
        cur.switch_down = False
        cur.hover = hit
        cur.touch_key = hit
        if hit is not None:
            cur.morph_key = hit

    def _board_enter(self, ev: tk.Event) -> None:
        if self._pointer_from_touch:
            return
        self._cancel_leave()
        if not self._pointer_down:
            self._board_hover(ev)

    def _board_leave(self, _ev: tk.Event | None = None) -> None:
        if self._pointer_down or self._pointer_from_touch:
            return
        self._cancel_leave()
        self._leave_job = self.root.after(40, self._board_leave_commit)

    def _board_leave_commit(self) -> None:
        self._leave_job = None
        if self._pointer_down or self._pointer_from_touch:
            return
        try:
            px = self.root.winfo_pointerx() - self.board.winfo_rootx()
            py = self.root.winfo_pointery() - self.board.winfo_rooty()
            bw = max(1, self.board.winfo_width())
            bh = max(1, self.board.winfo_height())
            if 0 <= px < bw and 0 <= py < bh and self._pointer_hovering:
                return
        except tk.TclError:
            pass
        cur = self._pointer()
        self._pointer_hovering = False
        cur.active = False
        cur.hover = None
        cur.touch_key = None
        cur.morph_key = None
        cur.blob_ck = None
        try:
            if cur.blob:
                self.board.itemconfigure(cur.blob, state="hidden")
            if cur.pip:
                self.board.itemconfigure(cur.pip, state="hidden")
        except tk.TclError:
            pass
        self._refresh_highlights()

    def _board_up(self, ev: tk.Event | None = None) -> None:
        if self._pointer_from_touch:
            return
        xy = None
        if ev is not None:
            xy = self._event_board_xy(ev)
        self._pointer_up_at(xy)

    def _layout_keys(self) -> None:
        try:
            bw = max(1, int(self.board.winfo_width()))
            bh = max(1, int(self.board.winfo_height()))
        except tk.TclError:
            return
        if bw < 8 or bh < 8:
            return
        self.board.delete("all")
        self.keys.clear()
        self.buttons.clear()
        for c in self.cursors.values():
            c.blob = 0
            c.blob_key = 0
            c.oval = 0
            c.pip = 0
            c.blob_img = None
            c.blob_ck = None
            c.morph_on = False
            c.morph_key = None
            c.gap_t = 0.0
            c.press_t = 0.0
            c.switch_down = False
            c.was_key = False
            c.hover = None
            c.touch_key = None
        gap = 1.0 if self._compact else 2.0
        rows = self.kle_rows
        n_rows = max(1, len(rows))
        row_h = (bh - gap * (n_rows - 1)) / float(n_rows)
        y = 0.0
        for row in rows:
            total_w = sum(max(0.5, kk.width) for kk in row) or 1.0
            x = 0.0
            for kk in row:
                cell_w = (max(0.5, kk.width) / total_w) * bw
                text, shift_text, icon = self._captions_for(kk.label, kk.sticky, kk.action, kk)
                hit = KeyHit(
                    kk.label, kk.action, sticky=kk.sticky, width=kk.width,
                    text=text, shift_text=shift_text, icon=icon,
                    fn_text=kk.fn_text, fn_action=kk.fn_action,
                    x=x + gap * 0.5,
                    y=y + gap * 0.5,
                    w=max(4.0, cell_w - gap),
                    h=max(4.0, row_h - gap),
                )
                hit.rect = self.board.create_rectangle(
                    hit.x, hit.y, hit.x + hit.w, hit.y + hit.h,
                    fill=SURFACE, outline=BG, width=2, tags=("keybg",),
                )
                hit.text_id = self.board.create_text(
                    hit.x + hit.w / 2.0, hit.y + hit.h / 2.0,
                    text="", fill=TEXT, font=self.font, tags=("keyfg",),
                )
                hit.img_id = self.board.create_image(
                    hit.x + hit.w / 2.0, hit.y + hit.h / 2.0,
                    state="hidden", tags=("keyfg",),
                )
                hit.lock_id = self.board.create_image(
                    hit.x + 3.0, hit.y + 3.0,
                    anchor="nw", state="hidden", tags=("keyfg",),
                )
                self.keys.append(hit)
                self.buttons[hit.label] = hit
                self.key_meta[hit.label] = kk
                self._paint_key(hit)
                x += cell_w
            y += row_h + gap
        self._init_pad_dots()

    def _captions_for(
        self,
        label: str,
        sticky: str | None,
        action: int | str,
        kle: KleKey | None,
    ) -> tuple[str, str, str | None]:
        if kle is not None:
            return kle.text, kle.shift_text, kle.icon
        base = label.rstrip("0123456789") if sticky else label
        icon = icon_name_for(base)
        if icon:
            return "", "", icon
        if len(base) == 1 and base.isalpha():
            return base.lower(), base.upper(), None
        if label in SHIFT_TAP:
            return label, label, None
        return base.lower() if base.isalpha() else base, base, None

    def _is_caps(self, hit: KeyHit) -> bool:
        return hit.action == e.KEY_CAPSLOCK or hit.label in ("Caps", "Caps Lock")

    def _fnable(self, hit: KeyHit) -> bool:
        return bool(hit.fn_action) or hit.action == "fn"

    def _settings_action_for(self, hit: KeyHit | None) -> str | None:
        if hit is None:
            return None
        return {
            "Esc": "layer:main",
            "↑": "haptic_db+",
            "↓": "haptic_db-",
            "←": "haptic_toggle",
            "→": "haptic_move_toggle",
        }.get(hit.label)

    def _resolved(
        self, hit: KeyHit | None,
    ) -> tuple[str, int | str, str | None] | None:
        if hit is None:
            return None
        if self.layer == "settings":
            act = self._settings_action_for(hit)
            if act is not None:
                return hit.label, act, None
            if hit.action == "mod" or hit.sticky in MODIFIERS:
                return hit.label, hit.action, hit.sticky
            return hit.label, "noop", None
        if self._fn_layer():
            if hit.action == "fn" or hit.action == "mod" or hit.sticky in MODIFIERS:
                return hit.label, hit.action, hit.sticky
            if hit.fn_action is not None:
                return hit.label, hit.fn_action, None
            return hit.label, "noop", None
        return hit.label, hit.action, hit.sticky

    def _base_style(self, hit: KeyHit) -> tuple[str, str]:
        is_mod = hit.action == "mod" or hit.action == "fn" or (
            hit.sticky in MODIFIERS if hit.sticky else False
        )
        active = bool(hit.sticky and self._mod_lit(hit.sticky))
        if hit.action == "fn" and self._fn_layer():
            active = True
        if self._is_caps(hit) and self.caps_on:
            active = True
        if active:
            return MAUVE, BG
        if self.layer == "settings":
            if self._settings_action_for(hit) == "haptic_toggle" and self.haptics_on:
                return MAUVE, BG
            if self._settings_action_for(hit) == "haptic_move_toggle" and self.haptics_move:
                return MAUVE, BG
            if self._settings_action_for(hit):
                return SURFACE2, TEXT
            return DIM_BG, DIM_FG
        if self._fn_layer() and not self._fnable(hit):
            return DIM_BG, DIM_FG
        if is_mod or isinstance(hit.action, str):
            return SURFACE2, TEXT
        if self._fn_layer() and hit.fn_action:
            return SURFACE2, TEXT
        return SURFACE, TEXT

    def _hit_icon(self, hit: KeyHit) -> str | None:
        shifted = self._shift_down()
        if self._is_caps(hit) or hit.icon in ("case-lower", "case-upper"):
            return "case-upper" if self.caps_on else "case-lower"
        if hit.icon:
            return hit.icon
        return icon_name_for(hit.label, shifted or self.caps_on)

    def _paint_key(self, hit: KeyHit, hover: str | None = None) -> None:
        bg, fg = self._base_style(hit)
        border = BG
        if hover:
            fg = _invert_color(hover)
        shifted = self._shift_down()
        setting = self._settings_action_for(hit) if self.layer == "settings" else None
        fn_act = hit.fn_action if (self._fn_layer() and self.layer != "settings") else None
        if setting == "layer:main" or fn_act == "layer:settings":
            text, icon = "", "settings"
        elif setting in ("haptic_db+", "haptic_db-"):
            sign = "+" if setting == "haptic_db+" else "-"
            text, icon = f"dull{sign}\n{self.haptic_db:+d}", None
        elif setting == "haptic_toggle":
            text, icon = "", "vibrate" if self.haptics_on else "vibrate-off"
        elif setting == "haptic_move_toggle":
            text, icon = "", "move"
        elif self.layer == "settings":
            text, icon = "", None
        elif self._fn_layer() and hit.fn_text:
            text = hit.fn_text
            icon = None
        elif len(hit.text) == 1 and hit.text.isalpha():
            upper = self.caps_on ^ shifted
            text = hit.text.upper() if upper else hit.text.lower()
            icon = None
        else:
            text = hit.shift_text if shifted and hit.shift_text else hit.text
            icon = self._hit_icon(hit)
        img = self._icons.image(icon, self._icon_px, fg) if icon else None
        locked = (hit.sticky is not None and hit.sticky in self.locked_mods) or (
            hit.action == "fn" and self.fn_locked
        )
        lock_px = max(10, int(self._icon_px * 0.48))
        lock_img = self._icons.image("lock", lock_px, fg) if locked else None
        style_ck = (bg, fg, text, icon, locked, hover)
        if hit.style_ck == style_ck:
            return
        hit.style_ck = style_ck
        try:
            self.board.itemconfigure(hit.rect, fill=bg, outline=border)
            if img is not None:
                hit.img_ref = img
                self.board.itemconfigure(hit.img_id, image=img, state="normal")
                self.board.itemconfigure(hit.text_id, text="")
            else:
                hit.img_ref = None
                self.board.itemconfigure(hit.img_id, state="hidden")
                self.board.itemconfigure(
                    hit.text_id,
                    text=text,
                    fill=fg,
                    font=self.font_small if len(text) > 2 else self.font,
                )
            if lock_img is not None and hit.lock_id:
                hit.lock_img_ref = lock_img
                self.board.coords(hit.lock_id, hit.x + 3.0, hit.y + 3.0)
                self.board.itemconfigure(hit.lock_id, image=lock_img, state="normal")
            elif hit.lock_id:
                hit.lock_img_ref = None
                self.board.itemconfigure(hit.lock_id, state="hidden")
        except tk.TclError:
            pass

    def restyle_mods(self) -> None:
        self._blob_sym_ck = None
        self._refresh_highlights()

    def _init_pad_dots(self) -> None:
        for cur in self.cursors.values():
            if cur.blob:
                continue
            cur.blob = self.board.create_image(
                0, 0, image="", anchor="nw", state="hidden", tags=("meta",),
            )
            cur.blob_key = 0
            cur.oval = 0
            cur.pip = self.board.create_oval(
                0, 0, 6, 6,
                fill=TEXT, outline="",
                state="hidden", tags=("pad",),
            )
        try:
            self.board.tag_raise("meta")
            self.board.tag_raise("keyfg")
            self.board.tag_raise("pad")
        except tk.TclError:
            pass

    def _hide_pad_dots(self) -> None:
        try:
            for cur in self.cursors.values():
                if cur.blob:
                    self.board.itemconfigure(cur.blob, state="hidden")
                if cur.pip:
                    self.board.itemconfigure(cur.pip, state="hidden")
                cur.morph_on = False
                cur.gap_t = 0.0
                cur.press_t = 0.0
                cur.switch_down = False
                cur.was_key = False
                cur.morph_key = None
                cur.blob_ck = None
                cur.blob_buried = False
        except tk.TclError:
            pass

    def _inside_key(self, hit: KeyHit, px: float, py: float, pad: float = 0.0) -> bool:
        return (
            hit.x - pad <= px <= hit.x + hit.w + pad
            and hit.y - pad <= py <= hit.y + hit.h + pad
        )

    def _pick_hover(self, cur: PadCursor, fx: float, fy: float) -> KeyHit | None:
        raw = self._hit_at_xy(fx, fy)
        if cur.hover is None:
            if raw is not None and self._inside_key(raw, fx, fy, pad=1.0):
                return raw
            return None
        if self._inside_key(cur.hover, fx, fy, pad=HOVER_STICK_PX):
            if (
                raw is not None
                and raw is not cur.hover
                and self._inside_key(raw, fx, fy, pad=0.0)
            ):
                return raw
            return cur.hover
        if raw is not None and self._inside_key(raw, fx, fy, pad=1.0):
            return raw
        return None

    def _key_edge_dist(self, hit: KeyHit, px: float, py: float) -> float:
        dx = max(hit.x - px, 0.0, px - (hit.x + hit.w))
        dy = max(hit.y - py, 0.0, py - (hit.y + hit.h))
        return math.hypot(dx, dy)

    def _nearest_key(self, px: float, py: float) -> tuple[KeyHit | None, float]:
        best: KeyHit | None = None
        best_d = 1e18
        for hit in self.keys:
            if hit.w <= 1 or hit.h <= 1:
                continue
            d = self._key_edge_dist(hit, px, py)
            if d < best_d:
                best_d = d
                best = hit
        return best, best_d

    def _pad_xy_root(self, kx: float, ky: float) -> tuple[float, float]:
        fw = max(1, self.board.winfo_width())
        fh = max(1, self.board.winfo_height())
        return kx * fw, ky * fh

    def _draw_pip(self, cur: PadCursor, fx: float, fy: float, pressed: bool, scale: float = 1.0) -> None:
        d = float(CURSOR_D + (8 if pressed else 0)) * max(0.28, scale)
        pip = d * (0.16 if pressed else 0.13)
        self.board.coords(cur.pip, fx - pip, fy - pip, fx + pip, fy + pip)
        self.board.itemconfigure(cur.pip, state="normal", fill=TEXT)

    def _blob_fill_to(self, cur: PadCursor, fx: float, fy: float) -> str:
        return lighten_hex(cur.color, 0.14)

    def _far_grad_target(
        self, fx: float, fy: float, key: tuple[float, float, float, float, float],
    ) -> tuple[float, float]:
        return far_box_point(fx, fy, key[0], key[1], key[2], key[3])

    def _shared_hover_key(self) -> KeyHit | None:
        left, right = self.cursors["L"], self.cursors["R"]
        if not (left.active and right.active):
            return None
        if left.hover is not None and left.hover is right.hover:
            return left.hover
        return None

    def _blit_blob(
        self,
        cur: PadCursor,
        fx: float,
        fy: float,
        cr: float,
        key: tuple[float, float, float, float, float] | None,
        press_t: float,
        moving: bool,
        buried: bool = False,
    ) -> None:
        pad = 3.0
        if key is None:
            x0, y0 = fx - cr - pad, fy - cr - pad
            x1, y1 = fx + cr + pad, fy + cr + pad
        else:
            pad = 10.0 + 40.0
            x0 = min(fx - cr, key[0]) - pad
            y0 = min(fy - cr, key[1]) - pad
            x1 = max(fx + cr, key[0] + key[2]) + pad
            y1 = max(fy + cr, key[1] + key[3]) + pad
        fill_to = self._blob_fill_to(cur, fx, fy)
        grad_line = None
        if key is not None:
            far_x, far_y = self._far_grad_target(fx, fy, key)
            dt = self._frame_dt
            if not cur.grad_on:
                cur.grad_x0, cur.grad_y0, cur.grad_x1, cur.grad_y1 = fx, fy, far_x, far_y
                cur.grad_on = True
            else:
                cur.grad_x0 = finterp(cur.grad_x0, fx, dt, GRAD_SPEED)
                cur.grad_y0 = finterp(cur.grad_y0, fy, dt, GRAD_SPEED)
                cur.grad_x1 = finterp(cur.grad_x1, far_x, dt, GRAD_SPEED)
                cur.grad_y1 = finterp(cur.grad_y1, far_y, dt, GRAD_SPEED)
            grad_line = (cur.grad_x0, cur.grad_y0, cur.grad_x1, cur.grad_y1)
        else:
            cur.grad_on = False
        ck = (
            round(fx, 1), round(fy, 1), round(cr, 1),
            None if key is None else (
                round(key[0], 1), round(key[1], 1), round(key[2], 1),
                round(key[3], 1), round(key[4], 1),
            ),
            round(press_t, 2),
            bool(buried),
            fill_to,
            None if grad_line is None else tuple(round(v, 1) for v in grad_line),
        )
        if ck == cur.blob_ck:
            return
        img = render_aa_blob(
            x0, y0, x1 - x0, y1 - y0, (fx, fy, cr), key, cur.color,
            press=press_t, moving=False, buried=buried, fill_to=fill_to,
            grad_line=grad_line,
        )
        if img is None:
            return
        cur.blob_ck = ck
        old = cur.blob_img
        cur.blob_img = img
        self.board.coords(cur.blob, x0, y0)
        self.board.itemconfigure(cur.blob, image=img, state="normal")
        if old is not None and old is not img:
            _drop_photo(old)

    def _sync_pad_dot(self, cur: PadCursor, active: bool, pressed: bool, dt: float) -> None:
        if not cur.blob:
            return
        try:
            if not active or not self._visible:
                if cur.blob:
                    self.board.itemconfigure(cur.blob, state="hidden")
                self.board.itemconfigure(cur.pip, state="hidden")
                cur.morph_on = False
                cur.morph_key = None
                cur.gap_t = 0.0
                cur.press_t = 0.0
                cur.switch_down = False
                cur.bottomed = False
                cur.blob_ck = None
                cur.blob_buried = False
                cur.grad_on = False
                return
            fx, fy = self._pad_xy_root(cur.kx, cur.ky)
            cur.morph_on = True

            locked = (
                cur.name != "P"
                and cur.pressure >= LOCK_PRESSURE
                and cur.touch_key is not None
                and cur.mod_hold_name is None
            )
            if locked:
                body = cur.touch_key
            else:
                near, dist = self._nearest_key(fx, fy)
                raw = self._hit_at_xy(fx, fy)
                inside = raw if raw is not None and self._inside_key(raw, fx, fy) else None
                body = cur.morph_key
                if body is None:
                    body = near if near is not None and dist <= META_REACH else None
                elif inside is not None and inside is not body:
                    body = inside
                else:
                    stick_d = self._key_edge_dist(body, fx, fy)
                    if near is not None and near is not body and dist + 6.0 < stick_d:
                        body = near if dist <= META_REACH else None
                    elif stick_d > META_REACH:
                        body = near if near is not None and dist <= META_REACH * 0.45 else None
                    else:
                        dist = stick_d
            cur.morph_key = body

            travel, press_spd = self._mx_blue_target(cur)
            cur.press_t = finterp(cur.press_t, travel, dt, press_spd)
            if cur.press_t >= MX_X_BOTTOM and not cur.bottomed:
                cur.bottomed = True
                if cur.name != "P":
                    self._haptic(cur.name, "bottom")
            elif cur.press_t < MX_X_ACT:
                cur.bottomed = False
            if cur.name == "P" and not self._pointer_down and not self._pointer_hovering and cur.press_t < 0.05:
                cur.active = False
                if cur.blob:
                    self.board.itemconfigure(cur.blob, state="hidden")
                self.board.itemconfigure(cur.pip, state="hidden")
                cur.morph_on = False
                cur.morph_key = None
                cur.blob_ck = None
                cur.grad_on = False
                return
            d0 = float(CURSOR_D)
            cr0 = d0 * 0.5
            thumb_scale = thumb_press_scale(cur.press_t)
            if body is None:
                cur.was_key = False
                cur.mw = 0.0
                cur.mr = 0.0
                cur.blob_buried = False
                cur.gap_t = finterp(cur.gap_t, 0.0, dt, 20.0)
                cr = cr0 * thumb_scale
                self._blit_blob(cur, fx, fy, cr, None, cur.press_t, False)
            else:
                kx, ky, kw, kh, kr = key_shape(body.w, body.h, body.x, body.y)
                ps = key_press_scale(cur.press_t)
                cx, cy = kx + kw * 0.5, ky + kh * 0.5
                kw, kh, kr = kw * ps, kh * ps, kr * ps
                kx, ky = cx - kw * 0.5, cy - kh * 0.5
                if not cur.was_key or cur.mw < 1.0:
                    cur.mx, cur.my, cur.mw, cur.mh, cur.mr = kx, ky, kw, kh, kr
                    cur.was_key = True
                cur.mx = finterp(cur.mx, kx, dt, META_SNAP)
                cur.my = finterp(cur.my, ky, dt, META_SNAP)
                cur.mw = finterp(cur.mw, kw, dt, META_SNAP)
                cur.mh = finterp(cur.mh, kh, dt, META_SNAP)
                cur.mr = finterp(cur.mr, kr, dt, META_SNAP)

                ax, ay, ar = capsule_anchor(cur.mx, cur.my, cur.mw, cur.mh, fx, fy)
                gap = math.hypot(fx - ax, fy - ay)
                stretch = max(0.0, min(1.0, (gap - (cr0 + ar) * 0.72) / META_STRETCH))
                thumb_scale *= 1.0 - stretch * stretch * 0.45
                cr = cr0 * thumb_scale
                shared = self._shared_hover_key()
                if shared is not None and body is shared:
                    pass
                else:
                    self._blit_blob(
                        cur, fx, fy, cr,
                        (cur.mx, cur.my, cur.mw, cur.mh, cur.mr),
                        cur.press_t,
                        False,
                        buried=False,
                    )

            self._draw_pip(cur, fx, fy, pressed, scale=thumb_scale)
        except tk.TclError:
            pass

    def _blit_shared_blob(self) -> None:
        hit = self._shared_hover_key()
        left, right = self.cursors["L"], self.cursors["R"]
        if hit is None or not left.blob:
            if getattr(self, "_shared_blob_on", False):
                self._shared_blob_on = False
                self._shared_grad_on = False
                old = getattr(self, "_shared_blob_img", None)
                self._shared_blob_img = None
                if old is not None and left.blob_img is old:
                    left.blob_img = None
                _drop_photo(old)
                left.blob_ck = None
                right.blob_ck = None
            return
        lfx, lfy = self._pad_xy_root(left.kx, left.ky)
        rfx, rfy = self._pad_xy_root(right.kx, right.ky)
        cr0 = float(CURSOR_D) * 0.5
        lcr = cr0 * thumb_press_scale(left.press_t)
        rcr = cr0 * thumb_press_scale(right.press_t)
        tkx, tky, tkw, tkh, tkr = key_shape(hit.w, hit.h, hit.x, hit.y)
        ps = key_press_scale(max(left.press_t, right.press_t))
        tcx, tcy = tkx + tkw * 0.5, tky + tkh * 0.5
        target = (tcx - tkw * ps * 0.5, tcy - tkh * ps * 0.5, tkw * ps, tkh * ps, tkr * ps)
        morph_l = (left.mx, left.my, left.mw, left.mh, left.mr) if left.mw >= 2.0 else target
        morph_r = (right.mx, right.my, right.mw, right.mh, right.mr) if right.mw >= 2.0 else target
        tgx0, tgy0, tgx1, tgy1 = lfx, lfy, rfx, rfy
        dt = self._frame_dt
        if not getattr(self, "_shared_grad_on", False):
            self._sgx0, self._sgy0, self._sgx1, self._sgy1 = tgx0, tgy0, tgx1, tgy1
            self._shared_grad_on = True
        else:
            self._sgx0 = finterp(self._sgx0, tgx0, dt, GRAD_SPEED)
            self._sgy0 = finterp(self._sgy0, tgy0, dt, GRAD_SPEED)
            self._sgx1 = finterp(self._sgx1, tgx1, dt, GRAD_SPEED)
            self._sgy1 = finterp(self._sgy1, tgy1, dt, GRAD_SPEED)
        grad_line = (self._sgx0, self._sgy0, self._sgx1, self._sgy1)
        pad = 50.0
        x0 = min(lfx - lcr, rfx - rcr, morph_l[0], morph_r[0]) - pad
        y0 = min(lfy - lcr, rfy - rcr, morph_l[1], morph_r[1]) - pad
        x1 = max(lfx + lcr, rfx + rcr, morph_l[0] + morph_l[2], morph_r[0] + morph_r[2]) + pad
        y1 = max(lfy + lcr, rfy + rcr, morph_l[1] + morph_l[3], morph_r[1] + morph_r[3]) + pad
        ck = (
            round(lfx, 1), round(lfy, 1), round(lcr, 1), round(left.press_t, 2),
            round(rfx, 1), round(rfy, 1), round(rcr, 1), round(right.press_t, 2),
            tuple(round(v, 1) for v in morph_l),
            tuple(round(v, 1) for v in morph_r),
            tuple(round(v, 1) for v in grad_line),
        )
        if ck == getattr(self, "_shared_blob_ck", None) and self._shared_blob_on:
            return
        img = render_shared_blob(
            x0, y0, x1 - x0, y1 - y0,
            (lfx, lfy, lcr), left.color,
            (rfx, rfy, rcr), right.color,
            morph_l,
            morph_r,
            press_a=left.press_t,
            press_b=right.press_t,
            grad_line=grad_line,
        )
        if img is None:
            return
        old = getattr(self, "_shared_blob_img", None)
        self._shared_blob_ck = ck
        self._shared_blob_on = True
        self._shared_blob_img = img
        left.blob_img = img
        left.blob_ck = None
        if right.blob_img is not None and right.blob_img is not img:
            _drop_photo(right.blob_img)
        right.blob_img = None
        right.blob_ck = None
        try:
            self.board.coords(left.blob, x0, y0)
            self.board.itemconfigure(left.blob, image=img, state="normal")
            self.board.itemconfigure(right.blob, state="hidden")
        except tk.TclError:
            pass
        if old is not None and old is not img:
            _drop_photo(old)

    def _haptic(self, side: str, kind: str) -> None:
        if side in ("P", "pointer"):
            return
        if not self.haptics_on or self._haptics is None:
            return
        if kind == "tick" and not self.haptics_move:
            return
        self._haptics.gain_db = self.haptic_db
        try:
            if kind == "click":
                self._haptics.click(side)
            elif kind == "release":
                self._haptics.release(side)
            elif kind == "bottom":
                self._haptics.bottom(side)
            elif kind == "repeat":
                self._haptics.repeat_tick(side)
            else:
                self._haptics.tick(side)
        except OSError:
            pass

    def _mx_blue_target(self, cur: PadCursor) -> tuple[float, float]:
        """MX Blue force graph → (travel 0-1, finterp speed)."""
        p = max(0.0, float(cur.pressure))
        if not cur.switch_down:
            if p >= MX_F_PEAK:
                cur.switch_down = True
                extra = max(0.0, min(1.0, (p - MX_F_CLICK) / (MX_F_BOTTOM - MX_F_CLICK)))
                return MX_X_ACT + (1.0 - MX_X_ACT) * extra, 96.0
            u = max(0.0, min(1.0, (p - 80.0) / (MX_F_PEAK - 80.0)))
            return MX_X_BUMP * (u ** 0.9), 18.0
        if p <= MX_F_RESET:
            cur.switch_down = False
            u = max(0.0, min(1.0, (p - 80.0) / (MX_F_PEAK - 80.0)))
            return MX_X_BUMP * (u ** 0.9), 58.0
        if p <= MX_F_CLICK:
            return MX_X_ACT * 0.96, 32.0
        extra = max(0.0, min(1.0, (p - MX_F_CLICK) / (MX_F_BOTTOM - MX_F_CLICK)))
        return MX_X_ACT + (1.0 - MX_X_ACT) * extra, 22.0

    def _refresh_highlights(self) -> None:
        blobbed: dict[int, str] = {}
        if self._visible:
            for cur in self.cursors.values():
                if not cur.active:
                    continue
                hit = cur.hover
                if hit is not None:
                    prev = blobbed.get(id(hit))
                    blobbed[id(hit)] = mix_hex(prev, cur.color, 0.5, pivot="#cba6f7") if prev else cur.color
        sig = tuple(sorted((i, c) for i, c in blobbed.items()))
        if sig == getattr(self, "_blob_sym_ck", None):
            return
        self._blob_sym_ck = sig
        for hit in self.keys:
            self._paint_key(hit, hover=blobbed.get(id(hit)))

    def _pad_axis(self, v: float) -> float:
        span = PAD_ACTIVE_HI - PAD_ACTIVE_LO
        if span <= 0:
            return max(0.0, min(1.0, v))
        return max(0.0, min(1.0, (v - PAD_ACTIVE_LO) / span))

    def _pad_to_keyboard(self, side: str, nx: float, ny: float) -> tuple[float, float]:
        ax = self._pad_axis(nx)
        ay = self._pad_axis(ny)
        if side == "L":
            kx = ax * PAD_SPAN
        else:
            kx = (1.0 - PAD_SPAN) + ax * PAD_SPAN
        return kx, ay

    def _hit_at_xy(self, px: float, py: float) -> KeyHit | None:
        best: KeyHit | None = None
        best_d = 1e18
        for hit in self.keys:
            if hit.w <= 1 or hit.h <= 1:
                continue
            if hit.x <= px <= hit.x + hit.w and hit.y <= py <= hit.y + hit.h:
                return hit
            cx, cy = hit.x + hit.w / 2.0, hit.y + hit.h / 2.0
            d = (cx - px) ** 2 + (cy - py) ** 2
            if d < best_d:
                best_d = d
                best = hit
        return best

    def _key_at_pad(self, nx: float, ny: float) -> KeyHit | None:
        if not self.keys:
            return None
        fw = max(1, self.board.winfo_width())
        fh = max(1, self.board.winfo_height())
        return self._hit_at_xy(nx * fw, ny * fh)

    def _finish_pad_press(self, cur: PadCursor) -> None:
        if cur.mod_hold_name is not None:
            consumed = cur.held_code is not None
            if not consumed:
                hit = cur.hover or cur.touch_key
                if hit is not None and self._mod_token(hit) is None:
                    consumed = self._fire_down(hit, cur)
            self._key_up(cur)
            if consumed:
                self._haptic(cur.name, "release")
            self._end_mod(
                cur.mod_hold_name,
                held_long=False if consumed else time.monotonic() - cur.mod_hold_t0 >= MOD_HOLD_S,
                consumed=consumed,
            )
            cur.mod_hold_name = None
        else:
            self._key_up(cur)
            if cur.oneshot_hold:
                self._haptic(cur.name, "release")
                cur.oneshot_hold = False
                self._release_oneshots()
        cur.bottomed = False

    def _fire_down(self, hit: KeyHit | None, holder: object) -> bool:
        resolved = self._resolved(hit)
        if resolved is None:
            return False
        label, action, sticky = resolved
        if action == "noop":
            return False
        return self.on_key_down(label, action, sticky, holder=holder)

    def _sync_mod_slide(self, cur: PadCursor, hit: KeyHit | None) -> None:
        if cur.mod_hold_name is None or not cur.pressed:
            return
        if hit is not None and self._mod_token(hit) is None:
            if cur.held_code is None:
                self._fire_down(hit, cur)
            return
        if cur.held_code is not None:
            self._key_up(cur)

    def _ingest_pad(
        self,
        cur: PadCursor,
        touched: bool,
        x: int,
        y: int,
        pressure: int,
    ) -> None:
        active = touched or pressure >= TOUCH_PRESSURE
        # Engage at click force; release at the lower MX reset so residual
        # pad pressure doesn't keep the key auto-repeating after lift.
        if cur.was_pressed or cur.held_code is not None or cur.mod_hold_name is not None:
            pressed = pressure >= KEY_RELEASE_PRESSURE
        else:
            pressed = pressure >= PRESS_PRESSURE
        if active:
            nx, ny = pad_norm(x, y)
            now = time.monotonic()
            dt = (now - cur.filt_t) if cur.filt_t else 0.008
            dt = max(1e-4, min(0.05, dt))
            cur.filt_t = now
            if not cur.smooth_on:
                cur.euro_x.reset()
                cur.euro_y.reset()
                cur.rx, cur.ry = nx, ny
                nx = cur.euro_x.step(nx, dt)
                ny = cur.euro_y.step(ny, dt)
                kx, ky = self._pad_to_keyboard(cur.name, nx, ny)
                cur.tx, cur.ty = kx, ky
                cur.kx, cur.ky = kx, ky
                cur.smooth_on = True
            else:
                if (nx - cur.rx) ** 2 + (ny - cur.ry) ** 2 < PAD_RAW_GATE * PAD_RAW_GATE:
                    nx, ny = cur.rx, cur.ry
                else:
                    cur.rx, cur.ry = nx, ny
                nx = cur.euro_x.step(nx, dt)
                ny = cur.euro_y.step(ny, dt)
                kx, ky = self._pad_to_keyboard(cur.name, nx, ny)
                cur.tx, cur.ty = kx, ky
                cur.kx, cur.ky = kx, ky
            if pressed:
                hit = cur.touch_key or self._key_at_pad(cur.kx, cur.ky)
                now_p = time.monotonic()
                if not cur.was_pressed:
                    self._haptic(cur.name, "click")
                    cur.last_haptic_at = now_p
                    mod = self._mod_token(hit)
                    if mod is not None:
                        self._begin_mod(mod)
                        cur.mod_hold_name = mod
                        cur.mod_hold_t0 = now_p
                        cur.oneshot_hold = False
                    else:
                        cur.oneshot_hold = self._fire_down(hit, cur)
            else:
                if cur.was_pressed:
                    self._finish_pad_press(cur)
                cur.repeat_hit = None
                cur.repeat_at = 0.0
                cur.repeat_t0 = 0.0
        else:
            if cur.was_pressed or cur.mod_hold_name is not None or cur.oneshot_hold:
                self._finish_pad_press(cur)
            cur.hover = None
            cur.touch_key = None
            cur.last_haptic_key = ""
            cur.smooth_on = False
            cur.filt_t = 0.0
            cur.repeat_hit = None
            cur.repeat_at = 0.0
            cur.repeat_t0 = 0.0
            cur.euro_x.reset()
            cur.euro_y.reset()
        released = cur.active and not active
        cur.active = active
        cur.pressed = pressed
        cur.pressure = pressure if active else 0
        cur.was_touched = active
        cur.was_pressed = pressed
        if released:
            self._refresh_highlights()

    def _step_pad_cursors(self, dt: float) -> None:
        hover_changed = False
        ptr = self.cursors.get("P")
        if ptr is not None and (self._pointer_down or self._pointer_hovering or ptr.active):
            self._pointer_press_force(ptr)
            if not ptr.active and (self._pointer_down or self._pointer_hovering):
                ptr.active = True
        for cur in self.cursors.values():
            if cur.active and cur.smooth_on:
                fx, fy = self._pad_xy_root(cur.kx, cur.ky)
                lock_hover = (
                    cur.name != "P"
                    and cur.pressure >= LOCK_PRESSURE
                    and cur.touch_key is not None
                    and cur.mod_hold_name is None
                )
                if lock_hover:
                    if cur.hover is not cur.touch_key:
                        cur.hover = cur.touch_key
                        hover_changed = True
                else:
                    hit = self._pick_hover(cur, fx, fy)
                    if hit is not cur.hover:
                        cur.hover = hit
                        hover_changed = True
                    if hit is not None:
                        cur.touch_key = hit
                        now = time.monotonic()
                        if (
                            cur.name != "P"
                            and hit.label != cur.last_haptic_key
                            and now - cur.last_haptic_at >= HAPTIC_TICK_GAP
                        ):
                            self._haptic(cur.name, "tick")
                            cur.last_haptic_key = hit.label
                            cur.last_haptic_at = now
                    self._sync_mod_slide(cur, hit)
        for cur in self.cursors.values():
            self._sync_pad_dot(cur, cur.active, cur.pressed, dt)
        self._blit_shared_blob()
        if hover_changed:
            self._refresh_highlights()

    def _poll_pads(self) -> None:
        try:
            self._drain_touchscreen()
            if self._neptune is None:
                if self._visible and (
                    any(c.active for c in self.cursors.values()) or self._touch is not None
                ):
                    now = time.monotonic()
                    dt = now - self._frame_t
                    self._frame_t = now
                    self._step_pad_cursors(max(1e-4, min(0.05, dt if dt > 0 else self._frame_dt)))
                self.root.after(16, self._poll_pads)
                return
            try:
                st = self._neptune.poll()
            except OSError:
                self.root.after(500, self._poll_pads)
                return
            if st is not None:
                self._last_st = st
                if self._visible:
                    self._apply_state(st)
                elif any(c.active for c in self.cursors.values()):
                    now = time.monotonic()
                    dt = now - self._frame_t
                    self._frame_t = now
                    self._step_pad_cursors(max(1e-4, min(0.05, dt if dt > 0 else self._frame_dt)))
            elif self._visible and (
                any(c.active for c in self.cursors.values()) or self._touch is not None
            ):
                now = time.monotonic()
                dt = now - self._frame_t
                self._frame_t = now
                self._step_pad_cursors(max(1e-4, min(0.05, dt if dt > 0 else self._frame_dt)))
        except Exception as exc:
            try:
                with open("/tmp/deck-osk-touch.log", "a", encoding="utf-8") as fh:
                    fh.write(f"poll_pads err: {exc!r}\n")
            except OSError:
                pass
        self.root.after(POLL_MS, self._poll_pads)

    def _apply_state(self, st: NeptuneState) -> None:
        b_down = bool(st.buttons & BTN_B)
        if b_down and not self._b_held:
            self._b_held = True
            self.hide()
            return
        if not b_down:
            self._b_held = False

        self._ingest_pad(
            self.cursors["L"], st.left.touched,
            st.left.x, st.left.y, st.left.pressure,
        )
        self._ingest_pad(
            self.cursors["R"], st.right.touched,
            st.right.x, st.right.y, st.right.pressure,
        )
        now = time.monotonic()
        dt = now - self._frame_t
        self._frame_t = now
        self._step_pad_cursors(max(1e-4, min(0.05, dt if dt > 0 else self._frame_dt)))

    def _load_settings(self) -> None:
        try:
            data = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        if isinstance(data, dict) and "haptic_db" in data:
            try:
                self.haptic_db = max(HAPTIC_DB_MIN, min(HAPTIC_DB_MAX, int(data["haptic_db"])))
            except (TypeError, ValueError):
                pass
        if isinstance(data, dict) and "haptics_on" in data:
            self.haptics_on = bool(data["haptics_on"])
        if isinstance(data, dict) and "haptics_move" in data:
            self.haptics_move = bool(data["haptics_move"])

    def _save_settings(self) -> None:
        try:
            SETTINGS_PATH.write_text(
                json.dumps(
                    {
                        "haptic_db": self.haptic_db,
                        "haptics_on": self.haptics_on,
                        "haptics_move": self.haptics_move,
                    },
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
        except OSError:
            pass

    def _fn_setting(self, action: str) -> bool:
        if action == "haptic_toggle":
            self.haptics_on = not self.haptics_on
            self._save_settings()
            self.restyle_mods()
            if self.haptics_on:
                self._haptic("L", "click")
                self._haptic("R", "click")
            return False
        if action == "haptic_move_toggle":
            self.haptics_move = not self.haptics_move
            self._save_settings()
            self.restyle_mods()
            if self.haptics_on and self.haptics_move:
                self._haptic("L", "tick")
                self._haptic("R", "tick")
            return False
        if action == "haptic_db+":
            self.haptic_db = min(HAPTIC_DB_MAX, self.haptic_db + HAPTIC_DB_STEP)
        elif action == "haptic_db-":
            self.haptic_db = max(HAPTIC_DB_MIN, self.haptic_db - HAPTIC_DB_STEP)
        else:
            return False
        if self._haptics is not None:
            self._haptics.gain_db = self.haptic_db
        self._save_settings()
        self.restyle_mods()
        self._haptic("L", "click")
        self._haptic("R", "click")
        return False

    def _dispatch_setting(self, action: str) -> bool:
        if action == "layer:settings":
            self.layer = "settings"
            self.fn_on = False
            self.fn_locked = False
            self.restyle_mods()
            return False
        if action == "layer:main":
            self.layer = "abc"
            self.restyle_mods()
            return False
        if action in ("haptic_db+", "haptic_db-", "haptic_toggle", "haptic_move_toggle"):
            return self._fn_setting(action)
        return False

    def on_key_down(
        self,
        label: str,
        action: int | str,
        sticky: str | None = None,
        *,
        holder: object,
    ) -> bool:
        if action in ("noop", None):
            return False
        if action == "hide":
            self.hide()
            return False
        if action == "fn":
            if self.layer == "settings":
                return False
            self.fn_on = not self.fn_on
            self.restyle_mods()
            return False
        if isinstance(action, str) and (
            action.startswith("layer:")
            or action in ("haptic_db+", "haptic_db-", "haptic_toggle", "haptic_move_toggle")
        ):
            return self._dispatch_setting(action)
        if action == "mod" or sticky in MODIFIERS:
            name = sticky or label
            if name not in MODIFIERS:
                return False
            if name in self.sticky:
                self.sticky.discard(name)
                self.set_mod(name, False)
            else:
                self.sticky.add(name)
                self.set_mod(name, True)
            self.restyle_mods()
            return False

        if label in SHIFT_TAP:
            code, need_shift = SHIFT_TAP[label]
            self._key_down(code, holder, with_shift=need_shift)
            return True

        if isinstance(action, int):
            if action == e.KEY_CAPSLOCK or label in ("Caps", "Caps Lock"):
                self.caps_on = not self.caps_on
                self.tap(e.KEY_CAPSLOCK)
                self.restyle_mods()
                return True
            self._key_down(action, holder)
            return True
        return False

    def run(self) -> None:
        self.root.mainloop()


def single_instance() -> bool:
    LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    fp = LOCK_PATH.open("w")
    try:
        fcntl.flock(fp, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    fp.write(str(os.getpid()) + "\n")
    fp.flush()
    globals()["_deck_osk_lock"] = fp
    return True


def main() -> int:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    start_shown = "--hidden" not in sys.argv
    if not single_instance():
        # Already running — ask it to toggle via stamp file
        try:
            TOGGLE_PATH.write_text(f"{time.time_ns()}\n")
        except OSError:
            pass
        return 0
    DeckOsk(start_shown=start_shown).run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
