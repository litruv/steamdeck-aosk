#!/usr/bin/env python3
"""Hz sweep at -12 dB, then tone/chirp demos (can we put sound in the pad?)."""

from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from neptune_hid import PadHaptics

REPEATS = 8
GAIN_DB = -12
HZ_STEPS = (80, 100, 120, 140, 160, 180, 200, 230, 260, 300, 340)
BURST_MS = 45


def main() -> int:
    h = PadHaptics()
    if not h.ok:
        print("no haptic device", file=sys.stderr)
        return 1
    print(f"thumb on a pad — Hz sweep at {GAIN_DB} dB (pulse train)", flush=True)
    try:
        for hz in HZ_STEPS:
            print(f"=== pulse {hz} Hz ===", flush=True)
            for _ in range(REPEATS):
                h.pad_buzz("both", hz=hz, gain_db=GAIN_DB, duration_ms=BURST_MS)
                time.sleep(0.20)
            time.sleep(0.50)

        print("\n--- firmware TONE at same Hz (if this works, it's closer to sound) ---", flush=True)
        for hz in (120, 160, 200, 250, 300):
            print(f"=== tone {hz} Hz ===", flush=True)
            for _ in range(5):
                h.pad_tone("both", hz=hz, gain_db=GAIN_DB, duration_ms=90)
                time.sleep(0.28)
            time.sleep(0.45)

        print("\n--- chirp 80→320 Hz (log sweep ×3) ---", flush=True)
        for i in range(3):
            print(f"=== chirp {i + 1}/3 ===", flush=True)
            h.pad_chirp("both", start_hz=80, end_hz=320, gain_db=GAIN_DB, duration_ms=800)
            time.sleep(1.15)

        print("done — pick a pulse Hz; say if tone/chirp did anything", flush=True)
    finally:
        h.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
