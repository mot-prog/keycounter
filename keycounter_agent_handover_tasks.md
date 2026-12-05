# Project Specification & Tasks: `keycounter` (Arch Linux / Wayland)

## 1. System & Architecture Context

* **Operating System:** Arch Linux (running Wayland / Sway).
* **Input Layer:** Because Wayland isolates client input, global keystroke and mouse tracking must read directly from Linux kernel `evdev` character device nodes (`/dev/input/event*`) via the `python-evdev` package.
* **User Permissions:** The user has been added to the `input` group (`usermod -aG input "$USER"`). Ensure all permission/group error states are gracefully surfaced if `/dev/input/event*` cannot be opened.
* **Current State:** A prototype daemon, terminal UI (TUI), CLI wrapper, and `systemd --user` service have been deployed, but the user reported that initial counts stayed at `0` (likely due to session group reload timing, device capability filtering, or service path issues).

### Existing File Locations (Absolute Paths)
Use `$HOME` (or `/home/<username>`) to inspect and modify the existing deployment:
1. **Background Daemon:** `~/.local/share/keycounter/daemon.py`
2. **AZERTY TUI Renderer:** `~/.local/share/keycounter/tui.py`
3. **CLI Controller Script:** `~/.local/bin/keycounter`
4. **Systemd User Unit:** `~/.config/systemd/user/keycounter.service`
5. **Legacy Prototype Script (clean up if obsolete):** `~/.local/bin/keycounter.py`
6. **Current Volatile Data Path (to be migrated):** `$XDG_RUNTIME_DIR/keycounter_session.json`

---

## 2. Core Tasks

### Task 1: Audit Existing Code & Fix Tracking Issues
* Inspect all files listed in Section 1 (`~/.local/share/keycounter/daemon.py`, `~/.local/share/keycounter/tui.py`, `~/.local/bin/keycounter`, and `~/.config/systemd/user/keycounter.service`).
* Verify why counts were reading `0`:
  * Check device filtering in `daemon.py` (`ecodes.KEY_A in caps`) to ensure laptops/external keyboards whose `EV_KEY` capabilities are split across multiple `/dev/input/event*` nodes (e.g., main matrix vs. media/Fn keys) are all captured.
  * Ensure hot-plugged USB/Bluetooth devices are seamlessly attached and detached without crashing the `epoll` selector loop.
  * Add clear diagnostics in `keycounter status` or `keycounter doctor` so the user can see which `/dev/input/event*` devices are actively monitored and whether `input` group permissions are active in the running `systemd --user` environment.
  * Remove any leftover temporary files (`$XDG_RUNTIME_DIR/keycounter_session` or `~/.local/bin/keycounter.py`) once migrated.

### Task 2: Adapt Keyboard Layout (`Fn` Key to the Right of `AltGr`)
* Update the 100% ISO-105 French AZERTY layout in `~/.local/share/keycounter/tui.py`.
* On the bottom row, replace the right-hand `Super` key (`KEY_RIGHTMETA`, located immediately to the right of `AltGr` / `KEY_RIGHTALT`) with `Fn`.
* **Technical Note on `Fn` Keys:** On most PC/laptop keyboards, the `Fn` modifier is handled at the embedded controller (EC) firmware level and either emits no `evdev` event or emits `KEY_FN` (`0x1d0`). Map `KEY_FN` to the `Fn` keycap in `tui.py`, and ensure `daemon.py` records `KEY_FN` if the hardware exposes it (while gracefully displaying `0` or a subtle hardware-handled indicator if the firmware intercepts `Fn` before the kernel).

### Task 3: Persistent Lifetime Storage & "Clean App" Polish
* **Never Delete User Data:** Migrate storage out of volatile RAM (`$XDG_RUNTIME_DIR`) into persistent XDG state/data storage: `~/.local/share/keycounter/stats.json` (or SQLite `~/.local/share/keycounter/stats.db`).
* **Data Safety & Durability:**
  * Use atomic writes (`write` to `.tmp` $\rightarrow$ `fsync` $\rightarrow$ `os.replace`) and periodic buffered flushes (e.g., every few seconds or on `SIGTERM`/`SIGINT` shutdown) so sudden power loss never corrupts the JSON/DB file and SSD wear remains minimal.
  * Remove or safeguard `keycounter reset` so lifetime data is **never** accidentally wiped (e.g., require an explicit `--confirm-wipe` flag, or separate `session` vs. `all-time` counters while preserving lifetime totals permanently).
  * Automatically back up `stats.json` (e.g., daily rotating backup `stats.json.bak`).
* **Clever "Tracking Since" Timestamp:**
  * Store an immutable `created_at` ISO-8601 timestamp (and app release/version metadata) inside the persistent data file on first initialization.
  * Display this date cleanly in the TUI/app UI—for example, subtly engraved on the bottom bezel of the ASCII keyboard frame or stamped onto the `Space` bar / `Fn` / header badge (e.g., `Tracking since YYYY-MM-DD • N days`).

---

## 3. Bonus Tasks (App Packaging & Mouse Tracking)

### Bonus A: Mouse Input Tracking
* Extend the `evdev` daemon to also monitor pointer devices (`EV_REL` / `EV_KEY` containing `BTN_LEFT`, `BTN_RIGHT`, `BTN_MIDDLE`, `BTN_SIDE`, `BTN_EXTRA`, and scroll wheel events `REL_WHEEL` / `REL_HWHEEL`).
* Track:
  * Per-button click counts (`BTN_LEFT`, `BTN_RIGHT`, `BTN_MIDDLE`, side buttons).
  * Scroll ticks (up/down/left/right).
  * Optional odometer metric: total cursor travel distance estimated from `REL_X` and `REL_Y` deltas.
* Render a compact ASCII mouse widget next to or below the AZERTY keyboard in `tui.py` (and in the GUI).

### Bonus B: Standalone GitHub Repository & Real GUI App
* Structure the project as a clean, installable GitHub repository (`keycounter`):
  * Proper `pyproject.toml`, `README.md`, `LICENSE`, and `systemd` user service installation script / Arch `PKGBUILD`.
  * Clean separation between the headless background daemon (`keycounterd`) and frontend clients.
* Build a native lightweight GUI application (e.g., Python with **GTK4 / Libadwaita** or **PySide6/Qt6** to fit natively on Arch/Wayland) that reads the persistent stats file in real time and renders:
  * An interactive visual 100% AZERTY keyboard + mouse heatmap with hover tooltips (exact press count, percentage of total input, and daily average since `created_at`).
  * Clean minimalist styling without clutter or destructive reset buttons.