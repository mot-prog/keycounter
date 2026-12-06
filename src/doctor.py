#!/usr/bin/env python3
"""keycounter doctor — one-shot environment diagnostics.

Reports: python/evdev availability, `input` group membership (configured vs
active), every /dev/input node with openability + keyboard eligibility, the
systemd --user service state, and the persistent stats file (age, totals,
tracking-since date). Exits 1 when any FAIL is present.
"""

import glob
import grp
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime

GREEN, YELLOW, RED, DIM, BOLD, RESET = (
    "\033[32m", "\033[33m", "\033[31m", "\033[38;5;240m", "\033[1m", "\033[0m",
)

fails = 0
warns = 0


def ok(msg):
    print(f"  {GREEN}OK  {RESET}{msg}")


def warn(msg):
    global warns
    warns += 1
    print(f"  {YELLOW}WARN{RESET} {msg}")


def fail(msg):
    global fails
    fails += 1
    print(f"  {RED}FAIL{RESET} {msg}")


def head(title):
    print(f"\n{BOLD}{title}{RESET}")


def data_home():
    return os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")


def runtime_dir():
    rd = os.environ.get("XDG_RUNTIME_DIR")
    return rd if rd and os.path.isdir(rd) else "/tmp"


def pkg_hint(arch_name, deb_name):
    """Install hint matching the distro's package manager (display only)."""
    import shutil
    if shutil.which("pacman"):
        return f"sudo pacman -S {arch_name}"
    if shutil.which("apt-get"):
        return f"sudo apt-get install {deb_name}"
    if shutil.which("dnf"):
        return f"sudo dnf install {deb_name}"
    if shutil.which("zypper"):
        return f"sudo zypper install {deb_name}"
    return "pip install --user (name may vary)"


def check_python_evdev():
    head("Python / evdev")
    ok(f"python {sys.version.split()[0]}")
    try:
        import evdev
        ok(f"python-evdev importable ({getattr(evdev, '__version__', 'version unknown')})")
    except ImportError:
        fail(f"python-evdev NOT installed — `{pkg_hint('python-evdev', 'python3-evdev')}` or `pip install --user evdev`")
        return False
    try:
        import pyudev  # noqa: F401
        ok("pyudev importable (device discovery)")
    except ImportError:
        warn("pyudev missing — daemon falls back to globbing /dev/input/event*")
    return True


def check_groups():
    head("`input` group permissions")
    try:
        gr = grp.getgrnam("input")
    except KeyError:
        fail("no `input` group on this system")
        return
    user = os.environ.get("USER") or ""
    configured = user in gr.gr_mem
    active = gr.gr_gid in os.getgroups()
    if active:
        ok(f"`input` group ACTIVE in this session (gid {gr.gr_gid})")
    elif configured:
        warn(f"`{user}` is in /etc/group input but NOT active in this process — "
             "finish the full logout/login cycle. The systemd --user daemon inherits the "
             "user manager's groups, so the user manager must also be restarted "
             "(logout/login, or `systemctl --user daemon-reexec` won't reload groups — "
             "a real re-login or reboot is the safe fix).")
    else:
        fail(f"`{user}` not in the `input` group — run `sudo usermod -aG input {user}` "
             "then log out and back in (SSH-only sessions need reconnect).")


def check_devices():
    head("Input devices (/dev/input/event*)")
    try:
        from evdev import InputDevice, ecodes, list_devices
    except ImportError:
        warn("skipped (evdev unavailable)")
        return
    try:
        paths = list_devices()
    except Exception:
        paths = sorted(glob.glob("/dev/input/event*"))
    if not paths:
        fail("no /dev/input/event* nodes visible. If you are running this from a "
             "container/VM without /dev/input passthrough, run doctor on the host.")
        return
    tracked = 0
    for p in paths:
        try:
            dev = InputDevice(p)
        except PermissionError:
            fail(f"{p}: PERMISSION DENIED (input group not active here)")
            continue
        except OSError as exc:
            warn(f"{p}: cannot open ({exc})")
            continue
        caps = dev.capabilities()
        keys = caps.get(ecodes.EV_KEY, [])
        rel = caps.get(ecodes.EV_REL, [])
        mouse_btn_codes = {ecodes.BTN_LEFT, ecodes.BTN_RIGHT, ecodes.BTN_MIDDLE,
                           ecodes.BTN_SIDE, ecodes.BTN_EXTRA}

        def is_key_name(c):
            name = ecodes.KEY.get(c)
            if isinstance(name, list):
                name = name[0] if name else None
            return bool(name) and str(name).startswith("KEY_")

        kbd = any(is_key_name(c) for c in keys)
        mouse = bool(rel) or any(c in mouse_btn_codes for c in keys)
        if kbd or mouse:
            tracked += 1
            tags = "+".join(t for t, on in (("kbd", kbd), ("mouse", mouse)) if on)
            fn = "  [KEY_FN ✓]" if kbd and ecodes.KEY_FN in keys else ""
            ok(f"{p} · {dev.name} · [{tags}] · {len(keys)} key/btn codes{fn}")
        else:
            ok(f"{DIM}{p} · {dev.name} · no keyboard/mouse capabilities (ignored){RESET}")
        dev.close()
    if tracked == 0:
        fail("no keyboard/mouse-capable device found")


