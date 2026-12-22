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

## Bonus A — mouse tracking — IMPLEMENTED (v0.3.0)

- Daemon counts (lifetime totals, per code): EV_KEY `BTN_LEFT/RIGHT/MIDDLE/SIDE/EXTRA`;
  EV_REL wheel from `REL_WHEEL(_HW)` + `REL_HWHEEL(_HW)` (high-res merged);
  travel = **odometer** summing raw `hypot(dx,dy)` per EV_REL event.
- Store schema **v2** adds `buttons`, `wheel{up,down,left,right}`, `travel_px`;
  `normalize_state()` upgrades v1 dicts (daemon restart picks it up automatically).
- Only device kinds `kbd`/`mouse` attach (name heuristics; touchpads ignored so their
  motion doesn't pollute the odometer).
- TUI gained the `Mouse` boxed panel next to the nav block: clicks (L/R/M/S1/S2, heat
  colors), scroll (▲▼◀▶), travel line `≈ N Mpx ≈ human @96dpi (odometer estimate)`.
  Hidden entirely when no mouse data.
- `keycounter reset --confirm-wipe` clears mouse keys too; created_at kept.

## Bonus B — GitHub repo + PySide6 GUI — IMPLEMENTED

- `src/gui.py`: PySide6 (Qt6) window — header line, graphical AZERTY heatmap
  (QPainter, same heat bands as TUI, counts on hot keys), one-line mouse summary,
  5 s auto-reload, 10 % DPI bump on HiDPI. `keycounter gui`; ImportError prints
  install hint. `keycounter.desktop` launcher installed by install.sh when PySide6
  present (`pacman -S python-pyside6`).
- Packaging: MIT `LICENSE`, `.gitignore` (never commits stats.json), git repo
  initialized on `main` with full initial commit. **GitHub remote not created** —
  push instructions are in the final report; user must create the GitHub repo.
- Visual QA: offscreen render with realistic fixture (screenshot `gui_preview.png`,
  gitignored) — layout, AZERTY labels, heat bands, mouse line all correct.

## How to activate on the host (from a desktop terminal)

```bash
bash ~/Documents/dsh_default/keyboard_memory_script/install.sh
keycounter doctor
keycounter watch
```

The old running daemon keeps counting until then; install restarts the service, which
performs the migration. Expected after install: `stats.json` exists with the old session
totals, `keycounter_session.json` gone (renamed then cleaned), doctor all green.

## Open objectives (remaining)

- **Fn verdict** (user): `keycounter probe 30` + mash Fn. Nothing printed ⇒
  firmware swallow (expected on most boards); a code printed ⇒ counted live.
- After deploying v0.3.3 files (probe/daemon/doctor copied on host): run
  `keycounter restart` at your convenience to activate the daemon alias-crash
  fix (low urgency — the unit auto-restarts on failure, no data lost).
- Optional (user, web UI): repo **About** text + topics; GitHub Release from tag `v0.3.3`.

## v0.3.1 — latency config, probe tool, PATH + exec bits (2026-12-05 evening)

User reported (m00644): works on host (3 865 presses migrated, mouse counting
live), Fn next to AltGr never counted, wants lower press→display latency with a
selectable setting if it costs RAM, `keycounter` not found in terminal, asks how
to keep install.sh executable in git (answer: git tracks the mode bit itself —
`git update-index --chmod=+x` / commit 100755; gitignore excludes files, it is
the wrong tool here).

- Latency: no RAM cost at any setting (fixed dict). `flush_seconds` (0.1–30,
  default 0.5) daemon disk cadence, hot-reloaded via config-file mtime check;
  `watch_seconds` (0.2–30, default 0.5) watch/GUI refresh (re-read each tick).
  `tui.read_app_config()` + `~/.config/keycounter/config.json`; CLI
  `keycounter config [flush=…|flush_seconds=… …]`; `keycounter watch` is now
  `tui --watch` (single render loop, no `clear`-sleep-1 shell loop).
- `src/probe.py`: prints raw EV_KEY lines from all readable event nodes for N s
  — empirical Fn/firmware test; graceful message + exit 2 when nodes unreadable.
- Fixes: daemon `DB_VERSION` was still 1 while writing v2 fields (live store
  shows `version: 1` — restart re-stamps to 2); CLI never shifted argv so new
  subcommands needed `${@:2}`/`${2:-20}` (reset already uses `${2:-}`).
- Host-side applied: PATH `~/.local/bin` appended to `.zshrc` + `.bashrc`
  (backups `*.bak.keycounter`); v0.3.1 files copied into `~/.local/share/keycounter`
  + `~/.local/bin/keycounter` (checksums verified); exec bits set on all scripts
  (commit records 100755 in git).
- Tests: 47 checks green (config defaults/clamp/CLI round-trip, probe smoke,
  store version 2). `install.sh` now deploys `src/probe.py`.

## v0.3.2 — probe crash fix (evdev 2.0 tuple aliases)

User hit `AttributeError: 'tuple' object has no attribute 'startswith'` on Arch
(evdev 2.0.2 maps aliased codes like 113 to tuples). `probe.keyname` now
collapses tuples. Details folded in earlier blocks (m00796 crash).

## v0.3.3 — Debian/other-distro compatibility + alias-hardening (2026-12-06)

User asked (m00920): compatible with Debian/other distros? — adapt README, or
make it possible **without impacting my local config**. Verdict: code is
distro-agnostic (Linux + python-evdev + systemd user unit); only *hints* were
Arch-only. README Requirements table (pacman/apt/dnf/zypper/pip), install.sh
PKG detection, doctor pkg_hint, non-systemd fallback note. "Python ≥ 3.11"
corrected to ≥ 3.9 (CI proves it).

- New CI job `debian` (container `debian:trixie`, apt `python3-evdev` 1.x).
  Debug saga (container jobs anonymize logs): 3 distro-specific traps fixed —
  (1) Debian git only *Recommends* ca-certificates → `--no-install-recommends`
  left an empty CA store → all TLS failed ("found 0 certificates in
  /etc/ssl/certs"); (2) an accidental edit deleted the checkout step (empty
  workspace); (3) **evdev alias formats differ**: Debian evdev 1.x uses LIST
  aliases, Arch/pip evdev ≥ 2.0 uses TUPLES, and some versions store `None`
  for unassigned codes (`.get(code, default)` never fires because the key
  exists). `probe.first_name` collapses list|tuple→first; `keyname` falls back
  to `code_N` on None/empty; assertions pin BEHAVIOR, never one version's name.
- Latent daemon crash found while auditing: `daemon.press_name` unwrapped lists
  only — a tuple alias (e.g. Mute/113 on evdev 2.x) would `AttributeError` the
  live daemon. Now handles list+tuple+empty. (Your Arch daemon was one keypress
  from dying; systemd would have restarted it — no data loss, but fix is in.)
- CI final: **5/5 green** — matrix 3.9/3.12/3.13 (ubuntu-24.04; 26.04 dropped
  3.9), arch:latest, debian:trixie. Tag `v0.3.3` (force-moved to final state;
  no GitHub Release existed to update).
- Debug channel tricks when container logs are anonymous: `::error title=X::`
  annotations (base64 the payload) and public `check-runs/{id}/annotations`;
  commit-comment POST reported success but never appeared — don't use it.

## v0.3.4 — GUI count labels: no clipping + k/M shorthand (2026-12-22)

User reported (m01157): GUI colors match usage but printed per-key numbers
look wrong; later diagnosed it himself (m01230): "text is just too big to be
displayed on a tiny key, so 1000 appears 000" and asked for k/M shorthand.

- Root cause: `_paint_block` drew `f"{count:,}"` at 8 pt bold right-aligned in
  a ~22 px box (1U cap); Qt clips the LEFT of an overflowing right-aligned
  label, so 10 530 showed as a fragment ("…530") while the cap fill (heat of
  the true count) stayed correct — colors right, numbers wrong. TUI was never
  affected (fmt_count compacts to cell width); GUI never got that treatment.
- Fix (src/gui.py): `count_label(count, avail_px, font_for)` tries exact comma
  form shrunk 8→7→6 pt, then `compact_count` with one decimal (`6.5k`,
  `1.3M`, `.0` stripped → `1k`, `24k`), then integer k/M; NEVER clips.
  `compact_count`/`_count_unit` per user rule: ≥1 000 → k, ≥1 000 000 → M.
- Tests: subprocess asserts every label fits avail for live-store magnitudes
  (22194…1300000) + shorthand values; suite 51 checks green.
- Offscreen 4x crop verified: 1U caps show `8k`/`6.2k`/`13k`, wide caps keep
  exact `5,795`/`13,049`; <1000 always exact.
- Deployed gui/tui/daemon 0.3.4 to ~/.local/share/keycounter (cmp verified);
  user must REOPEN the GUI window (display-only change, daemon untouched).

## v0.3.5 — GUI press-flash feedback (2026-12-22)

User asked (m01277): a mode where each keypress pulses the pressed cap while
the GUI is open, IF it does not significantly raise RAM/CPU; verify, then push.
Verdict: cheap by design → implemented.

- daemon.py `PressBroadcaster`: unix socket `$XDG_RUNTIME_DIR/keycounter_press.sock`
  (0600), registered in the existing evdev selector; one non-blocking send per
  COUNTED press (value==1, KEY_* only); empty-client check is the only cost
  when no GUI is open; dead/slow clients dropped, never fatal; `close()` on
  shutdown unlinks the socket. Stale socket unlinked at bind (flock guards
  double daemon).
- gui.py: `FlashTracker` (name→monotonic, pruned to 250 ms), `FLASH_S=0.25`,
  `press_socket_path()`; Window connects at startup + retries in `reload()`;
  `QSocketNotifier` on the fd; 50 ms flash timer runs ONLY while flashes alive
  (≤20 fps repaints); `_paint_block` strokes a white rounded ring with alpha
  fading 210→0 over the window. Panel keeps `flash=None` default so bare
  KeyboardPanel({}) (tests) stays safe.
- Init-order bug found by the new test: `reload()` referenced `press_sock`
  before `Window.__init__` created it → wiring moved ABOVE the first reload().
- Test gotcha: QWidget without QApplication aborts (SIGABRT, silent) — the
  flash subprocess must build QApplication([]) first.
- Tests: 57 checks (broadcaster bind/accept/deliver/drop/unlink + zero-client
  no-op; FlashTracker window/prune; Window wires panel). Offscreen preview
  .agent/flash_preview.png verified: Q/W/E/S rings fade with age, A expired.
- NOT pushed yet (user verifies first). Deployed daemon/gui/tui 0.3.5 to
  ~/.local/share/keycounter; host needs `keycounter restart` + GUI reopen.

### v0.3.5 addendum — reconnect fix, honest GUI smoke, event-driven TUI watch

- Reconnect bug (user-verified symptom: flash dead until manual daemon restart
  after closing/reopening the GUI, m01404): `PressBroadcaster.drop()` called
  `selector.unregister(ckey)` with the SelectorKey instead of the file object →
  ValueError swallowed → stale epoll entry kept the closed client's fd → on the
  next accept the reused fd raised KeyError "already registered" → the fresh
  connection was closed. Fix: unregister by file object; except widened to
  (KeyError, ValueError, OSError). Regression test drives a selector loop with
  two sequential clients through EOF + reconnect.
- GUI smoke test was a false positive for its entire life: the subprocess
  program was one physical line (adjacent-string concat, no newlines) →
  SyntaxError at compile → nothing ran, but the echoed traceback source contains
  the literal print('GUI-OK') so `"GUI-OK" in stdout` passed. Now multi-line,
  requires returncode == 0, and runs against a fixture store in a temp
  XDG_DATA_HOME (env_for_sub pops XDG_DATA_HOME, tests/test_keycounter.py:52-57).
- TUI latency (user ask m01427/m01488): chain was press → in-memory (instant)
  → flush ≤ flush_seconds → TUI re-read ≤ watch_seconds: worst ~1 s, average
  ~0.5 s, and zero press→key-which feedback. `watch` is now event-driven:
  inotify (IN_CLOSE_WRITE|IN_MOVED_TO, atomic-rewrite aware) on the store dir
  redraws within ms of the daemon flush; the same press socket flashes the
  pressed cap bold-white for 250 ms (FLASH_HI = "\033[1;97m"); watch_seconds
  demoted to a safety-net tick; idle cost strictly lower than polling (blocking
  select, redraws only on change). inotify via ctypes (no new deps). Falls back
  to plain polling when inotify or the socket is unavailable.
- Tests: 63 checks, incl. two TUI e2e (inotify redraw with a 30 s tick proving
  event-driven; press-flash through a fake socket server). First e2e run raced
  process startup → hardened with a 0.4 s settle sleep + stderr capture.

## Test evidence

- `python3 tests/test_keycounter.py` → 51 checks: migration correctness, no double-count
  on restart, created_at handling, single-instance lock, SIGTERM shutdown, daily backup,
  KEY_FN mapping, mouse buttons/wheel/travel/device_kind/v1-upgrade, TUI Fn keycap +
  bezel + firmware note + mouse panel, guarded reset, latency config (defaults/clamp/CLI),
  probe smoke + evdev alias hardening (tuple/list/None, probe + daemon press_name),
  GUI compile + offscreen instantiation, doctor smoke.
- Rendered sample TUI verified visually (Fn keycap position, bezel stamp, AZERTY labels).
- GUI heatmap verified offscreen (gui_preview.png).
- GitHub Actions run#16: all 5 jobs green (Python 3.9/3.12/3.13, Arch rolling,
  Debian trixie with distro python3-evdev 1.x).
