#!/usr/bin/env python3
"""keycounterd — lifetime per-key statistics daemon (Wayland-safe via evdev).

Reads every kernel evdev keyboard node (/dev/input/event*), counts individual
key presses (autorepeat excluded) and persists LIFETIME totals to
    ${XDG_DATA_HOME:-~/.local/share}/keycounter/stats.json
using atomic writes (tmp -> fsync -> os.replace), periodic buffered flushes,
a daily rotating backup and a clean SIGTERM/SIGINT final flush.

On first start it migrates the legacy volatile session file
    $XDG_RUNTIME_DIR/keycounter_session.json
into the persistent store (renamed to *.migrated, never silently deleted).
"""

import fcntl
import glob
import json
import math
import os
import shutil
import signal
import socket
import sys
import time
from datetime import datetime, timezone
from selectors import DefaultSelector, EVENT_READ

APP_VERSION = "0.3.5"
DB_VERSION = 2  # v2 shape = keys + buttons + wheel + travel_px

try:
    from evdev import InputDevice, ecodes, list_devices
except ImportError:
    sys.stderr.write(
        "keycounterd: python-evdev is not installed "
        "(pacman -S python-evdev  or  pip install evdev)\n"
    )
    sys.exit(1)

# Shared config loader (tui.py has only stdlib imports; same install directory).
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    from tui import CONFIG_FILE as APP_CONFIG_FILE, read_app_config
except ImportError:  # standalone fallback
    APP_CONFIG_FILE = os.path.expanduser("~/.config/keycounter/config.json")

    def read_app_config():
        return {"flush_seconds": 0.5, "watch_seconds": 0.5}

# Mouse buttons we track. BTN_SIDE == BTN_BACK and BTN_EXTRA == BTN_FORWARD are
# identical evdev codes (275/276), counted once each.
MOUSE_BUTTON_CODES = {
    ecodes.BTN_LEFT, ecodes.BTN_RIGHT, ecodes.BTN_MIDDLE,
    ecodes.BTN_SIDE, ecodes.BTN_EXTRA,
}
MOUSE_BUTTON_NAMES = ("BTN_LEFT", "BTN_RIGHT", "BTN_MIDDLE", "BTN_SIDE", "BTN_EXTRA")
BTN_CANON = {code: name for code, name in zip(
    (ecodes.BTN_LEFT, ecodes.BTN_RIGHT, ecodes.BTN_MIDDLE, ecodes.BTN_SIDE, ecodes.BTN_EXTRA),
    MOUSE_BUTTON_NAMES,
)}


def _data_home():
    return os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")


def _runtime_dir():
    rd = os.environ.get("XDG_RUNTIME_DIR")
    if not rd or not os.path.isdir(rd):
        rd = "/tmp"
    return rd


STATE_DIR = os.path.join(_data_home(), "keycounter")
DB_FILE = os.path.join(STATE_DIR, "stats.json")
DB_TMP = DB_FILE + ".tmp"
DB_BAK = DB_FILE + ".bak"
LOCK_FILE = os.path.join(_runtime_dir(), "keycounterd.lock")
PRESS_SOCK = os.path.join(_runtime_dir(), "keycounter_press.sock")
LEGACY_SESSION_FILE = os.path.join(_runtime_dir(), "keycounter_session.json")


def log(msg):
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def file_birth_iso(path):
    """Best-effort creation timestamp of an existing file (ISO 8601).

    Uses the earliest of: filesystem birth time (statx, where available),
    ctime, mtime. For the legacy session file this can only approximate the
    true tracking start (the old daemon rewrote the file constantly), so the
    date is intentionally conservative."""
    st = os.stat(path)
    candidates = [st.st_ctime, st.st_mtime]
    birth = getattr(st, "st_birthtime", None)
    if birth:
        candidates.append(birth)
    ts = min(candidates)
    return datetime.fromtimestamp(ts, timezone.utc).astimezone().isoformat(timespec="seconds")


