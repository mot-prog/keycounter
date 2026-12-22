#!/usr/bin/env python3
"""Offline tests for keycounter (runnable in a container without /dev/input).

Covers: legacy migration, created_at from legacy file age, no double-counting
on restart, single-instance lock, clean SIGTERM shutdown with final flush,
daily backup on new day, press_name/KEY_FN mapping, mouse event handling
(buttons, wheel directions, travel odometer, device_kind, v1 schema upgrade),
TUI rendering (Fn keycap, tracking-since bezel, mouse panel), and the guarded
reset in the CLI.
"""
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from datetime import datetime

ANSI_RE = re.compile(r"\033\[[0-9;]*m")

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DAEMON = os.path.join(REPO, "src", "daemon.py")
TUI = os.path.join(REPO, "src", "tui.py")
CLI = os.path.join(REPO, "src", "keycounter.sh")

tmp = tempfile.mkdtemp(prefix="kct-test-")
HOME = os.path.join(tmp, "home")
RT = os.path.join(tmp, "run")
os.makedirs(HOME, exist_ok=True)
os.makedirs(RT, exist_ok=True)

# Env must be set BEFORE importing daemon (paths are module constants).
os.environ["HOME"] = HOME
os.environ.pop("XDG_DATA_HOME", None)
os.environ["XDG_RUNTIME_DIR"] = RT

sys.path.insert(0, os.path.join(REPO, "src"))
import daemon  # noqa: E402

PASS = 0


def check(cond, name):
    global PASS
    assert cond, f"FAILED: {name}"
    PASS += 1
    print(f"  ok  {name}")


def env_for_sub():
    e = dict(os.environ)
    e["HOME"] = HOME
    e["XDG_RUNTIME_DIR"] = RT
    e.pop("XDG_DATA_HOME", None)
    return e


# ---------------------------------------------------------------- unit: names
check(daemon.press_name(30) == "KEY_A", "press_name KEY_A (30)")
check(daemon.press_name(0x1D0) == "KEY_FN", "press_name KEY_FN (0x1d0)")
check(daemon.press_name(9999) is None, "press_name unknown code -> None")
list_code = next((c for c, v in __import__("evdev").ecodes.KEY.items()
                  if isinstance(v, list) and v and v[0].startswith("KEY_")), None)
if list_code is not None:
    check(daemon.press_name(list_code) == __import__("evdev").ecodes.KEY[list_code][0],
          "press_name handles list-named code")
check(daemon.count_press({"KEY_A": 1}, 30) == 1, "count_press increments")

# ---------------------------------------------------------------- unit: mouse
from evdev import ecodes  # noqa: E402


class FakeEv:
    def __init__(self, t, c, v):
        self.type, self.code, self.value = t, c, v


class FakeDev:
    def __init__(self, caps=None):
        self._kc = {"dx": 0, "dy": 0}
        self._caps = caps or {}

    def capabilities(self):
        return self._caps


st = daemon.new_state()
fd = FakeDev()
daemon.handle_event(FakeEv(ecodes.EV_KEY, ecodes.BTN_LEFT, 1), st, fd)
check(st["buttons"]["BTN_LEFT"] == 1, "handle_event counts BTN_LEFT press")
daemon.handle_event(FakeEv(ecodes.EV_KEY, ecodes.BTN_LEFT, 0), st, fd)
check(st["buttons"]["BTN_LEFT"] == 1, "button release not counted")
daemon.handle_event(FakeEv(ecodes.EV_KEY, ecodes.BTN_TOOL_FINGER, 1), st, fd)
check(sum(st["buttons"].values()) == 1, "untracked BTN_* codes (touchpad tool) ignored")
daemon.handle_event(FakeEv(ecodes.EV_REL, ecodes.REL_WHEEL, 3), st, fd)
daemon.handle_event(FakeEv(ecodes.EV_REL, ecodes.REL_WHEEL, -2), st, fd)
daemon.handle_event(FakeEv(ecodes.EV_REL, ecodes.REL_HWHEEL, -1), st, fd)
check(st["wheel"] == {"up": 3, "down": 2, "left": 1, "right": 0}, "wheel tick directions")
daemon.handle_event(FakeEv(ecodes.EV_REL, ecodes.REL_X, 3), st, fd)
daemon.handle_event(FakeEv(ecodes.EV_REL, ecodes.REL_Y, 4), st, fd)
check(daemon.flush_travel(fd, st) and st["travel_px"] == 5, "travel odometer hypot(3,4)=5")
check(not daemon.flush_travel(fd, st), "travel flush idempotent when idle")
check(daemon.device_kind(FakeDev({ecodes.EV_KEY: [ecodes.KEY_A]})) == (True, False),
      "device_kind: keyboard")
