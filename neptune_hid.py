#!/usr/bin/env python3
"""Raw trackpads from Valve controllers via hidraw.

Supported:
  - Steam Deck Neptune  28de:1205  (ID_CONTROLLER_DECK_STATE = 0x09, 64 B)
  - Steam Controller 2  28de:1302/1303/1304 (Triton 0x42 / BLE 0x45)

Layouts from Linux hid-steam.c and SDL3 controller_structs.h / sc2-research.
Works while Steam has the devices open.

SPDX-License-Identifier: MIT
"""

from __future__ import annotations

import fcntl
import os
import select
import struct
import threading
import time
from dataclasses import dataclass
from pathlib import Path

# --- Deck (Neptune) ---
DECK_HEADER = struct.Struct("<HBB")  # ver, type, length
DECK_PAYLOAD = struct.Struct("<IQ" + "hhhh" + "hhhhhh" + "hhhh" + "HH" + "hhhh" + "HH")
assert DECK_PAYLOAD.size == 56

BIT_LPAD_CLICK = 17
BIT_RPAD_CLICK = 18
BIT_LPAD_TOUCH = 19
BIT_RPAD_TOUCH = 20
# Face B (right) — SDL STEAMDECK_LBUTTON_B / hid-steam byte8 bit5
BTN_B = 0x00000020
# Right stick click — SDL STEAMDECK_LBUTTON_R3
BTN_R3 = 0x04000000

# Feature / output haptic commands (SDL controller_constants.h / hid-steam.c)
ID_TRIGGER_HAPTIC_PULSE = 0x8F
ID_TRIGGER_HAPTIC_CMD = 0xEA
ID_TRIGGER_RUMBLE_CMD = 0xEB
TRITON_OUT_HAPTIC_LFO_TONE = 0x83
HAPTIC_SIDE_LEFT = 0x01
HAPTIC_SIDE_RIGHT = 0x02
TRITON_OUT_HAPTIC_PULSE = 0x81
TRITON_OUT_HAPTIC_RUMBLE = 0x80

# --- SC2 / Triton (report includes leading report-id byte) ---
# After report id: TritonMTUNoQuat_t / TritonMTUFull_t pad block
TRITON_CORE = struct.Struct("<" + "B" + "I" + "hh" + "hhhh" + "hhH" + "hhH")
# seq, buttons, trigL, trigR, stickLX/Y, stickRX/Y, LpadX/Y, Pleft, RpadX/Y, Pright
assert TRITON_CORE.size == 29  # bytes 1..29 of report (no IMU)

TRITON_LEFT_TOUCH = 0x02000000
TRITON_LEFT_CLICK = 0x04000000
TRITON_RIGHT_TOUCH = 0x00200000
TRITON_RIGHT_CLICK = 0x00400000

# Report IDs
ID_TRITON_STATE = 0x42
ID_TRITON_STATE_BLE = 0x45

# USB PIDs
PID_NEPTUNE = 0x1205
PID_SC2_WIRED = {0x1302, 0x1303}
PID_PUCK = 0x1304


@dataclass(frozen=True)
class PadState:
    x: int
    y: int
    pressure: int
    touched: bool
    clicked: bool


@dataclass(frozen=True)
class NeptuneState:
    """Normalized dual-pad snapshot (Deck or SC2 or merged)."""

    seq: int
    buttons: int
    left: PadState
    right: PadState
    stick_l: tuple[int, int] = (0, 0)
    stick_r: tuple[int, int] = (0, 0)
    trig: tuple[int, int] = (0, 0)
    source: str = ""


def _hid_id(uevent: str) -> tuple[int, int] | None:
    # HID_ID=0003:000028DE:00001205
    for line in uevent.splitlines():
        if line.startswith("HID_ID="):
            parts = line.split("=", 1)[1].split(":")
            if len(parts) >= 3:
                return int(parts[1], 16), int(parts[2], 16)
    return None


def find_deck_vendor() -> Path | None:
    for p in sorted(Path("/sys/class/hidraw").glob("hidraw*")):
        rdesc_path = p / "device" / "report_descriptor"
        ue_path = p / "device" / "uevent"
        if not rdesc_path.is_file() or not ue_path.is_file():
            continue
        hid = _hid_id(ue_path.read_text(errors="ignore"))
        if not hid or hid != (0x28DE, PID_NEPTUNE):
            continue
        rdesc = rdesc_path.read_bytes()
        if len(rdesc) < 50 and rdesc[:2] == bytes((0x06, 0xFF)):
            return Path("/dev") / p.name
    fallback = Path("/dev/hidraw2")
    return fallback if fallback.exists() else None