# ---------------------------------------------------------------- state

def new_state(created_at=None):
    return {
        "version": DB_VERSION,
        "app_version": APP_VERSION,
        "created_at": created_at or now_iso(),
        "keys": {},
        "buttons": {name: 0 for name in MOUSE_BUTTON_NAMES},
        "wheel": {"up": 0, "down": 0, "left": 0, "right": 0},
        "travel_px": 0,  # cursor odometer: sum of hypot(dx, dy) per frame (estimate)
    }


def normalize_state(loaded):
    """Build a valid state from a parsed JSON dict (tolerates older schemas)."""
    state = new_state(loaded.get("created_at"))
    keys = loaded.get("keys")
    if isinstance(keys, dict):
        state["keys"] = {str(k): int(v) for k, v in keys.items() if str(v).lstrip("-").isdigit()}
    buttons = loaded.get("buttons")
    if isinstance(buttons, dict):
        for name in MOUSE_BUTTON_NAMES:
            v = buttons.get(name)
            if isinstance(v, int) and v > 0:
                state["buttons"][name] = v
    wheel = loaded.get("wheel")
    if isinstance(wheel, dict):
        for d in ("up", "down", "left", "right"):
            v = wheel.get(d)
            if isinstance(v, int) and v > 0:
                state["wheel"][d] = v
    travel = loaded.get("travel_px")
    if isinstance(travel, int) and travel > 0:
        state["travel_px"] = travel
    state["app_version"] = APP_VERSION
    return state


def backup_if_new_day():
    """Copy stats.json -> stats.json.bak when its content is from a previous day."""
    try:
        mday = datetime.fromtimestamp(os.path.getmtime(DB_FILE)).date()
        if mday < datetime.now().date():
            shutil.copy2(DB_FILE, DB_BAK)
            log(f"daily backup written: {DB_BAK}")
    except OSError:
        pass


