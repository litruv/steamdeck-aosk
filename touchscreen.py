#!/usr/bin/env python3
"""Steam Deck FTS3528 touchscreen via evdev (needs uaccess / ACL).

XWayland delivers touch to the window under the *mouse cursor* and often at the
cursor position — so the OSK reads the digitizer directly while visible.

SPDX-License-Identifier: MIT
"""

from __future__ import annotations

import fcntl
import select
import threading
from dataclasses import dataclass
from pathlib import Path

from evdev import InputDevice, ecodes


FTS_NAME = "FTS3528:00 2808:1015"
_EVIOCGRAB = 0x40044590
_LOG = Path("/tmp/deck-osk-touch.log")


@dataclass
class TouchSample:
    down: bool
    x: int  # screen pixels
    y: int
    tracking_id: int = -1
    raw_x: int = 0
    raw_y: int = 0


def find_touchscreen() -> str | None:
    for path in sorted(Path("/dev/input").glob("event*"), key=lambda p: p.name):
        try:
            dev = InputDevice(str(path))
        except OSError:
            continue
        try:
            if (dev.name or "") == FTS_NAME:
                return str(path)
        finally:
            try:
                dev.close()
            except OSError:
                pass
    return None


def _screen_from_raw(x: int, y: int, x_max: int, y_max: int, sw: int, sh: int) -> tuple[int, int]:
    # Digitizer is portrait-native: abs X tracks screen height, abs Y tracks width.
    # Extra things here: Y is inverted vs top-left screen origin on Deck/KWin.
    if x_max <= 0 or y_max <= 0:
        return 0, 0
    sx = int(round(y * (sw - 1) / float(y_max)))
    sy = int(round((sh - 1) - x * (sh - 1) / float(x_max)))
    return max(0, min(sw - 1, sx)), max(0, min(sh - 1, sy))


def _log(msg: str) -> None:
    try:
        with _LOG.open("a", encoding="utf-8") as fh:
            fh.write(msg + "\n")
    except OSError:
        pass


