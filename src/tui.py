#!/usr/bin/env python3
"""keycounter TUI — AZERTY 100% (ISO-105) keyboard heatmap with lifetime totals.

Layout note: the key immediately right of AltGr is mapped to KEY_FN ("Fn").
On most keyboards Fn is handled by the embedded controller and emits no event
(or KEY_FN 0x1d0); the keycap then shows 0 with a small hardware note.
"""

import json
import os
import re
import shutil
import sys
from datetime import datetime

APP_VERSION = "0.3.2"


def _data_home():
    return os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")


def _runtime_dir():
    rd = os.environ.get("XDG_RUNTIME_DIR")
    return rd if rd and os.path.isdir(rd) else "/tmp"


DB_FILE = os.path.join(_data_home(), "keycounter", "stats.json")
LEGACY_SESSION_FILE = os.path.join(_runtime_dir(), "keycounter_session.json")

# Tunable latencies (shared with the daemon): press-to-display delay is roughly
# flush_seconds (daemon: how often memory counts hit disk) + watch_seconds
# (watch/GUI: how often they re-read the file). RAM usage is identical at any
# setting — only the write/read cadence changes.
CONFIG_FILE = os.path.join(
    os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"),
    "keycounter", "config.json")
CONFIG_LIMITS = {"flush_seconds": (0.1, 30.0), "watch_seconds": (0.2, 30.0)}
CONFIG_DEFAULTS = {"flush_seconds": 0.5, "watch_seconds": 0.5}


