#!/usr/bin/env python3
"""keycounter probe — print raw evdev events for N seconds (default 20).

Purpose: find out what a "dead" key really sends (or whether it sends
anything at all — e.g. the Fn keycap on many keyboards is handled entirely
by the keyboard's own microcontroller and never reaches Linux). Run it,
press the key, read the line.

If nothing is printed while pressing the key, NO Linux tool can count it —
it is physically swallowed by the firmware.
"""
import glob
import sys
import time

try:
    from evdev import InputDevice, ecodes
except ImportError:
    sys.stderr.write("probe: python-evdev not installed (pacman -S python-evdev)\n")
    sys.exit(1)


def first_name(name):
    """evdev >= 2 maps some codes to a TUPLE of alias names — take the first.
    (evdev 1.x, e.g. Debian's python3-evdev, yields a plain string.)"""
    return name[0] if isinstance(name, tuple) else name


def keyname(code):
    n = ecodes.keys.get(code)
    if n is None:
        # some evdev versions store None for unassigned codes — .get's default
        # never fires because the key EXISTS with a None value
        return f"code_{code}"
    return first_name(n)


def main():
    dur = 20.0
    if len(sys.argv) > 1:
        try:
            dur = max(0.5, float(sys.argv[1]))
        except ValueError:
            print(f"(ignoring {sys.argv[1]!r}; duration must be a number of seconds)")
    devs = []
    for p in sorted(glob.glob("/dev/input/event*")):
        try:
            devs.append(InputDevice(p))
        except OSError:
            pass
    if not devs:
        print("No readable /dev/input/event* nodes — is this user in the 'input' "
              "group AND re-logged-in afterwards? (root can use `evtest` instead)")
        return 2
    print(f"Probing {len(devs)} device(s) for {dur:.0f} s — press the key(s) now. "
          f"(only EV_KEY lines are printed)")
    for d in devs:
        caps = d.capabilities().get(ecodes.EV_KEY, [])
        names = {keyname(c if not isinstance(c, tuple) else c[0]) for c in caps}
        if any(n.startswith("KEY_FN") for n in names):
            print(f"  note: {d.name!r} advertises KEY_FN capability")
    end = time.monotonic() + dur
    seen = 0
    try:
        while time.monotonic() < end:
            for d in devs:
                try:
                    for ev in d.read():
                        if ev.type != ecodes.EV_KEY:
                            continue
                        name = keyname(ev.code)
                        print(f"{time.strftime('%H:%M:%S')} {d.name[:26]:26} "
                              f"{name} value={ev.value}")
                        seen += 1
                except OSError:
                    pass
            time.sleep(0.02)
    except KeyboardInterrupt:
        pass
    if seen == 0:
        print("done — 0 EV_KEY events: if you pressed the key anyway, its firmware "
              "swallows it (untrackable — see README Notes).")
    else:
        print(f"done — {seen} EV_KEY event(s).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