def load_state():
    """Load stats.json (corruption-safe), or initialize a fresh state.

    Returns (state, dirty)."""
    os.makedirs(STATE_DIR, exist_ok=True)
    if os.path.exists(DB_FILE):
        try:
            with open(DB_FILE, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            state = normalize_state(loaded)
            backup_if_new_day()
            return state, False
        except (OSError, ValueError) as exc:
            corrupt = DB_FILE + ".corrupt-" + time.strftime("%Y%m%d-%H%M%S")
            log(f"ERROR: stats.json unreadable ({exc}); moving it to {corrupt}")
            try:
                os.replace(DB_FILE, corrupt)
            except OSError:
                pass
            if os.path.exists(DB_BAK):
                log("falling back to last daily backup stats.json.bak")
                try:
                    shutil.copy2(DB_BAK, DB_FILE)
                    with open(DB_FILE, "r", encoding="utf-8") as f:
                        loaded = json.load(f)
                    state = normalize_state(loaded)
                    return state, False
                except (OSError, ValueError):
                    log("backup unreadable too; starting fresh (corrupt file kept as .corrupt-*)")
    return new_state(), True


def migrate_legacy(state):
    """Merge the legacy volatile session file into lifetime stats.

    Returns True when data was merged (caller must persist immediately).
    The legacy file is renamed to *.migrated so it can never be lost."""
    if not os.path.exists(LEGACY_SESSION_FILE):
        return False
    try:
        with open(LEGACY_SESSION_FILE, "r", encoding="utf-8") as f:
            legacy = json.load(f)
    except (OSError, ValueError) as exc:
        log(f"legacy session file unreadable ({exc}); leaving it untouched")
        return False
    if not isinstance(legacy, dict):
        return False
    merged, moved = 0, 0
    for name, val in legacy.items():
        try:
            v = int(val)
        except (TypeError, ValueError):
            continue
        if v <= 0 or not str(name).startswith("KEY_"):
            continue
        state["keys"][str(name)] = state["keys"].get(str(name), 0) + v
        merged += v
        moved += 1
    # For a fresh store, honor the legacy file's age as the real tracking start.
    try:
        born = file_birth_iso(LEGACY_SESSION_FILE)
        if born < state["created_at"]:
            state["created_at"] = born
    except OSError:
        pass
    keep = LEGACY_SESSION_FILE + ".migrated"
    try:
        os.replace(LEGACY_SESSION_FILE, keep)
    except OSError as exc:
        log(f"could not rename legacy file ({exc}); skipping merge to avoid double counting")
        return False
    log(f"migrated {moved} legacy session counters ({merged} presses) -> {DB_FILE}; "
        f"legacy kept as {os.path.basename(keep)}")
    return True


def save_state(state):
    """Atomic durable write: tmp -> fsync -> os.replace -> dir fsync."""
    with open(DB_TMP, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(DB_TMP, DB_FILE)
    try:
        dfd = os.open(STATE_DIR, os.O_RDONLY)
        os.fsync(dfd)
        os.close(dfd)
    except OSError:
        pass


# ---------------------------------------------------------------- devices

def iter_device_paths():
    try:
        return list_devices()
    except Exception:
        return sorted(glob.glob("/dev/input/event*"))


def device_kind(dev):
    """Classify a device: returns a (keyboard, mouse) bool tuple, or None if
    it is neither.

    Keyboard: ANY EV_KEY node is tracked. The old filter (`KEY_A in
    capabilities`) missed laptop/external keyboards whose capabilities are split
    across nodes (media/Fn/consumer nodes carry no KEY_A); KEY_FN and KEY_FN_*
    codes are recorded when the firmware exposes them.
    Mouse: emits EV_REL (relative motion / wheels) or carries tracked
    BTN_* buttons. Touchscreens/EV_ABS-only devices stay out."""
    try:
        caps = dev.capabilities()
    except OSError:
        return None
    key_codes = caps.get(ecodes.EV_KEY, [])
    kbd = any(press_name(c) for c in key_codes)
    mouse = bool(caps.get(ecodes.EV_REL)) or any(c in MOUSE_BUTTON_CODES for c in key_codes)
    if not (kbd or mouse):
        return None
    return (kbd, mouse)


def press_name(code):
    """Human-readable KEY_* name for an evdev code, or None."""
    name = ecodes.KEY.get(code)
    if isinstance(name, (list, tuple)):
        # evdev 1.x uses lists, evdev >= 2.0 tuples for aliased codes (113, 152, ...)
        name = name[0] if name else None
    if name and name.startswith("KEY_"):
        return name
    return None


def count_press(keys, code):
    name = press_name(code)
    if name:
        keys[name] = keys.get(name, 0) + 1
        return 1
    return 0


def flush_travel(dev, state):
    """Fold pending REL_X/REL_Y deltas into the odometer (one input frame)."""
    pending = getattr(dev, "_kc", None)
    if not pending or not (pending["dx"] or pending["dy"]):
        return False
    state["travel_px"] += int(round(math.hypot(pending["dx"], pending["dy"])))
    pending["dx"] = pending["dy"] = 0
    return True


def handle_event(ev, state, dev):
    """Apply one input event to the state. Returns True when something changed.

    Pending REL_X/REL_Y deltas are accumulated per device and folded into the
    travel odometer at EV_SYN / read-batch boundaries (hypot estimate per frame)."""
    if ev.type == ecodes.EV_KEY:
        if ev.value != 1:  # press only: no releases, no autorepeat
            return False
        canon = BTN_CANON.get(ev.code)
        if canon:
            state["buttons"][canon] = state["buttons"].get(canon, 0) + 1
            return True
        return bool(count_press(state["keys"], ev.code))
    if ev.type == ecodes.EV_REL:
        if ev.code == ecodes.REL_WHEEL and ev.value:
            if ev.value > 0:
                state["wheel"]["up"] += ev.value
            else:
                state["wheel"]["down"] += -ev.value
            return True
        if ev.code == ecodes.REL_HWHEEL and ev.value:
            if ev.value > 0:
                state["wheel"]["right"] += ev.value
            else:
                state["wheel"]["left"] += -ev.value
            return True
        if ev.code == ecodes.REL_X:
            dev._kc["dx"] += ev.value
            return True
        if ev.code == ecodes.REL_Y:
            dev._kc["dy"] += ev.value
            return True
        return False
    if ev.type == ecodes.EV_SYN:
        return flush_travel(dev, state)
    return False


def scan_devices(selector, tracked, denied_logged):
    for path in iter_device_paths():
        if path in tracked:
            continue
        try:
            dev = InputDevice(path)
        except PermissionError:
            if path not in denied_logged:
                denied_logged.add(path)
                log(f"PERMISSION DENIED on {path} — is this process in the `input` "
                    f"group? (usermod -aG input $USER, then full logout/login)")
            continue
        except OSError:
            continue
        kind = device_kind(dev)
        if kind is None:
            try:
                dev.close()
            except OSError:
                pass
            continue
        try:
            selector.register(dev, EVENT_READ)
        except (OSError, ValueError):
            try:
                dev.close()
            except OSError:
                pass
            continue
        dev._kc = {"dx": 0, "dy": 0}
        tracked[path] = dev
        tags = "+".join(tag for tag, on in (("kbd", kind[0]), ("mouse", kind[1])) if on)
        log(f"tracking {path} — {dev.name} [{tags}]")


def drop_device(selector, key, tracked):
    dev = key.fileobj
    log(f"device gone: {getattr(dev, 'path', '?')}")
    try:
        selector.unregister(key.fd)
    except Exception:
        pass
    try:
        dev.close()
    except Exception:
        pass
    try:
        tracked.pop(dev.path, None)
    except Exception:
        pass


# ------------------------------------------------------- press broadcast

class PressBroadcaster:
    """Live press notifications for GUI flash feedback (v0.3.5+).

    Unix domain socket; the daemon pays for it only while a client is
    connected (one non-blocking send per counted key press, microseconds).
    With no GUI open the cost is a single empty-dict check per press.
    A broken or slow client is dropped, never fatal."""

    def __init__(self, path=PRESS_SOCK):
        self.path = path
        self.sock = None
        self.key = None
        self.selector = None
        self.clients = {}  # fd -> (socket, selector key)

    def start(self, selector):
        try:
            if os.path.exists(self.path):
                os.unlink(self.path)
            self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.sock.bind(self.path)
            self.sock.listen(4)
            self.sock.setblocking(False)
            os.chmod(self.path, 0o600)
        except OSError as exc:
            log(f"press socket disabled ({exc}); GUI flash feedback off")
            self.sock = None
            return
        self.selector = selector
        self.key = selector.register(self.sock, EVENT_READ)
        log(f"press socket listening at {self.path}")

    def handle_key(self, key):
        """Selector callback: True when the event belonged to the broadcaster."""
        if self.sock is not None and key.fileobj is self.sock:
            self.accept_pending()
            return True
        fd = key.fileobj.fileno()
        if fd not in self.clients:
            return False
        conn = self.clients[fd][0]
        try:
            if conn.recv(4096):  # clients never send; data means garbage
                return True
        except OSError:
            pass
        self.drop(fd)
        return True

    def accept_pending(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except (BlockingIOError, InterruptedError):
                return
            except OSError:
                return
            conn.setblocking(False)
            try:
                ckey = self.selector.register(conn, EVENT_READ)
            except (KeyError, ValueError, OSError):
                conn.close()
                return
            self.clients[conn.fileno()] = (conn, ckey)

    def drop(self, fd):
        entry = self.clients.pop(fd, None)
        if entry is None:
            return
        conn, ckey = entry
        try:
            # unregister takes the FILE OBJECT, not the SelectorKey: passing
            # the key raises ValueError("Invalid file object") and would leave
            # a stale epoll entry, so the next client reusing this fd failed
            # to register and got dropped (GUI flash dead until daemon restart).
            self.selector.unregister(conn)
        except (KeyError, ValueError, OSError):
            pass
        try:
            conn.close()
        except OSError:
            pass

    def broadcast(self, name):
        if not self.clients:
            return
        data = name.encode() + b"\n"
        for fd in list(self.clients):
            try:
                self.clients[fd][0].send(data)
            except OSError:
                self.drop(fd)

    def close(self):
        for fd in list(self.clients):
            self.drop(fd)
        if self.sock is not None:
            try:
                if self.selector is not None:
                    self.selector.unregister(self.sock)
            except (KeyError, ValueError):
                pass
            try:
                self.sock.close()
            finally:
                self.sock = None
                try:
                    os.unlink(self.path)
                except OSError:
                    pass


# ---------------------------------------------------------------- main

def acquire_lock():
    """Single-instance guard: another daemon must not double-count."""
    try:
        fd = os.open(LOCK_FILE, os.O_CREAT | os.O_RDWR, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        os.write(fd, str(os.getpid()).encode())
        return fd
    except OSError:
        return None


def main():
    lock_fd = acquire_lock()
    if lock_fd is None:
        log("another keycounterd is already running (lock held); exiting.")
        return 1

    log(f"keycounterd {APP_VERSION} starting (pid={os.getpid()}, uid={os.getuid()}, "
        f"groups={os.getgroups()})")
    state, dirty = load_state()
    if migrate_legacy(state):
        dirty = True
    if dirty:
        save_state(state)
        dirty = False

    selector = DefaultSelector()
    tracked = {}
    denied_logged = set()
    broadcaster = PressBroadcaster()
    broadcaster.start(selector)

    stopping = {"flag": False}

    def on_signal(signum, _frame):
        stopping["flag"] = True

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    scan_devices(selector, tracked, denied_logged)
    if not tracked:
        log("WARNING: no keyboard/mouse devices tracked yet — check `keycounter doctor`")

    last_flush = time.monotonic()
    flush_secs = read_app_config()["flush_seconds"]
    try:
        last_cfg_mtime = os.stat(APP_CONFIG_FILE).st_mtime
    except OSError:
        last_cfg_mtime = 0.0
    while not stopping["flag"]:
        scan_devices(selector, tracked, denied_logged)  # hotplug: attach/detach safely
        for key, _ in selector.select(timeout=1.0):
            if broadcaster.handle_key(key):
                continue
            dev = key.fileobj
            try:
                changed = False
                for event in dev.read():
                    if handle_event(event, state, dev):
                        changed = True
                        if event.type == ecodes.EV_KEY and event.value == 1:
                            pname = press_name(event.code)
                            if pname:
                                broadcaster.broadcast(pname)
                if flush_travel(dev, state):  # evdev.read() filters EV_SYN
                    changed = True
                if changed:
                    dirty = True
            except OSError as exc:
                log(f"read error on {getattr(dev, 'path', '?')}: {exc}")
                drop_device(selector, key, tracked)
        now = time.monotonic()
        try:  # hot config reload (keycounter config flush=... applies within ~1 s)
            cfg_mtime = os.stat(APP_CONFIG_FILE).st_mtime
        except OSError:
            cfg_mtime = 0.0
        if cfg_mtime != last_cfg_mtime:
            last_cfg_mtime = cfg_mtime
            flush_secs = read_app_config()["flush_seconds"]
            log(f"config reloaded: flush_seconds={flush_secs}")
        if dirty and now - last_flush >= flush_secs:
            try:
                save_state(state)
                dirty = False
                last_flush = now
            except OSError as exc:
                log(f"ERROR persisting stats: {exc}")
    broadcaster.close()
    if dirty:
        save_state(state)
    log("shutdown complete (final flush done)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
