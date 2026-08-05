#!/usr/bin/env python3
"""Body rumble sweep: 5..100 ms step 5, 20 hits each.

Uses Deck hidraw 0xEB motors + any evdev FF device (Steam xbox pad).
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from neptune_hid import PadHaptics

REPEATS = 20
STEP_MS = 5
MAX_MS = 100
STRENGTH = 40000


def _ff_devices():
    try:
        from evdev import InputDevice, ecodes
    except Exception:
        return []
    out = []
    for path in sorted(Path("/dev/input").glob("event*")):
        try:
            dev = InputDevice(str(path))
        except OSError:
            continue
        caps = dev.capabilities()
        if ecodes.EV_FF not in caps:
            continue
        out.append(dev)
    return out


def _ff_pulse(devs, duration_ms: int, mag: int = 0xC000) -> None:
    if not devs:
        return
    from evdev import ecodes, ff

    ids: list[tuple[object, int]] = []
    for dev in devs:
        try:
            effect = ff.Effect(
                ecodes.FF_RUMBLE,
                -1,
                0,
                ff.Trigger(0, 0),
                ff.Replay(max(1, duration_ms), 0),
                ff.EffectType(
                    ff_rumble_effect=ff.Rumble(strong_magnitude=mag, weak_magnitude=mag),
                ),
            )
            eid = dev.upload_effect(effect)
            dev.write(ecodes.EV_FF, eid, 1)
            ids.append((dev, eid))
        except OSError as exc:
            print(f"  ff fail {dev.path}: {exc}", flush=True)
    time.sleep(max(0.001, duration_ms / 1000.0))
    for dev, eid in ids:
        try:
            dev.erase_effect(eid)
        except OSError:
            pass


def main() -> int:
    h = PadHaptics()
    ff_devs = _ff_devices()
    print(f"hidraw targets: {len(h.targets)} ok={h.ok}", flush=True)
    for dev in ff_devs:
        print(f"evdev ff: {dev.path} {dev.name!r}", flush=True)
    if not h.ok and not ff_devs:
        print("no rumble backend", file=sys.stderr)
        return 1

    print("\nTEST: three 250 ms strong pulses — you should feel these", flush=True)
    for i in range(3):
        sent = h.body_wait(250, strength=STRENGTH) if h.ok else 0
        _ff_pulse(ff_devs, 250)
        print(f"  test {i + 1}/3 hid_sends={sent}", flush=True)
        time.sleep(0.45)

    durs = list(range(STEP_MS, MAX_MS + 1, STEP_MS))
    print(
        f"\nsweep {durs[0]}-{durs[-1]} ms, +{STEP_MS} ms, "
        f"{REPEATS} hits/step, strength={STRENGTH}",
        flush=True,
    )
    try:
        for dur in durs:
            print(f"=== {dur} ms ===", flush=True)
            gap = 0.16
            for _ in range(REPEATS):
                if h.ok:
                    h.body_wait(dur, strength=STRENGTH)
                _ff_pulse(ff_devs, dur)
                time.sleep(gap)
            time.sleep(0.65)
        print("done — note which ms felt best", flush=True)
    finally:
        if h.ok:
            h.rumble(0, 0)
            h.close()
        for dev in ff_devs:
            try:
                dev.close()
            except Exception:
                pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