def find_sc2_slots() -> list[Path]:
    """HID slot endpoints that carry Triton state (not puck status iface)."""
    slots: list[Path] = []
    for p in sorted(Path("/sys/class/hidraw").glob("hidraw*")):
        rdesc_path = p / "device" / "report_descriptor"
        ue_path = p / "device" / "uevent"
        if not rdesc_path.is_file() or not ue_path.is_file():
            continue
        hid = _hid_id(ue_path.read_text(errors="ignore"))
        if not hid or hid[0] != 0x28DE:
            continue
        vid, pid = hid
        if pid not in PID_SC2_WIRED and pid != PID_PUCK:
            continue
        rdesc = rdesc_path.read_bytes()
        # Slot ifaces: large composite descriptor (~372 B). Status iface is ~54 B.
        if len(rdesc) < 200:
            continue
        slots.append(Path("/dev") / p.name)
    return slots


def pad_norm(x: int, y: int) -> tuple[float, float]:
    """Map pad ints to 0..1 (origin top-left for UI). Y negated like SDL Triton."""
    nx = max(0.0, min(1.0, x / 65536.0 + 0.5))
    ny = max(0.0, min(1.0, -y / 65536.0 + 0.5))
    return nx, ny


def _pad(x: int, y: int, pressure: int, touched: bool, clicked: bool) -> PadState:
    if not touched:
        touched = pressure > 0 or abs(x) > 80 or abs(y) > 80
    return PadState(x, y, pressure, touched, clicked)


def decode_deck(report: bytes) -> NeptuneState | None:
    if len(report) < 60:
        return None
    ver, typ, length = DECK_HEADER.unpack_from(report, 0)
    if ver != 1 or typ != 9 or length != 64:
        return None
    (
        seq,
        buttons,
        lpx,
        lpy,
        rpx,
        rpy,
        _ax,
        _ay,
        _az,
        _gx,
        _gy,
        _gz,
        _qw,
        _qx,
        _qy,
        _qz,
        tl,
        tr,
        slx,
        sly,
        srx,
        sry,
        pl,
        pr,
    ) = DECK_PAYLOAD.unpack_from(report, 4)
    return NeptuneState(
        seq=seq,
        buttons=buttons,
        left=_pad(lpx, lpy, pl, bool(buttons & (1 << BIT_LPAD_TOUCH)), bool(buttons & (1 << BIT_LPAD_CLICK))),
        right=_pad(rpx, rpy, pr, bool(buttons & (1 << BIT_RPAD_TOUCH)), bool(buttons & (1 << BIT_RPAD_CLICK))),
        stick_l=(slx, sly),
        stick_r=(srx, sry),
        trig=(tl, tr),
        source="deck",
    )


def decode_triton(report: bytes) -> NeptuneState | None:
    """Decode Triton 0x42 (54 B) or 0x45 (46 B) reports."""
    if len(report) < 30:
        return None
    rid = report[0]
    if rid not in (ID_TRITON_STATE, ID_TRITON_STATE_BLE):
        return None

    data = report[1:]  # seq_num …
    if len(data) < TRITON_CORE.size:
        return None

    (
        seq,
        buttons,
        tl,
        tr,
        slx,
        sly,
        srx,
        sry,
        lpx,
        lpy,
        pl,
        rpx,
        rpy,
        pr,
    ) = TRITON_CORE.unpack_from(data, 0)

    return NeptuneState(
        seq=seq,
        buttons=buttons,
        left=_pad(
            lpx, lpy, pl,
            bool(buttons & TRITON_LEFT_TOUCH),
            bool(buttons & TRITON_LEFT_CLICK),
        ),
        right=_pad(
            rpx, rpy, pr,
            bool(buttons & TRITON_RIGHT_TOUCH),
            bool(buttons & TRITON_RIGHT_CLICK),
        ),
        stick_l=(slx, sly),
        stick_r=(srx, sry),
        trig=(tl, tr),
        source="sc2",
    )


def _pad_score(p: PadState) -> int:
    return p.pressure + (2000 if p.touched else 0) + (1000 if p.clicked else 0)


def merge_states(a: NeptuneState | None, b: NeptuneState | None) -> NeptuneState | None:
    if a is None:
        return b
    if b is None:
        return a
    left = a.left if _pad_score(a.left) >= _pad_score(b.left) else b.left
    right = a.right if _pad_score(a.right) >= _pad_score(b.right) else b.right
    src_l = a.source if left is a.left else b.source
    src_r = a.source if right is a.right else b.source
    if src_l == src_r:
        source = src_l
    else:
        source = f"{src_l}+{src_r}"
    return NeptuneState(
        seq=max(a.seq, b.seq),
        buttons=a.buttons | b.buttons,
        left=left,
        right=right,
        stick_l=a.stick_l if a.source == "deck" else b.stick_l,
        stick_r=a.stick_r if a.source == "deck" else b.stick_r,
        trig=a.trig,
        source=source or "merged",
    )