check(daemon.device_kind(FakeDev({ecodes.EV_REL: [ecodes.REL_X],
                                  ecodes.EV_KEY: [ecodes.BTN_LEFT]})) == (False, True),
      "device_kind: mouse")
check(daemon.device_kind(FakeDev({ecodes.EV_ABS: [0, 1]})) is None,
      "device_kind: touchpad-only device ignored")
old_schema = {"version": 1, "app_version": "0.2.0", "created_at": "2026-01-01T00:00:00+01:00",
              "keys": {"KEY_A": 3}}
norm = daemon.normalize_state(old_schema)
check(norm["keys"] == {"KEY_A": 3} and norm["buttons"]["BTN_LEFT"] == 0
      and norm["travel_px"] == 0,
      "normalize_state upgrades v1 store (adds mouse sections)")
check(norm["version"] == 2, "normalize_state stamps schema version 2")

# ---------------------------------------------------------------- unit: backup
db = daemon.DB_FILE
os.makedirs(daemon.STATE_DIR, exist_ok=True)
state0 = daemon.new_state("2026-01-01T12:00:00+01:00")
state0["keys"] = {"KEY_A": 7}
daemon.save_state(state0)
old = time.time() - 86400 * 2
os.utime(db, (old, old))
loaded, dirty = daemon.load_state()
check(os.path.exists(daemon.DB_BAK), "daily backup created when file is from a previous day")
check(loaded["keys"] == {"KEY_A": 7}, "load_state round-trips keys")
check(loaded["created_at"] == "2026-01-01T12:00:00+01:00", "created_at preserved across reload")

# ---------------------------------------------------------------- migration E2E
legacy = {"KEY_A": 5, "KEY_SPACE": 10, "KEY_FN": 2, "bogus": 99, "KEY_NEG": -3}
legacy_path = os.path.join(RT, "keycounter_session.json")
with open(legacy_path, "w") as f:
    json.dump(legacy, f)
born = time.time() - 86400 * 30
os.utime(legacy_path, (born, born))
os.remove(db)
os.remove(daemon.DB_BAK)

