# keycounter

![Platform](https://img.shields.io/badge/platform-Linux%20(arch%20%C2%B7%20debian%20tested%20in%20CI)-fcc731?logo=linux&logoColor=black)
![Input backend](https://img.shields.io/badge/input-evdev%20%2Fdev%2Finput-4a86c8?logo=linux&logoColor=white)
![Display](https://img.shields.io/badge/display-AZERTY%20ISO--105-6f42c1)
![Python](https://img.shields.io/badge/python-3.9%2B-blue?logo=python&logoColor=white)
![CI](https://img.shields.io/github/actions/workflow/status/mot-prog/keycounter/ci.yml?branch=main&label=tests)
![Release](https://img.shields.io/github/v/tag/mot-prog/keycounter?label=release&sort=semver)
![Stars](https://img.shields.io/github/stars/mot-prog/keycounter?style=social)
![License](https://img.shields.io/badge/license-MIT-green)
![Keystrokes stored](https://img.shields.io/badge/keystrokes%20stored-individual%20key%20totals-red)

Lifetime keystroke **and mouse** statistics for Arch Linux / Wayland (Sway).
Wayland isolates client input, so a small daemon reads the kernel `evdev` nodes
(`/dev/input/event*`) directly and keeps **lifetime totals** in persistent XDG storage.

It counts **how often each key is pressed** (and mouse buttons, wheel and travel
distance) — never which characters you typed, never the focused window, never a
key sequence. The store is a plain JSON file you own; there is no network I/O.
Keycap labels are AZERTY (the ISO-105 matrix names them, so QWERTY users still
get every key counted — only the printed letters differ).

```
src/daemon.py      keycounterd — evdev reader + durable JSON store (systemd --user)
src/tui.py         AZERTY 100% (ISO-105) heatmap in the terminal (+ mouse panel)
src/gui.py         optional PySide6 GUI: graphical heatmap, auto-refresh
src/doctor.py      one-shot diagnostics (permissions, devices, service, data file)
src/keycounter.sh  controller CLI  → installed as ~/.local/bin/keycounter
keycounter.service systemd --user unit
keycounter.desktop optional app-menu launcher (installed when PySide6 is present)
install.sh         deploy + migrate + cleanup (idempotent)
tests/             offline tests (no /dev/input needed)
```

## Requirements

Works on **any Linux with systemd** — developed on Arch, also tested in CI on
Debian. Only the package names change:

| Distro | evdev | PySide6 (optional GUI) |
|---|---|---|
| Arch | `sudo pacman -S python-evdev` | `python-pyside6` |
| Debian / Ubuntu | `sudo apt-get install python3-evdev` | `python3-pyside6` (bookworm+) |
| Fedora | `sudo dnf install python3-evdev` | `python3-pyside6` |
| openSUSE | `sudo zypper install python3-evdev` | `python3-pyside6` |
| any (fallback) | `pip install --user evdev PySide6` | |

- Python ≥ 3.9 (CI tests 3.9 → 3.13 and rolling Arch/Debian).
- Your user in the `input` group (`sudo usermod -aG input "$USER"`) **plus a full
  logout/login afterwards** — group membership only becomes active in new login
  sessions, and the `systemd --user` daemon inherits the groups of the user manager.
  The `input` group exists on all systemd distros; it's created by udev.
- **Non-systemd** (Alpine/OpenRC, GUI-void, sysvinit): everything still works —
  skip the unit and run the daemon yourself:
  `python3 ~/.local/share/keycounter/daemon.py &` (e.g. from your display manager's
  autostart or an OpenRC script). `keycounter show/watch/probe/gui` don't care how
  the daemon was started; only `start/stop/restart/status` are systemctl wrappers.

## Install / update

```bash
bash install.sh          # copies files, enables + restarts the service, migrates old data
keycounter doctor        # verify everything end-to-end
keycounter watch         # live TUI (event-driven: redraws on change, see Latency)
```

If `keycounter` is "command not found", open a **new** terminal (install.sh adds
`~/.local/bin` to PATH in your shell rc; older sessions don't see it).

## Commands

`keycounter {start|stop|restart|status|doctor|show|gui|watch|probe [sec]|config [key=value ...]|reset --confirm-wipe}`

Lifetime data is never erased without `--confirm-wipe`, and a timestamped backup
is written even then.

## Latency (press → displayed)

Two knobs, tuned live — no code changes, and **RAM usage is identical at every
setting** (the counter is a fixed-size dictionary; only the disk-flush frequency
changes, at most ~10 writes/s at the fastest setting).

Since v0.3.5 the `watch` TUI is **event-driven**, so its own polling no longer
adds to the chain: an inotify watch redraws the screen within milliseconds of
the daemon's atomic flush, and a pressed keycap lights up immediately (press
socket, below). Remaining press→count latency is just the flush cadence
(worst case `flush_seconds`, average half of it); press→*which key* feedback is
instant. Idle cost is lower than polling: a blocking select (0% CPU) and full
redraws only when something actually changed. When inotify or the press socket
is unavailable, `watch` falls back to plain `watch_seconds` polling.

- `flush_seconds` (default **0.5**, range 0.1–30): how often the daemon writes
  the store to disk. Lower = fresher `show`/`watch`/GUI, more fsyncs.
- `watch_seconds` (default **0.5**, range 0.2–30): refresh period of the GUI;
  for `watch` it is only a safety-net tick (config is re-read live at every
  tick). `keycounter show` is always direct-from-disk (no refresh lag).

```bash
keycounter config                    # show effective values
keycounter config flush=0.1 watch=0.2   # snappiest; daemon reloads within ~1 s
keycounter config flush_seconds=2 watch_seconds=1
```

Config file: `~/.config/keycounter/config.json` (created on first `config` write).

## Press flash (GUI and TUI watch)

While the GUI window is open, every counted key press pulses its keycap with a
white ring that fades over ~250 ms, so you can see exactly which key fired in
real time (the daemon pushes press names live over a unix socket at
`$XDG_RUNTIME_DIR/keycounter_press.sock`; the GUI reconnects automatically if
the daemon restarts).

`keycounter watch` does the same in the terminal: the pressed cap renders in
bold white for ~250 ms while the counters refresh on the daemon's flush (see
Latency). No daemon-side toggle: both clients are inert whenever they are not
running.

Cost is negligible by design: with the GUI **closed** the daemon does a single
empty-dict check per press; with it **open** it adds one non-blocking socket
send per counted press (microseconds) and the GUI repaints at most 20 fps,
only while a flash is alive. A broken or slow client is dropped, never fatal.
No toggle needed — it is inert whenever no GUI is connected.

## Fn key not counted?

Most laptop embedded controllers (and many desktop keyboards) **swallow Fn inside
firmware** — no kernel event ever exists, so no counter can see it. Prove it in
your session:

```bash
keycounter probe 20      # prints every key event for 20 s; press Fn repeatedly
```

If nothing prints while you mash Fn but letters appear for other keys, it is the
firmware — the TUI then shows `Fn —` with a hardware note. If a code DOES appear
(some boards emit KEY_FN 0x1d0 or a consumer code), it is counted automatically.

## Data & safety

- Store: `~/.local/share/keycounter/stats.json` — atomic writes
  (tmp → `fsync` → `os.replace` → dir `fsync`), buffered flush every ≤0.5 s by
  default (tunable via `keycounter config`, see Latency),
  final flush on `SIGTERM`/`SIGINT`, daily `stats.json.bak` backup, corrupt-file
  quarantine + fallback to the backup.
- First start migrates the old volatile `$XDG_RUNTIME_DIR/keycounter_session.json`
  into the store and keeps it as `*.migrated` (install.sh removes it only after
  the migration is verified).
- `created_at` is fixed at first initialization. For migrated legacy data the
  date is best-effort (the volatile file is recreated every boot; filesystem
  birth time is used when available), so it can be slightly conservative.

## Notes

- Every EV_KEY-capable device is tracked (laptops split the main matrix,
  media/Fn keys and consumer keys across several event nodes). `KEY_FN` (0x1d0)
  is counted when the firmware exposes it; most ECs swallow Fn before the kernel,
  so the TUI shows a firmware hint instead of an alarming 0.
- Mouse: EV_KEY buttons (BTN_LEFT/RIGHT/MIDDLE/SIDE/EXTRA — extra buttons show as
  side 210/180 style pairs), EV_REL wheel counters (REL_WHEEL + high-res
  HIRES/WHEEL_HW + horizontal) and an EV_REL **odometer** summing raw movement
  vectors. Only totals are stored — no positions, no per-move trace. Travel is
  device-dependent (counts × resolution): the shown km figure assumes 96 dpi and
  is labeled an estimate. Touchpads are ignored (their relative motion would
  distort the odometer).
- Autorepeat (`value == 2`) is not double-counted; hot-plugged devices attach/detach
  without restarting the daemon; a single-instance lock prevents double counting.