class _FdReader:
    def __init__(self, path: Path, kind: str) -> None:
        self.path = path
        self.kind = kind  # "deck" | "sc2"
        self.fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)

    def close(self) -> None:
        try:
            os.close(self.fd)
        except OSError:
            pass

    def drain(self) -> NeptuneState | None:
        latest: NeptuneState | None = None
        while True:
            r, _, _ = select.select([self.fd], [], [], 0)
            if not r:
                break
            try:
                data = os.read(self.fd, 128)
            except BlockingIOError:
                break
            if not data:
                break
            if self.kind == "deck":
                st = decode_deck(data)
            else:
                st = decode_triton(data)
            if st is not None:
                latest = st
        return latest


class ValvePadReader:
    """Poll Deck + all SC2/Puck HID slots; merge into one pad snapshot."""

    def __init__(self) -> None:
        self.readers: list[_FdReader] = []
        deck = find_deck_vendor()
        if deck is not None:
            try:
                self.readers.append(_FdReader(deck, "deck"))
            except OSError:
                pass
        for slot in find_sc2_slots():
            try:
                self.readers.append(_FdReader(slot, "sc2"))
            except OSError:
                pass
        if not self.readers:
            raise OSError("no Valve trackpad hidraw devices found")

    @property
    def paths(self) -> list[str]:
        return [f"{r.kind}:{r.path}" for r in self.readers]

    def close(self) -> None:
        for r in self.readers:
            r.close()
        self.readers.clear()

    def poll(self) -> NeptuneState | None:
        merged: NeptuneState | None = None
        for r in self.readers:
            try:
                st = r.drain()
            except OSError:
                continue
            merged = merge_states(merged, st)
        return merged


def _hid_set_feature(length: int) -> int:
    # HIDIOCSFEATURE(len) — first byte of the buffer is the report id
    return 0xC0000000 | ((length & 0x3FFF) << 16) | (ord("H") << 8) | 0x06