def check_service():
    head("systemd --user service")
    try:
        r = subprocess.run(["systemctl", "--user", "is-active", "keycounter.service"],
                           capture_output=True, text=True, timeout=10)
        state = r.stdout.strip()
        if state == "active":
            ok("keycounter.service is active")
        else:
            fail(f"keycounter.service is {state or 'unknown'} — run `keycounter start`")
        return state == "active"
    except (OSError, subprocess.TimeoutExpired) as exc:
        warn(f"cannot query systemctl --user ({exc})")
        return False


def check_stats():
    head("Persistent statistics store")
    db = os.path.join(data_home(), "keycounter", "stats.json")
    legacy = os.path.join(runtime_dir(), "keycounter_session.json")
    if os.path.exists(db):
        try:
            st = os.stat(db)
            with open(db, "r", encoding="utf-8") as f:
                data = json.load(f)
            keys = data.get("keys", {})
            total = sum(int(v) for v in keys.values())
            age = time.time() - st.st_mtime
            ok(f"{db} · {len(keys)} keys · {total:,} presses · {st.st_size:,} bytes")
            buttons = data.get("buttons") or {}
            wheel = data.get("wheel") or {}
            clicks = sum(int(v) for v in buttons.values() if isinstance(v, int))
            ticks = sum(int(v) for v in wheel.values() if isinstance(v, int))
            travel = int(data.get("travel_px") or 0)
            if clicks or ticks or travel:
                ok(f"mouse: {clicks:,} clicks · {ticks:,} wheel ticks · travel {travel:,} px")
            ok(f"created_at: {data.get('created_at', '?')}  app: {data.get('app_version', '?')}")
            try:
                dt = datetime.fromisoformat(data["created_at"])
                days = (datetime.now().astimezone().date() - dt.date()).days + 1
                ok(f"tracking since {dt.date().isoformat()} ({days} days)")
            except (KeyError, ValueError):
                warn("created_at missing/invalid")
            if os.path.exists(db + ".bak"):
                ok(f"daily backup present ({os.path.getsize(db + '.bak'):,} bytes)")
            return age
        except (OSError, ValueError) as exc:
            fail(f"{db} unreadable ({exc})")
    else:
        warn(f"{db} does not exist yet — it is created on the first daemon start")
    if os.path.exists(legacy):
        warn(f"legacy volatile file still present: {legacy} "
             "(migrated automatically on next daemon start; do not delete it manually)")
    legacy_cli = os.path.expanduser("~/.local/bin/keycounter.py")
    if os.path.exists(legacy_cli):
        warn(f"legacy prototype still present: {legacy_cli} (install.sh removes it)")
    return None


def main():
    print(f"{BOLD}keycounter doctor{RESET} {DIM}· {datetime.now().isoformat(timespec='seconds')}"
          f" · host={os.uname().nodename}{RESET}")
    have_evdev = check_python_evdev()
    check_groups()
    if have_evdev:
        check_devices()
    active = check_service()
    age = check_stats()
    if age is not None:
        if active and age > 15:
            warn(f"stats.json not written for {age:.0f}s while service is active — "
                 "press some keys, or check `journalctl --user -u keycounter -b`")
        elif active:
            ok(f"stats fresh (last write {age:.0f}s ago)")

    print(f"\n{BOLD}Summary:{RESET} {fails} fail, {warns} warn")
    if fails:
        print(f"{DIM}Daemon logs: journalctl --user -u keycounter.service -b{RESET}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
