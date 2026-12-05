# PROGRESS — keycounter takeover (2026-12-05)

## Environment facts discovered

- This agent session runs **inside a container** (`systemd-detect-virt` → `container-other`):
  minimal `/dev`, **no `/dev/input`**, no user systemd bus (`Failed to connect to user scope bus`).
  `$HOME` and `/run/user/1000` are shared with the host, so files can be read/deployed
  from here, but the service must be (re)started **from a host terminal**.
- The host daemon **was running and counting** during the audit:
  `$XDG_RUNTIME_DIR/keycounter_session.json` grew live (104 keys / 1,636 presses, mtime advancing).
- Root cause of the original "counts stayed at 0": classic group-reload timing.
  `/etc/group` shows `input:x:992:brltty,mot-prog` (membership configured), but the
  process predating the re-login did not carry the group. After the re-login cycle it
  works — counts are flowing now. A secondary latent bug: the old daemon only tracked
  nodes containing `KEY_A`, so split capability nodes (media/Fn keys) were never monitored.

## Tasks 1–3 (core) — IMPLEMENTED + offline-tested (25 checks pass)

### Task 1 — audit & tracking fixes (`src/daemon.py` rewrite)
- Tracks **every EV_KEY-capable device** (was: `KEY_A in caps` only) → captures split
  laptop nodes, media/Fn nodes, external keyboards.
- Hotplug: 1 s rescan + safe `drop_device()` (unregister/close/pop) on read errors; loop never crashes.
- Autorepeat (`value == 2`) excluded; unknown/non-KEY codes ignored.
- Single-instance `flock` (`$XDG_RUNTIME_DIR/keycounterd.lock`) prevents double counting.
- Startup log lists tracked devices + uid/groups; permission denial logged once per path with fix hint.
- `pyudev` failure falls back to globbing `/dev/input/event*`.
- New `keycounter doctor` (`src/doctor.py`): python/evdev, input-group configured-vs-active,
  every device node (openable? eligible? KEY_FN present?), service state, stats file
  freshness/created_at/totals, legacy file presence.
- Cleanup: `install.sh` removes `~/.local/bin/keycounter.py` and the volatile session file
  **only after** migration to the persistent store is verified.

### Task 2 — AZERTY Fn keycap (`src/tui.py`)
- Bottom row is now `Ctrl | Super | Alt | Space | AltGr | Fn | Menu | Ctrl`
  (right `KEY_RIGHTMETA` keycap replaced by `KEY_FN`, code 0x1d0).
- Daemon counts `KEY_FN` / `KEY_FN_*` whenever firmware exposes them.
- When `KEY_FN == 0`, a dim note explains EC/firmware swallowing (no misleading alarm).

### Task 3 — persistent lifetime storage
- Store: `~/.local/share/keycounter/stats.json`, schema
  `{"version":1,"app_version":"0.2.0","created_at":ISO8601,"keys":{...}}` (immutable `created_at`).
- Atomic durability: tmp → `fsync` → `os.replace` → dir `fsync`; buffered flush ≤ 3 s;
  final flush on `SIGTERM`/`SIGINT` (systemd stop is clean).
- Daily rotating `stats.json.bak`; corrupt store quarantined to `stats.json.corrupt-*` with
  fallback to the backup.
- Migration: legacy `$XDG_RUNTIME_DIR/keycounter_session.json` merged on first start and
  renamed to `*.migrated` (never silently deleted; restart can't double-count).
  `created_at` for migrated data = earliest available file timestamp (birth time where
  statx provides it, else ctime/mtime — deliberately conservative).
- `keycounter reset` refuses without `--confirm-wipe` and writes a
  `stats.json.pre-wipe-<ts>` backup even then; `created_at` preserved.
- "Tracking since YYYY-MM-DD • N days" in the header **and** engraved on the keyboard's
  bottom bezel (`╰─── ... ───╯` footer).

## How to activate on the host (from a desktop terminal)

```bash
bash ~/Documents/dsh_default/keyboard_memory_script/install.sh
keycounter doctor
keycounter watch
```

The old running daemon keeps counting until then; install restarts the service, which
performs the migration. Expected after install: `stats.json` exists with the old session
totals, `keycounter_session.json` gone (renamed then cleaned), doctor all green.

## Open objectives (pending user decision)

- **Bonus A — mouse tracking**: EV_REL/BTN_* devices, click + wheel + optional odometer,
  ASCII mouse widget in TUI. Not started.
- **Bonus B — GitHub repo + native GUI**: pyproject/LICENSE/PKGBUILD packaging and a
  GTK4/libadwaita or PySide6 heatmap app. Not started.

## Test evidence

- `python3 tests/test_keycounter.py` → 25 checks: migration correctness, no double-count
  on restart, created_at handling, single-instance lock, SIGTERM shutdown, daily backup,
  KEY_FN mapping, TUI Fn keycap + bezel + firmware note, guarded reset, doctor smoke.
- Rendered sample TUI verified visually (Fn keycap position, bezel stamp, AZERTY labels).