proc = subprocess.Popen([sys.executable, DAEMON], env=env_for_sub(),
                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
time.sleep(1.2)
proc.send_signal(signal.SIGTERM)
out = proc.communicate(timeout=10)[0]
check(proc.returncode == 0, "daemon exits 0 on SIGTERM")
check("migrated" in out and "shutdown complete" in out, "migration + final flush logged")

with open(db) as f:
    data = json.load(f)
check(data["keys"] == {"KEY_A": 5, "KEY_SPACE": 10, "KEY_FN": 2},
      "legacy counts merged; non-KEY_/negative keys dropped")
check(data["version"] == 2, "persisted store declares schema version 2")
created = datetime.fromisoformat(data["created_at"])
check((datetime.now().astimezone() - created).days >= 28,
      "created_at backdated to legacy file age (~30 days)")
check(not os.path.exists(legacy_path) and os.path.exists(legacy_path + ".migrated"),
      "legacy file renamed to .migrated (never silently deleted)")

# restart: no double count
proc = subprocess.Popen([sys.executable, DAEMON], env=env_for_sub(),
                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
time.sleep(1.0)
proc.send_signal(signal.SIGTERM)
out = proc.communicate(timeout=10)[0]
with open(db) as f:
    data = json.load(f)
check(data["keys"] == {"KEY_A": 5, "KEY_SPACE": 10, "KEY_FN": 2},
      "restart does not double-count legacy data")

# ---------------------------------------------------------------- lock guard
p1 = subprocess.Popen([sys.executable, DAEMON], env=env_for_sub(),
                      stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
time.sleep(0.8)
p2 = subprocess.run([sys.executable, DAEMON], env=env_for_sub(),
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=10)
check(p2.returncode == 1 and "already running" in p2.stdout,
      "second daemon refuses to start (single-instance lock)")
p1.send_signal(signal.SIGTERM)
p1.communicate(timeout=10)

# ---------------------------------------------------------------- TUI render
stats_env = env_for_sub()
stats_env["COLUMNS"] = "160"
r = subprocess.run([sys.executable, TUI], env=stats_env, stdout=subprocess.PIPE,
                   stderr=subprocess.STDOUT, text=True, timeout=10)
check(r.returncode == 0, "tui renders")
check("Fn" in r.stdout and "AltGr" in r.stdout, "bottom row shows Fn keycap (right of AltGr)")
check("Tracking since" in r.stdout and "╰" in r.stdout, "tracking-since engraved on bezel")
check("firmware" not in r.stdout.lower(), "no firmware note when KEY_FN has real counts")

# KEY_FN = 0 -> subtle firmware note
data["keys"]["KEY_FN"] = 0
with open(db, "w") as f:
    json.dump(data, f)
r_fn = subprocess.run([sys.executable, TUI], env=stats_env, stdout=subprocess.PIPE,
                      stderr=subprocess.STDOUT, text=True, timeout=10)
check("firmware" in r_fn.stdout.lower(), "Fn=0 shows firmware/hardware note")
data["keys"]["KEY_FN"] = 2
with open(db, "w") as f:
    json.dump(data, f)
plain = ANSI_RE.sub("", r.stdout)
check("Top 5: SPACE: 10, Q: 5, Fn: 2" in plain,
      "Top 5 sorted, friendly names (KEY_A -> AZERTY Q)")

# mouse panel appears when mouse data exists
data["buttons"] = {"BTN_LEFT": 120, "BTN_RIGHT": 30, "BTN_MIDDLE": 4,
                   "BTN_SIDE": 12, "BTN_EXTRA": 8}
data["wheel"] = {"up": 400, "down": 350, "left": 5, "right": 2}
data["travel_px"] = 3_420_000
with open(db, "w") as f:
    json.dump(data, f)
r_m = subprocess.run([sys.executable, TUI], env=stats_env, stdout=subprocess.PIPE,
                     stderr=subprocess.STDOUT, text=True, timeout=10)
check("Mouse" in r_m.stdout and "clicks" in r_m.stdout and "travel" in r_m.stdout,
      "mouse panel rendered when data present")
check("≈ 3.42 Mpx ≈ 905 m" in r_m.stdout, "travel odometer humanized (@96 dpi conversion)")
for sect in ("buttons", "wheel"):
    data.pop(sect)
data["travel_px"] = 0
with open(db, "w") as f:
    json.dump(data, f)
r_nm = subprocess.run([sys.executable, TUI], env=stats_env, stdout=subprocess.PIPE,
                      stderr=subprocess.STDOUT, text=True, timeout=10)
check("Mouse" not in r_nm.stdout, "mouse panel hidden when no mouse data")

# legacy fallback in tui (no stats, legacy present)
r2_home = os.path.join(tmp, "home2")
os.makedirs(os.path.join(r2_home, ".local", "share"), exist_ok=True)
rt2 = os.path.join(tmp, "run2")
os.makedirs(rt2, exist_ok=True)
with open(os.path.join(rt2, "keycounter_session.json"), "w") as f:
    json.dump({"KEY_A": 1}, f)
e2 = dict(os.environ); e2["HOME"] = r2_home; e2["XDG_RUNTIME_DIR"] = rt2
e2["COLUMNS"] = "160"; e2.pop("XDG_DATA_HOME", None)
r2 = subprocess.run([sys.executable, TUI], env=e2, stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT, text=True, timeout=10)
check("migration pending" in r2.stdout, "tui flags pending migration when reading legacy file")

# ---------------------------------------------------------------- CLI guard
r = subprocess.run(["bash", CLI, "reset"], env=env_for_sub(),
                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=10)
check(r.returncode == 1 and "--confirm-wipe" in r.stdout, "reset refuses without --confirm-wipe")
r = subprocess.run(["bash", CLI, "bogus-cmd"], env=env_for_sub(),
                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=10)
check(r.returncode == 1 and "Usage" in r.stdout, "CLI shows usage on unknown command")

# ---------------------------------------------------------------- latency config
import tui  # noqa: E402  (env already pinned above; stdlib-only module)
cfg = tui.read_app_config()
check(cfg == {"flush_seconds": 0.5, "watch_seconds": 0.5},
      "config defaults without config file (flush 0.5 s / watch 0.5 s)")
os.makedirs(os.path.dirname(tui.CONFIG_FILE), exist_ok=True)
with open(tui.CONFIG_FILE, "w") as f:
    json.dump({"flush_seconds": 0.01, "watch_seconds": 99, "junk": "x"}, f)
cfg2 = tui.read_app_config()
check(cfg2["flush_seconds"] == 0.1 and cfg2["watch_seconds"] == 30.0,
      "config values clamped into safe limits (0.1-30 s)")
os.remove(tui.CONFIG_FILE)

r = subprocess.run(["bash", CLI, "config", "flush=0.3", "watch=0.4", "garbage"],
                   env=env_for_sub(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                   text=True, timeout=15)
cfg_file = os.path.join(HOME, ".config", "keycounter", "config.json")
check(r.returncode == 0 and "ignoring" in r.stdout, "CLI config tolerates junk args")
d_cfg = json.load(open(cfg_file))
check(d_cfg == {"flush_seconds": 0.3, "watch_seconds": 0.4}, "CLI config writes merged JSON")
r = subprocess.run(["bash", CLI, "config"], env=env_for_sub(),
                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=15)
check("flush_seconds = 0.3" in r.stdout and "watch_seconds = 0.4" in r.stdout,
      "CLI config prints effective values")
os.remove(cfg_file)

# ---------------------------------------------------------------- probe smoke
r = subprocess.run([sys.executable, os.path.join(REPO, "src", "probe.py"), "0.1"],
                   env=env_for_sub(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                   text=True, timeout=30)
check(r.returncode in (0, 2) and ("No readable" in r.stdout or "Probing" in r.stdout),
      "probe.py degrades gracefully without readable /dev/input")

# probe.keyname must survive evdev>=2 tuple aliases (KEY_MUTE etc.) — m00796 crash.
# Assert BEHAVIOR, not one evdev version's preferred alias name: Debian's
# python3-evdev 1.x says "KEY_MUTE", evdev>=2.0 says ("KEY_MIN_INTERESTING","KEY_MUTE").
sys.path.insert(0, os.path.join(REPO, "src"))
import probe  # noqa: E402
import daemon  # noqa: E402
check(probe.first_name(("KEY_MIN_INTERESTING", "KEY_MUTE")) == "KEY_MIN_INTERESTING"
      and probe.first_name(["KEY_MIN_INTERESTING", "KEY_MUTE"]) == "KEY_MIN_INTERESTING"
      and probe.first_name("KEY_MUTE") == "KEY_MUTE"
      and probe.first_name([]) is None,
      "probe.first_name collapses evdev tuple AND list aliases (version-independent)")
k113 = probe.keyname(113)
check(isinstance(k113, str) and k113.startswith(("KEY_", "code_"))
      and probe.keyname(1) == "KEY_ESC"
      and probe.keyname(999999) == "code_999999",
      "probe.keyname returns a single string on any evdev version")
# None-valued codes (stored by some evdev versions) must fall back to code_NNN
probe.ecodes.keys[999997] = None
try:
    _none_ok = probe.keyname(999997) == "code_999997"
finally:
    del probe.ecodes.keys[999997]
check(_none_ok, "probe.keyname maps None-valued codes to code_NNN")
# daemon.press_name must unwrap BOTH alias shapes (evdev 1.x list, 2.x tuple)
_FAKE = 999998
daemon.ecodes.KEY[_FAKE] = ("KEY_FAKE_ONE", "KEY_FAKE_TWO")
try:
    _fake_ok = daemon.press_name(_FAKE) == "KEY_FAKE_ONE"
finally:
    del daemon.ecodes.KEY[_FAKE]
check(_fake_ok and daemon.press_name(1) == "KEY_ESC"
      and daemon.press_name(999999) is None,
      "daemon.press_name unwraps list AND tuple aliases (evdev 1.x/2.x)")
sys.path.pop(0)

# ---------------------------------------------------------------- GUI smoke
import py_compile  # noqa: E402
py_compile.compile(os.path.join(REPO, "src", "gui.py"), doraise=True)
check(True, "gui.py compiles")
try:
    import PySide6  # noqa: F401
    have_pyside = True
except ImportError:
    have_pyside = False
if have_pyside:
    # Fixture store so the smoke test asserts against known counts instead of
    # whatever lifetime data happens to live in the developer's home.
    _gdir = tempfile.mkdtemp()
    os.makedirs(os.path.join(_gdir, "keycounter"))
    with open(os.path.join(_gdir, "keycounter", "stats.json"), "w", encoding="utf-8") as _gf:
        json.dump({"keys": {"KEY_SPACE": 10, "KEY_A": 5, "KEY_Z": 2},
                   "created_at": None, "buttons": {}, "wheel": {}, "travel_px": 0}, _gf)
    # Multi-line program: a single-line -c body with a `for` in the middle of a
    # semicolon chain is a SyntaxError, and the traceback echoes the source
    # line (including print('GUI-OK')), which made the old check pass falsely.
    gui_code = "\n".join([
        "import sys; sys.path.insert(0, sys.argv[1]);",
        "import gui;",
        "from PySide6.QtWidgets import QApplication;",
        "from PySide6.QtGui import QFont, QFontMetrics;",
        "app = QApplication([]);",
        "font_for = lambda s: QFont('DejaVu Sans Mono', s, QFont.Weight.Bold);",
        "for v in (22194, 10530, 9923, 11152, 123456, 1300000, 452, 58, 1046):",
        "    t, f = gui.count_label(v, 22, font_for);",
        "    assert QFontMetrics(f).horizontalAdvance(t) <= 22, ('clip!', v, t);",
        "win = gui.Window();",
        "assert win.panel.counts.get('KEY_SPACE') == 10, 'panel missing fixture counts';",
        "assert 'Mouse' in win.mouse_lbl.text() or 'no mouse data' in win.mouse_lbl.text();",
        "assert (gui.compact_count(1000) == '1k' and gui.compact_count(6452) == '6.5k'",
        "        and gui.compact_count(22194) == '22.2k' and gui.compact_count(22194, False) == '22k'",
        "        and gui.compact_count(9923) == '9.9k' and gui.compact_count(999) == '999'",
        "        and gui.compact_count(1300000) == '1.3M' and gui.compact_count(2000000) == '2M');",
        "assert gui.count_label(10530, 22, font_for)[0] in ('10.5k', '10k');",
        "print('GUI-OK')",
    ])
    e_gui = env_for_sub()
    e_gui["QT_QPA_PLATFORM"] = "offscreen"
    e_gui["XDG_DATA_HOME"] = _gdir
    r = subprocess.run([sys.executable, "-c", gui_code, os.path.join(REPO, "src")],
                       env=e_gui, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                       text=True, timeout=60)
    check(r.returncode == 0 and "GUI-OK" in r.stdout,
          f"PySide6 GUI instantiates offscreen against fixture store ({r.stdout.strip()[-200:]})")
else:
    print("  skip  PySide6 GUI runtime check (PySide6 not installed)")

# ---------------------------------------------------------------- press flash (v0.3.5)
import selectors as _selectors
import socket as _socket

_bdir = tempfile.mkdtemp()
_bpath = os.path.join(_bdir, "press.sock")
_sel = _selectors.DefaultSelector()
_bc = daemon.PressBroadcaster(_bpath)
_bc.start(_sel)
check(_bc.sock is not None and os.path.exists(_bpath),
      "PressBroadcaster binds a unix socket")
_c = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
_c.connect(_bpath)
_bc.accept_pending()
check(len(_bc.clients) == 1, "PressBroadcaster accepts a connected client")
_bc.broadcast("KEY_A")
check(_c.recv(64) == b"KEY_A\n", "broadcast delivers 'KEY_A\\n' to the client")
_c.close()
for _n in ("KEY_B", "KEY_C", "KEY_D"):
    _bc.broadcast(_n)  # send to a closed peer errors; client must be dropped
check(not _bc.clients, "dead client dropped on send error (daemon never crashes)")
# Regression (v0.3.5 reconnect bug): after a client EOFs or is dropped, its
# fd gets reused by the next connection. A stale epoll entry used to make
# register() raise KeyError, silently killing the fresh client — the GUI
# flash died after every GUI close until the daemon was restarted.
for _key, _ in _sel.select(1.0):
    _bc.handle_key(_key)  # drain any pending EOF event for the closed client
_c3 = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
_c3.connect(_bpath)
_bc.accept_pending()
check(len(_bc.clients) == 1, "reconnect after client close is accepted (no stale fd)")
_bc.broadcast("KEY_Z")
check(_c3.recv(64) == b"KEY_Z\n", "reconnected client receives broadcasts")
_c3.close()
_bc.close()
check(not os.path.exists(_bpath), "PressBroadcaster.close() unlinks the socket")
_bc2 = daemon.PressBroadcaster(os.path.join(_bdir, "p2.sock"))
_bc2.start(_sel)
_bc2.broadcast("KEY_Q")  # zero clients: no-op, must not raise
_bc2.close()
_sel.close()

if have_pyside:
    _ft_code = (
        "import sys; sys.path.insert(0, sys.argv[1]);"
        "import gui;"
        "from PySide6.QtWidgets import QApplication;"
        "app = QApplication([]);"
        "ft = gui.FlashTracker(flash_s=0.1);"
        "t0 = 1000.0;"
        "ft.press('KEY_A', now=t0);"
        "assert list(ft.active(now=t0 + 0.05)) == ['KEY_A'];"
        "assert ft.active(now=t0 + 0.2) == {}, 'flash pruned after window';"
        "win = gui.Window();"
        "assert win.panel.flash is win.flash, 'panel wired to tracker';"
        "win.flash.press('KEY_A');"
        "assert win.flash_timer is not None;"
        "print('FLASH-OK')")
    r = subprocess.run([sys.executable, "-c", _ft_code, os.path.join(REPO, "src")],
                       env=e_gui, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                       text=True, timeout=60)
    check(r.returncode == 0 and "FLASH-OK" in r.stdout,
          f"FlashTracker windows/prunes and Window wires the panel ({r.stdout.strip()[-200:]})")
else:
    print("  skip  FlashTracker runtime check (PySide6 not installed)")

# ---------------------------------------------------------------- TUI watch (v0.3.5)
import contextlib as _contextlib
import io as _io
import time as _time
import importlib.util as _ilu

_spec = _ilu.spec_from_file_location("tui_mod", os.path.join(REPO, "src", "tui.py"))
tui = _ilu.module_from_spec(_spec)
_spec.loader.exec_module(tui)

_buf = _io.StringIO()
with _contextlib.redirect_stdout(_buf):
    tui.render(flash_codes={"KEY_A"})
check(tui.FLASH_HI in _buf.getvalue(), "TUI render highlights the flashed keycap")
_buf = _io.StringIO()
with _contextlib.redirect_stdout(_buf):
    tui.render()
check(tui.FLASH_HI not in _buf.getvalue(), "TUI plain render carries no highlight")

# End-to-end: watch mode must redraw on a store change (tmp+rename, like the
# daemon's atomic flush) without waiting for the poll tick. The fixture config
# sets watch_seconds=30 so ONLY inotify can explain a fast update.
_wdir = tempfile.mkdtemp()
os.makedirs(os.path.join(_wdir, "keycounter"))
_store = os.path.join(_wdir, "keycounter", "stats.json")
with open(_store, "w", encoding="utf-8") as _wf:
    json.dump({"keys": {"KEY_SPACE": 10}, "created_at": None,
               "buttons": {}, "wheel": {}, "travel_px": 0}, _wf)
_cdir = tempfile.mkdtemp()
os.makedirs(os.path.join(_cdir, "keycounter"))
with open(os.path.join(_cdir, "keycounter", "config.json"), "w", encoding="utf-8") as _cf:
    json.dump({"watch_seconds": 30, "flush_seconds": 0.5}, _cf)
_rdir = tempfile.mkdtemp()  # no press socket here: exercises the fallback path
_e = env_for_sub()
_e.update({"XDG_DATA_HOME": _wdir, "XDG_CONFIG_HOME": _cdir, "XDG_RUNTIME_DIR": _rdir,
           "COLUMNS": "200", "LINES": "50"})
_proc = subprocess.Popen([sys.executable, os.path.join(REPO, "src", "tui.py"), "--watch"],
                         env=_e, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
_time.sleep(0.4)  # let the watch loop register inotify and do its first render
_found_store = False
_tmp = _store + ".tmp"
with open(_tmp, "w", encoding="utf-8") as _tf:
    json.dump({"keys": {"KEY_SPACE": 4242}, "created_at": None,
               "buttons": {}, "wheel": {}, "travel_px": 0}, _tf)
os.replace(_tmp, _store)
_deadline = _time.time() + 8
while _time.time() < _deadline:
    _line = _proc.stdout.readline()
    if not _line:
        break
    if "4242" in _line:
        _found_store = True
        break
_proc.kill()
_proc.wait(timeout=5)
check(_found_store, "TUI watch redraws on store change via inotify (poll tick not needed)"
      + ("" if _found_store else f" [stderr: {_proc.stderr.read()[-300:]}]"))

# End-to-end: a press notification on the press socket lights the cap up.
_pdir = tempfile.mkdtemp()
_srv = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
_srv.bind(os.path.join(_pdir, "keycounter_press.sock"))
_srv.listen(1)
_srv.settimeout(8)
_e2 = dict(_e)
_e2["XDG_RUNTIME_DIR"] = _pdir
_p2 = subprocess.Popen([sys.executable, os.path.join(REPO, "src", "tui.py"), "--watch"],
                       env=_e2, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
_time.sleep(0.4)  # TUI connects to the fake press server at startup
_found_flash = False
try:
    _conn, _ = _srv.accept()
    _time.sleep(0.3)
    _conn.sendall(b"KEY_SPACE\n")
    _deadline = _time.time() + 8
    while _time.time() < _deadline:
        _line = _p2.stdout.readline()
        if not _line:
            break
        if tui.FLASH_HI in _line:
            _found_flash = True
            break
    _conn.close()
except OSError:
    pass
_p2.kill()
_p2.wait(timeout=5)
_srv.close()
check(_found_flash, "TUI watch flashes the pressed cap from the press socket"
      + ("" if _found_flash else f" [stderr: {_p2.stderr.read()[-300:]}]"))

# ---------------------------------------------------------------- doctor smoke
r = subprocess.run([sys.executable, os.path.join(REPO, "src", "doctor.py")],
                   env=env_for_sub(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                   text=True, timeout=20)
check("no /dev/input/event* nodes visible" in r.stdout and r.returncode == 1,
      "doctor reports missing device nodes (expected in container) and exits 1")

print(f"\nALL TESTS PASSED ({PASS} checks)")
