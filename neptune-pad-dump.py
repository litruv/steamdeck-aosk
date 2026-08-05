#!/usr/bin/env python3
"""Dump Steam Deck (28de:1205) trackpad axes from hidraw vendor reports.

Layout from drivers/hid/hid-steam.c (ID_CONTROLLER_DECK_STATE = 9).
Works while Steam has the device open (kernel fans out interrupt reads).

SPDX-License-Identifier: MIT
"""

from __future__ import annotations

import argparse
import os
import select
import struct
import sys
import time
from pathlib import Path


HEADER = struct.Struct("<HBB")  # ver, type, length
# payload from byte 4
DECK = struct.Struct("<" + "I" + "Q" + "hhhh" + "hhhhhh" + "hhhh" + "HH" + "hhhh" + "HH")
# unPacketNum, ulButtons,
# LpadX, LpadY, RpadX, RpadY,
# AccelX, AccelY, AccelZ, GyroX, GyroY, GyroZ,
# QuatW, QuatX, QuatY, QuatZ,
# TrigL, TrigR,
# StickLX, StickLY, StickRX, StickRY,
# PressureL, PressureR
assert DECK.size == 56  # bytes 4..59 inclusive = 56


def find_vendor_hidraw() -> Path:
    for p in sorted(Path("/sys/class/hidraw").glob("hidraw*")):
        name = (p / "device" / "uevent").read_text(errors="ignore")
        if "HID_ID=0003:000028DE:00001205" not in name and "28DE:00001205" not in name:
            # fall back: match report descriptor size / phys iface 1.2
            pass
        drv = (p / "device" / "driver")
        if not drv.exists():
            continue
        # vendor iface has 64-byte input reports; mouse/kbd are other ifaces
        rdesc = (p / "device" / "report_descriptor").read_bytes()
        # vendor rdesc is short and has usage page FFFF
        if len(rdesc) < 50 and rdesc[:2] == bytes([0x06, 0xFF]):
            return Path("/dev") / p.name
        if "FFFF" in rdesc.hex().upper() and len(rdesc) < 50:
            return Path("/dev") / p.name
    # known on this deck
    return Path("/dev/hidraw2")


def decode(report: bytes) -> dict | None:
    if len(report) < 60:
        return None
    ver, typ, length = HEADER.unpack_from(report, 0)
    if ver != 1 or typ != 9 or length != 64:
        return None
    fields = DECK.unpack_from(report, 4)
    (
        seq,
        buttons,
        lpx,
        lpy,
        rpx,
        rpy,
        ax,
        ay,
        az,
        gx,
        gy,
        gz,
        qw,
        qx,
        qy,
        qz,
        tl,
        tr,
        slx,
        sly,
        srx,
        sry,
        pl,
        pr,
    ) = fields
    return {
        "seq": seq,
        "buttons": buttons,
        "left": (lpx, lpy, pl),
        "right": (rpx, rpy, pr),
        "stick_l": (slx, sly),
        "stick_r": (srx, sry),
        "trig": (tl, tr),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("-d", "--device", type=Path, default=None)
    ap.add_argument("-t", "--seconds", type=float, default=5.0)
    ap.add_argument("--hex", action="store_true", help="also print raw hex when pads active")
    args = ap.parse_args()
    path = args.device or find_vendor_hidraw()
    print(f"reading {path} for {args.seconds}s — touch the trackpads", flush=True)
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    end = time.time() + args.seconds
    last_line = ""
    active_samples = 0
    try:
        while time.time() < end:
            r, _, _ = select.select([fd], [], [], 0.05)
            if not r:
                continue
            try:
                data = os.read(fd, 64)
            except BlockingIOError:
                continue
            st = decode(data)
            if not st:
                continue
            lx, ly, lp = st["left"]
            rx, ry, rp = st["right"]
            touching = lp > 0 or rp > 0 or abs(lx) > 200 or abs(ly) > 200 or abs(rx) > 200 or abs(ry) > 200
            line = (
                f"seq={st['seq']:10d}  "
                f"L pad=({lx:6d},{ly:6d}) P={lp:5d}  "
                f"R pad=({rx:6d},{ry:6d}) P={rp:5d}  "
                f"stickL={st['stick_l']} stickR={st['stick_r']}"
            )
            if touching:
                active_samples += 1
                if args.hex:
                    line += f"  raw={data.hex()}"
            if line != last_line:
                print(line, flush=True)
                last_line = line
    finally:
        os.close(fd)
    print(f"done — {active_samples} active pad samples", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
