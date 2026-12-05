# keycounter

Lifetime keystroke **and mouse** statistics for Arch Linux / Wayland (Sway).
Wayland isolates client input, so a small daemon reads the kernel `evdev` nodes
(`/dev/input/event*`) directly and keeps **lifetime totals** in persistent XDG storage.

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

- Arch Linux, Python ≥ 3.11 with `python-evdev` (`sudo pacman -S python-evdev`)
- Your user in the `input` group (`sudo usermod -aG input "$USER"`) **plus a full
  logout/login afterwards** — group membership only becomes active in new login
  sessions, and the `systemd --user` daemon inherits the groups of the user manager.
- Optional GUI: `python-pyside6` (`sudo pacman -S python-pyside6`, or `pip install PySide6`).

## Install / update

```bash
bash install.sh          # copies files, enables + restarts the service, migrates old data
keycounter doctor        # verify everything end-to-end
keycounter watch         # live TUI
```

## Commands

`keycounter {start|stop|restart|status|doctor|show|watch|reset --confirm-wipe}`

Lifetime data is never erased without `--confirm-wipe`, and a timestamped backup
is written even then.

## Data & safety

- Store: `~/.local/share/keycounter/stats.json` — atomic writes
  (tmp → `fsync` → `os.replace` → dir `fsync`), buffered flush every ≤3 s,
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