def read_app_config():
    """Config dict with clamped values; missing/broken file means defaults."""
    cfg = dict(CONFIG_DEFAULTS)
    try:
        with open(CONFIG_FILE, encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            for k, (lo, hi) in CONFIG_LIMITS.items():
                try:
                    cfg[k] = min(max(float(raw[k]), lo), hi)
                except (KeyError, TypeError, ValueError):
                    pass
    except (OSError, ValueError):
        pass
    return cfg

RESET = "\033[0m"
DIM = "\033[38;5;240m"
BOLD = "\033[1m"

MAIN_ROWS = [
    [
        ("KEY_ESC", "Esc", 5),
        (None, "", 3),
        ("KEY_F1", "F1", 5),
        ("KEY_F2", "F2", 5),
        ("KEY_F3", "F3", 5),
        ("KEY_F4", "F4", 5),
        (None, "", 3),
        ("KEY_F5", "F5", 5),
        ("KEY_F6", "F6", 5),
        ("KEY_F7", "F7", 5),
        ("KEY_F8", "F8", 5),
        (None, "", 3),
        ("KEY_F9", "F9", 5),
        ("KEY_F10", "F10", 5),
        ("KEY_F11", "F11", 5),
        ("KEY_F12", "F12", 5),
    ],
    [
        ("KEY_GRAVE", "²", 5),
        ("KEY_1", "& 1", 5),
        ("KEY_2", "é 2", 5),
        ("KEY_3", '" 3', 5),
        ("KEY_4", "' 4", 5),
        ("KEY_5", "( 5", 5),
        ("KEY_6", "- 6", 5),
        ("KEY_7", "è 7", 5),
        ("KEY_8", "_ 8", 5),
        ("KEY_9", "ç 9", 5),
        ("KEY_0", "à 0", 5),
        ("KEY_MINUS", ") °", 5),
        ("KEY_EQUAL", "= +", 5),
        ("KEY_BACKSPACE", "Bksp", 11),
    ],
    [
        ("KEY_TAB", "Tab", 8),
        ("KEY_Q", "A", 5),
        ("KEY_W", "Z", 5),
        ("KEY_E", "E", 5),
        ("KEY_R", "R", 5),
        ("KEY_T", "T", 5),
        ("KEY_Y", "Y", 5),
        ("KEY_U", "U", 5),
        ("KEY_I", "I", 5),
        ("KEY_O", "O", 5),
        ("KEY_P", "P", 5),
        ("KEY_LEFTBRACE", "^ ¨", 5),
        ("KEY_RIGHTBRACE", "$ £", 5),
        ("KEY_ENTER", "Enter", 8),
    ],
    [
        ("KEY_CAPSLOCK", "Caps", 9),
        ("KEY_A", "Q", 5),
        ("KEY_S", "S", 5),
        ("KEY_D", "D", 5),
        ("KEY_F", "F", 5),
        ("KEY_G", "G", 5),
        ("KEY_H", "H", 5),
        ("KEY_J", "J", 5),
        ("KEY_K", "K", 5),
        ("KEY_L", "L", 5),
        ("KEY_SEMICOLON", "M", 5),
        ("KEY_APOSTROPHE", "ù %", 5),
        ("KEY_BACKSLASH", "* µ", 5),
        ("KEY_ENTER", "Enter", 7),
    ],
    [
        ("KEY_LEFTSHIFT", "Shift", 6),
        ("KEY_102ND", "< >", 5),
        ("KEY_Z", "W", 5),
        ("KEY_X", "X", 5),
        ("KEY_C", "C", 5),
        ("KEY_V", "V", 5),
        ("KEY_B", "B", 5),
        ("KEY_N", "N", 5),
        ("KEY_M", "? ,", 5),
        ("KEY_COMMA", ". ;", 5),
        ("KEY_DOT", "/ :", 5),
        ("KEY_SLASH", "§ !", 5),
        ("KEY_RIGHTSHIFT", "RShift", 16),
    ],
    [
        ("KEY_LEFTCTRL", "Ctrl", 6),
        ("KEY_LEFTMETA", "Super", 6),
        ("KEY_LEFTALT", "Alt", 6),
        ("KEY_SPACE", "Space", 40),
        ("KEY_RIGHTALT", "AltGr", 6),
        ("KEY_FN", "Fn", 6),
        ("KEY_COMPOSE", "Menu", 6),
        ("KEY_RIGHTCTRL", "Ctrl", 6),
    ],
]

NAV_ROWS = [
    [("KEY_SYSRQ", "PrtSc", 5), ("KEY_SCROLLLOCK", "ScrLk", 5), ("KEY_PAUSE", "Pause", 5)],
    [("KEY_INSERT", "Ins", 5), ("KEY_HOME", "Home", 5), ("KEY_PAGEUP", "PgUp", 5)],
    [("KEY_DELETE", "Del", 5), ("KEY_END", "End", 5), ("KEY_PAGEDOWN", "PgDn", 5)],
    [(None, "", 17)],
    [(None, "", 5), ("KEY_UP", "Up", 5), (None, "", 5)],
    [("KEY_LEFT", "Left", 5), ("KEY_DOWN", "Down", 5), ("KEY_RIGHT", "Right", 5)],
]

NUM_ROWS = [
    [(None, "", 23)],
    [("KEY_NUMLOCK", "Num", 5), ("KEY_KPSLASH", "/", 5), ("KEY_KPASTERISK", "*", 5), ("KEY_KPMINUS", "-", 5)],
    [("KEY_KP7", "7", 5), ("KEY_KP8", "8", 5), ("KEY_KP9", "9", 5), ("KEY_KPPLUS", "+", 5)],
    [("KEY_KP4", "4", 5), ("KEY_KP5", "5", 5), ("KEY_KP6", "6", 5), ("KEY_KPPLUS", "+", 5)],
    [("KEY_KP1", "1", 5), ("KEY_KP2", "2", 5), ("KEY_KP3", "3", 5), ("KEY_KPENTER", "Ent", 5)],
    [("KEY_KP0", "0", 11), ("KEY_KPDOT", ".", 5), ("KEY_KPENTER", "Ent", 5)],
]

AZERTY_NAMES = {
    "KEY_Q": "A",
    "KEY_W": "Z",
    "KEY_A": "Q",
    "KEY_Z": "W",
    "KEY_SEMICOLON": "M",
    "KEY_M": ",",
    "KEY_COMMA": ";",
    "KEY_DOT": ":",
    "KEY_SLASH": "!",
    "KEY_102ND": "< >",
    "KEY_GRAVE": "²",
    "KEY_1": "& (1)",
    "KEY_2": "é (2)",
    "KEY_3": '" (3)',
    "KEY_4": "' (4)",
    "KEY_5": "( (5)",
    "KEY_6": "- (6)",
    "KEY_7": "è (7)",
    "KEY_8": "_ (8)",
    "KEY_9": "ç (9)",
    "KEY_0": "à (0)",
    "KEY_MINUS": ") (°)",
    "KEY_EQUAL": "= (+)",
    "KEY_APOSTROPHE": "ù (%)",
    "KEY_BACKSLASH": "* (µ)",
    "KEY_FN": "Fn",
}


def load_stats():
    """Return (counts, created_at_iso, source_label, mouse). Reads the
    persistent lifetime store; falls back to the legacy session file
    pre-migration. `mouse` is {} for legacy/no-data sources."""
    if os.path.exists(DB_FILE):
        try:
            with open(DB_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                counts = data.get("keys", {}) or {}
                created = data.get("created_at")
                mouse = {
                    "buttons": data.get("buttons") or {},
                    "wheel": data.get("wheel") or {},
                    "travel_px": int(data.get("travel_px") or 0),
                }
                return counts, created, "lifetime", mouse
        except (OSError, ValueError):
            pass
    if os.path.exists(LEGACY_SESSION_FILE):
        try:
            with open(LEGACY_SESSION_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            counts = data if isinstance(data, dict) else {}
            return counts, None, "legacy session (migration pending)", {}
        except (OSError, ValueError):
            pass
    return {}, None, "no data", {}


def since_line(created_iso):
    if not created_iso:
        return None
    try:
        dt = datetime.fromisoformat(created_iso)
    except ValueError:
        return None
    days = (datetime.now().astimezone().date() - dt.date()).days + 1
    return f"Tracking since {dt.date().isoformat()} \u2022 {days} day{'s' if days != 1 else ''}"


def heat_color(count, max_count):
    if count == 0 or max_count == 0:
        return DIM
    ratio = count / max_count
    if ratio < 0.20:
        return "\033[38;5;39m"
    if ratio < 0.45:
        return "\033[38;5;48m"
    if ratio < 0.75:
        return "\033[38;5;220m"
    return "\033[1;38;5;196m"


def fmt_count(val, width):
    if val >= 10000:
        text = f"{val // 1000}k"
    else:
        text = str(val)
    return text.rjust(width)[:width]


def render_row(row, counts, max_count):
    top = []
    mid1 = []
    mid2 = []
    bot = []
    for code, label, width in row:
        if code is None:
            spacer = " " * (width + 2)
            top.append(spacer)
            mid1.append(spacer)
            mid2.append(spacer)
            bot.append(spacer)
            continue
        val = counts.get(code, 0)
        color = heat_color(val, max_count)
        lbl = label.ljust(width)[:width]
        cnt = fmt_count(val, width)
        top.append(f"{color}┌{'─' * width}┐{RESET}")
        mid1.append(f"{color}│{lbl}│{RESET}")
        mid2.append(f"{color}│{cnt}│{RESET}")
        bot.append(f"{color}└{'─' * width}┘{RESET}")
    return "".join(top), "".join(mid1), "".join(mid2), "".join(bot)


def main_block_width():
    return max(sum(w + 2 for _, _, w in row) for row in MAIN_ROWS)


def engraved_footer(text, width):
    """Bottom bezel of the keyboard frame with the stamp engraved in it."""
    inner = f" {text} "
    if len(inner) > width - 4:
        inner = inner[: width - 4]
    dashes = width - 2 - len(inner)
    left = dashes // 2
    right = dashes - left
    return f"{DIM}╰{'─' * left}{inner}{'─' * right}╯{RESET}"


ANSI_RE = re.compile(r"\033\[[0-9;]*m")


def vlen(s):
    """Visible length (ANSI escapes don't occupy columns)."""
    return len(ANSI_RE.sub("", s))


def boxed_block(lines, width, title=None):
    """Box the given (possibly colored) lines to the given total width."""
    inner = width - 2
    if title is not None:
        head = f" {title} "
        out = [f"{DIM}┌{head}{'─' * max(0, inner - len(head))}┐{RESET}"]
    else:
        out = [f"{DIM}┌{'─' * inner}┐{RESET}"]
    for ln in lines:
        pad = " " * max(0, inner - 2 - vlen(ln))
        out.append(f"{DIM}│{RESET} {ln}{pad} {DIM}│{RESET}")
    out.append(f"{DIM}└{'─' * inner}┘{RESET}")
    return out


def human_travel(px):
    """Format the cursor odometer; ~96 dpi gives a rough physical distance."""
    if px <= 0:
        return None
    if px >= 1_000_000:
        human = f"{px / 1_000_000:.2f} Mpx"
    elif px >= 1000:
        human = f"{px / 1000:.1f} Kpx"
    else:
        human = f"{px} px"
    meters = px * 0.0254 / 96.0
    if meters >= 1000:
        dist = f"{meters / 1000:.2f} km"
    elif meters >= 1:
        dist = f"{meters:.0f} m"
    else:
        dist = f"{meters * 100:.0f} cm"
    return f"≈ {human} ≈ {dist} (odometer estimate @96 dpi)"


def mouse_widget(mouse, width):
    """Compact mouse stats panel rendered below the keyboard."""
    buttons = mouse.get("buttons") or {}
    wheel = mouse.get("wheel") or {}
    travel = int(mouse.get("travel_px") or 0)
    clicks = sum(int(v) for v in buttons.values() if isinstance(v, int))
    ticks = sum(int(v) for v in wheel.values() if isinstance(v, int))
    if not clicks and not ticks and travel <= 0:
        return []
    max_btn = max([int(v) for v in buttons.values() if isinstance(v, int)] + [0])

    def b(name, label):
        v = int(buttons.get(name, 0) or 0)
        return f"{label} {heat_color(v, max_btn)}{v:,}{RESET}"

    rows = [
        f"╭───╮   clicks   {' · '.join(b(n, l) for n, l in (('BTN_LEFT', 'L'), ('BTN_RIGHT', 'R'), ('BTN_MIDDLE', 'M'), ('BTN_SIDE', 'S1'), ('BTN_EXTRA', 'S2')))}",
        f"│ ▲ │   scroll   ▲ {int(wheel.get('up', 0) or 0):,} · ▼ {int(wheel.get('down', 0) or 0):,} · ◀ {int(wheel.get('left', 0) or 0):,} · ▶ {int(wheel.get('right', 0) or 0):,}",
        f"│L ▐ R│  travel   {human_travel(travel) or 'no motion recorded'}",
        "╰───╯",
    ]
    return boxed_block(rows, width, "Mouse")


def render():
    counts, created, source, mouse = load_stats()
    counts = {str(k): int(v) for k, v in counts.items() if str(v).lstrip("-").isdigit()}
    total = sum(counts.values())
    max_count = max(counts.values(), default=0)
    cols = shutil.get_terminal_size((140, 40)).columns

    show_nav = cols >= 120
    show_num = cols >= 148

    since = since_line(created)
    badge = f"{BOLD}KeyCounter{RESET} {DIM}v{APP_VERSION}{RESET} · AZERTY 100% · {DIM}{source}{RESET}"
    if since:
        badge += f"  |  {since}"
    print(f"{badge}  |  Total: {BOLD}{total:,}{RESET}  |  Unique keys: {BOLD}{len(counts)}{RESET}")
    print()

    for idx in range(len(MAIN_ROWS)):
        m_top, m_m1, m_m2, m_bot = render_row(MAIN_ROWS[idx], counts, max_count)
        line_top = m_top
        line_m1 = m_m1
        line_m2 = m_m2
        line_bot = m_bot

        if show_nav:
            n_top, n_m1, n_m2, n_bot = render_row(NAV_ROWS[idx], counts, max_count)
            line_top += "  " + n_top
            line_m1 += "  " + n_m1
            line_m2 += "  " + n_m2
            line_bot += "  " + n_bot

        if show_num:
            k_top, k_m1, k_m2, k_bot = render_row(NUM_ROWS[idx], counts, max_count)
            line_top += "  " + k_top
            line_m1 += "  " + k_m1
            line_m2 += "  " + k_m2
            line_bot += "  " + k_bot

        print(line_top)
        print(line_m1)
        print(line_m2)
        print(line_bot)

    footer_bits = []
    if since:
        footer_bits.append(since)
    footer_bits.append(f"{total:,} presses · {source}")
    print(engraved_footer("  ·  ".join(footer_bits), main_block_width()))

    if counts.get("KEY_FN", 0) == 0:
        print(f"{DIM}Fn: handled by keyboard firmware on most machines — it emits no kernel "
              f"event, so 0 is expected.{RESET}")

    mouse_lines = mouse_widget(mouse, main_block_width())
    if mouse_lines:
        print()
        for line in mouse_lines:
            print(line)

    if counts:
        top_keys = sorted(counts.items(), key=lambda x: x[1], reverse=True)[:5]
        formatted = ", ".join(
            f"{AZERTY_NAMES.get(k, k.replace('KEY_', ''))}: {v}" for k, v in top_keys
        )
        print(f"\n{BOLD}Top 5:{RESET} {formatted}")

    if not show_num:
        print(f"\n{DIM}(Widen terminal to at least 148 columns to display the right-side Numpad){RESET}")

    if source == "legacy session (migration pending)":
        print(f"{DIM}(Legacy volatile session file detected — it is migrated to the persistent "
              f"store automatically when keycounterd starts; run `keycounter doctor`){RESET}")


if __name__ == "__main__":
    if "--watch" in sys.argv[1:]:
        # Built-in watch: re-read config every tick, so `keycounter config
        # watch=0.3` takes effect live (no restart needed).
        import time
        try:
            while True:
                sys.stdout.write("\033[H\033[2J")
                render()
                sys.stdout.flush()
                time.sleep(read_app_config()["watch_seconds"])
        except KeyboardInterrupt:
            pass
    else:
        render()