class TouchscreenReader:
    """Background reader; latest primary-finger sample for the OSK pointer path."""

    def __init__(self, screen_w: int, screen_h: int) -> None:
        self.screen_w = max(1, screen_w)
        self.screen_h = max(1, screen_h)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._dev: InputDevice | None = None
        self._grabbed = False
        self._lock = threading.Lock()
        self._sample = TouchSample(False, 0, 0, -1)
        self._seq = 0
        self.x_max = 800
        self.y_max = 1280

    @property
    def seq(self) -> int:
        with self._lock:
            return self._seq

    def snapshot(self) -> tuple[int, TouchSample]:
        with self._lock:
            s = self._sample
            return self._seq, TouchSample(
                s.down, s.x, s.y, s.tracking_id, s.raw_x, s.raw_y
            )

    def start(self, *, grab: bool = True) -> bool:
        if self._thread and self._thread.is_alive():
            return self._dev is not None
        path = find_touchscreen()
        if path is None:
            _log("start: no device")
            return False
        try:
            self._dev = InputDevice(path)
        except OSError as exc:
            _log(f"start: open fail {exc}")
            self._dev = None
            return False
        try:
            ax = self._dev.absinfo(ecodes.ABS_MT_POSITION_X)
            ay = self._dev.absinfo(ecodes.ABS_MT_POSITION_Y)
            self.x_max = max(1, int(ax.max))
            self.y_max = max(1, int(ay.max))
        except (OSError, KeyError):
            pass
        self._grabbed = False
        if grab:
            try:
                self._dev.grab()
                self._grabbed = True
            except OSError:
                try:
                    fcntl.ioctl(self._dev.fd, _EVIOCGRAB, 1)
                    self._grabbed = True
                except OSError as exc:
                    _log(f"start: grab fail {exc}")
                    self._grabbed = False
        _log(
            f"start path={path} grab={self._grabbed} "
            f"screen={self.screen_w}x{self.screen_h} xmax={self.x_max} ymax={self.y_max}"
        )
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="osk-touch", daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=1.5)
            self._thread = None
        if self._dev is not None:
            if self._grabbed:
                try:
                    self._dev.ungrab()
                except OSError:
                    try:
                        fcntl.ioctl(self._dev.fd, _EVIOCGRAB, 0)
                    except OSError:
                        pass
                self._grabbed = False
            try:
                self._dev.close()
            except OSError:
                pass
            self._dev = None
        with self._lock:
            self._sample = TouchSample(False, self._sample.x, self._sample.y, -1)
            self._seq += 1
        _log("stop")

    def _publish(self, down: bool, x: int, y: int, tid: int) -> None:
        sx, sy = _screen_from_raw(x, y, self.x_max, self.y_max, self.screen_w, self.screen_h)
        with self._lock:
            prev = self._sample
            changed = (
                down != prev.down
                or tid != prev.tracking_id
                or abs(sx - prev.x) > 2
                or abs(sy - prev.y) > 2
            )
            self._sample = TouchSample(down, sx, sy, tid, x, y)
            if changed:
                self._seq += 1
        if changed and (down != prev.down or abs(sx - prev.x) > 8 or abs(sy - prev.y) > 8):
            _log(f"pub down={down} raw=({x},{y}) screen=({sx},{sy}) tid={tid}")

    def _primary(self, slots: dict[int, dict[str, int]]) -> dict[str, int] | None:
        # Prefer lowest slot with an active tracking id; else any with coords + touch bit.
        active = [
            (slot, st) for slot, st in slots.items()
            if int(st.get("tid", -1)) >= 0
        ]
        if active:
            active.sort(key=lambda it: it[0])
            return active[0][1]
        if int(slots.get(0, {}).get("btn", 0)) == 1:
            return slots[0]
        return None

    def _loop(self) -> None:
        dev = self._dev
        if dev is None:
            return
        fd = dev.fd
        slot = 0
        slots: dict[int, dict[str, int]] = {}
        while not self._stop.is_set():
            try:
                r, _, _ = select.select([fd], [], [], 0.05)
            except (OSError, ValueError):
                break
            if not r:
                continue
            try:
                events = list(dev.read())
            except (OSError, BlockingIOError):
                continue
            for ev in events:
                if ev.type == ecodes.EV_KEY and ev.code in (
                    ecodes.BTN_TOUCH,
                    getattr(ecodes, "BTN_TOOL_FINGER", -1),
                ):
                    st = slots.setdefault(slot, {"x": 0, "y": 0, "tid": -1, "btn": 0})
                    st["btn"] = 1 if ev.value else 0
                    if ev.value == 0 and slot == 0:
                        st["tid"] = -1
                elif ev.type == ecodes.EV_ABS:
                    st = slots.setdefault(slot, {"x": 0, "y": 0, "tid": -1, "btn": 0})
                    if ev.code == ecodes.ABS_MT_SLOT:
                        slot = int(ev.value)
                    elif ev.code == ecodes.ABS_MT_TRACKING_ID:
                        st = slots.setdefault(slot, {"x": 0, "y": 0, "tid": -1, "btn": 0})
                        st["tid"] = int(ev.value)
                    elif ev.code in (ecodes.ABS_MT_POSITION_X, ecodes.ABS_X):
                        st["x"] = int(ev.value)
                    elif ev.code in (ecodes.ABS_MT_POSITION_Y, ecodes.ABS_Y):
                        st["y"] = int(ev.value)
                elif ev.type == ecodes.EV_SYN and ev.code == ecodes.SYN_REPORT:
                    prim = self._primary(slots)
                    if prim is None:
                        with self._lock:
                            if self._sample.down:
                                self._sample = TouchSample(
                                    False, self._sample.x, self._sample.y, -1,
                                    self._sample.raw_x, self._sample.raw_y,
                                )
                                self._seq += 1
                                _log("pub down=False (lift)")
                        continue
                    tid = int(prim.get("tid", -1))
                    btn = int(prim.get("btn", 0))
                    down = tid >= 0 or btn == 1
                    self._publish(down, int(prim.get("x", 0)), int(prim.get("y", 0)), tid)