class PadHaptics:
    """Trackpad haptic pulses via hidraw feature (Deck) or output (SC2) reports."""

    def __init__(self, reader: ValvePadReader | None = None) -> None:
        self._targets: list[tuple[int, str]] = []
        paths: list[tuple[Path, str]] = []
        if reader is not None:
            paths.extend((r.path, r.kind) for r in reader.readers)
        else:
            deck = find_deck_vendor()
            if deck is not None:
                paths.append((deck, "deck"))
            for slot in find_sc2_slots():
                paths.append((slot, "sc2"))
        seen: set[str] = set()
        for path, kind in paths:
            key = str(path)
            if key in seen:
                continue
            seen.add(key)
            try:
                fd = os.open(path, os.O_RDWR | os.O_NONBLOCK)
            except OSError:
                continue
            self._targets.append((fd, kind))
        self._rumble_lock = threading.Lock()
        self._rumble_timer: threading.Timer | None = None
        self.gain_db = 0

    @property
    def ok(self) -> bool:
        return bool(self._targets)

    @property
    def targets(self) -> list[tuple[int, str]]:
        return list(self._targets)

    def close(self) -> None:
        for fd, _kind in self._targets:
            try:
                os.close(fd)
            except OSError:
                pass
        self._targets.clear()

    def _dull_amt(self) -> float:
        return max(0.0, min(1.0, -min(0.0, float(self.gain_db)) / 24.0))

    def _sharp_amt(self) -> float:
        return max(0.0, min(1.0, max(0.0, float(self.gain_db)) / 8.0))

    def _ea_tone(self, side: str, *, hz: int, ms: int, gain: int) -> None:
        body = struct.pack(
            "<BBBbHhHHBBBHH",
            self._haptic_side(side),
            3,
            3,
            max(-24, min(12, int(gain))),
            max(40, min(180, int(hz))),
            max(8, min(60, int(ms))),
            0,
            0,
            0,
            0,
            0,
            0,
            0,
        )
        self._send_feature(bytes((ID_TRIGGER_HAPTIC_CMD, len(body))) + body)

    def _shaped_pulse(self, side: str, *, snap_us: int, snap_gain: int) -> None:
        """0 dB = original snap. Lower db = longer thud, then a slow ~60 Hz double-hit."""
        dull = self._dull_amt()
        sharp = self._sharp_amt()
        if dull <= 0.0:
            dur = max(180, int(snap_us * (1.0 - 0.40 * sharp)))
            self._deck_pulse(side, dur, 0, 1, snap_gain, apply_mod=False)
            self._triton_pulse(side, on_us=max(400, dur + 800), off_us=0, count=1)
            return
        if dull < 0.45:
            t = dull / 0.45
            dur = int(snap_us + (14000 - snap_us) * t)
            self._deck_pulse(side, dur, 0, 1, int(snap_gain - 6 * t), apply_mod=False)
            self._triton_pulse(side, on_us=dur, off_us=0, count=1)
            return
        t = (dull - 0.45) / 0.55
        on_us = int(5000 + 2500 * t)
        off_us = int(12000 - 2500 * t)
        count = 2 + int(round(t))
        self._deck_pulse(side, on_us, off_us, count, int(snap_gain - 8), apply_mod=False)
        self._triton_pulse(side, on_us=on_us, off_us=off_us, count=count)
        self._ea_tone(side, hz=int(78 - 22 * t), ms=int(20 + 18 * t), gain=int(-6 - 4 * t))

    def tick(self, side: str) -> None:
        self._shaped_pulse(side, snap_us=900, snap_gain=0)

    def click(self, side: str) -> None:
        self._shaped_pulse(side, snap_us=400, snap_gain=0)

    def release(self, side: str) -> None:
        self._shaped_pulse(side, snap_us=520, snap_gain=-8)

    def bottom(self, side: str) -> None:
        # Extra things here: ~2× duller than a normal bottom thud — long soft double-hit.
        dull = min(1.0, self._dull_amt() + 0.55)
        on_us = int(9000 + 4000 * dull)
        off_us = int(14000 - 3000 * dull)
        count = 2 + int(round(dull))
        gain = int(-18 - 6 * dull)
        self._deck_pulse(side, on_us, off_us, count, gain, apply_mod=False)
        self._triton_pulse(side, on_us=on_us, off_us=off_us, count=count)
        self._ea_tone(side, hz=int(62 - 14 * dull), ms=int(28 + 20 * dull), gain=int(-10 - 4 * dull))

    def repeat_tick(self, side: str) -> None:
        self._shaped_pulse(side, snap_us=2200, snap_gain=-18)

    def pad_buzz(
        self,
        side: str,
        *,
        hz: float = 180.0,
        gain_db: int = -6,
        duration_ms: int = 30,
        duty: float = 0.35,
    ) -> None:
        """Trackpad LRA pulse train. hz = pulse rate, gain_db = loudness."""
        hz = max(20.0, min(400.0, float(hz)))
        period = max(250, int(round(1_000_000.0 / hz)))
        on_us = max(80, min(period - 40, int(round(period * max(0.08, min(0.8, duty))))))
        off_us = max(0, period - on_us)
        count = max(1, int(round(max(1, duration_ms) * 1000.0 / period)))
        if side in ("B", "both", "BOTH"):
            self._deck_pulse("L", on_us, off_us, count, gain_db)
            self._deck_pulse("R", on_us, off_us, count, gain_db)
            self._triton_pulse("L", on_us, off_us, count)
            self._triton_pulse("R", on_us, off_us, count)
            return
        self._deck_pulse(side, on_us, off_us, count, gain_db)
        self._triton_pulse(side, on_us, off_us, count)

    def _haptic_side(self, side: str) -> int:
        if side in ("B", "both", "BOTH"):
            return 0x03
        return 0x01 if side == "L" else 0x02

    def pad_tone(
        self,
        side: str,
        *,
        hz: float = 180.0,
        gain_db: int = -12,
        duration_ms: int = 80,
    ) -> None:
        """Firmware tone on pad actuators (closer to a real note than pulses)."""
        body = struct.pack(
            "<BBBbHhHHBBBHH",
            self._haptic_side(side),
            3,  # HAPTIC_TYPE_TONE
            0,
            max(-24, min(12, int(gain_db))),
            max(20, min(1000, int(round(hz)))),
            max(1, min(2000, int(duration_ms))),
            0,
            0,
            0,
            0,
            0,
            0,
            0,
        )
        self._send_feature(bytes((ID_TRIGGER_HAPTIC_CMD, len(body))) + body)

    def pad_chirp(
        self,
        side: str,
        *,
        start_hz: float = 80.0,
        end_hz: float = 320.0,
        gain_db: int = -12,
        duration_ms: int = 700,
    ) -> None:
        """Log sine sweep — the closest thing to 'playing a sound' on the LRA."""
        body = struct.pack(
            "<BBBbHhHHBBBHH",
            self._haptic_side(side),
            7,  # HAPTIC_TYPE_LOG_SWEEP
            0,
            max(-24, min(12, int(gain_db))),
            0,
            max(1, min(2000, int(duration_ms))),
            0,
            0,
            0,
            0,
            0,
            max(20, min(1000, int(round(start_hz)))),
            max(20, min(1000, int(round(end_hz)))),
        )
        self._send_feature(bytes((ID_TRIGGER_HAPTIC_CMD, len(body))) + body)

    def rumble(self, left: int, right: int, *, gain: int = 2) -> int:
        """Set Deck chassis rumble motors (0xEB). Returns successful sends."""
        left = max(0, min(65535, int(left)))
        right = max(0, min(65535, int(right)))
        gain = max(0, min(127, int(gain)))
        report = bytearray(11)
        report[0] = ID_TRIGGER_RUMBLE_CMD
        report[1] = 9
        report[2] = 0
        report[3] = 0
        report[4] = 0
        report[5] = left & 0xFF
        report[6] = (left >> 8) & 0xFF
        report[7] = right & 0xFF
        report[8] = (right >> 8) & 0xFF
        report[9] = gain
        report[10] = gain
        n = self._send_feature(bytes(report))
        triton = struct.pack(
            "<BBHHbHb",
            0x80,
            0,
            0,
            left,
            min(gain, 127),
            right,
            min(gain, 127),
        )
        for fd, kind in self._targets:
            if kind != "sc2":
                continue
            try:
                os.write(fd, triton)
                n += 1
            except OSError:
                pass
        return n

    def body(self, duration_ms: int = 40, *, strength: int = 22000) -> None:
        """Timed chassis rumble. Non-blocking (stops via timer)."""
        dur = max(1, min(250, int(duration_ms))) / 1000.0
        with self._rumble_lock:
            self.rumble(strength, strength)
            if self._rumble_timer is not None:
                self._rumble_timer.cancel()
            timer = threading.Timer(dur, self._stop_rumble)
            timer.daemon = True
            self._rumble_timer = timer
            timer.start()

    def body_wait(self, duration_ms: int, *, strength: int = 28000) -> int:
        """Blocking rumble pulse. Returns hid send count."""
        n = self.rumble(strength, strength)
        time.sleep(max(0.001, int(duration_ms) / 1000.0))
        self.rumble(0, 0)
        return n

    def _stop_rumble(self) -> None:
        with self._rumble_lock:
            self.rumble(0, 0)
            self._rumble_timer = None

    def _send_feature(self, payload: bytes) -> int:
        buf = bytearray(65)
        buf[0] = 0
        n = min(len(payload), 64)
        buf[1 : 1 + n] = payload[:n]
        blob = bytes(buf)
        req = _hid_set_feature(len(blob))
        ok = 0
        for fd, kind in self._targets:
            if kind != "deck":
                continue
            try:
                fcntl.ioctl(fd, req, blob)
                ok += 1
            except OSError:
                pass
        return ok

    def _deck_pulse(
        self,
        side: str,
        duration_us: int,
        interval_us: int = 0,
        count: int = 1,
        gain: int = 0,
        *,
        apply_mod: bool = True,
    ) -> None:
        pad = 1 if side == "L" else 0
        if apply_mod:
            gain = int(gain) + int(self.gain_db)
        gain = max(-24, min(12, gain))
        payload = struct.pack(
            "<BB BHHHhB",
            ID_TRIGGER_HAPTIC_PULSE,
            10,
            pad,
            duration_us & 0xFFFF,
            interval_us & 0xFFFF,
            count & 0xFFFF,
            gain,
            0,
        )
        self._send_feature(payload)

    def _triton_pulse(self, side: str, on_us: int, off_us: int = 0, count: int = 1) -> None:
        side_bits = HAPTIC_SIDE_LEFT if side == "L" else HAPTIC_SIDE_RIGHT
        blob = struct.pack(
            "<BBHHH",
            TRITON_OUT_HAPTIC_PULSE,
            side_bits,
            on_us & 0xFFFF,
            off_us & 0xFFFF,
            count & 0xFFFF,
        )
        for fd, kind in self._targets:
            if kind != "sc2":
                continue
            try:
                os.write(fd, blob)
            except OSError:
                pass


# Back-compat alias used by deck-osk.py
class NeptuneReader(ValvePadReader):
    @property
    def path(self) -> Path:
        if not self.readers:
            return Path("/dev/hidraw2")
        return self.readers[0].path
