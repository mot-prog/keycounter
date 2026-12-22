#!/usr/bin/env python3
"""keycounter GUI — PySide6 heatmap of the AZERTY 100% layout (ISO-105).

Reads the exact same persistent store as the TUI/daemon ($XDG_DATA_HOME/
keycounter/stats.json), so it needs no extra permissions and works while the
daemon runs. Optional dependency: pacman -S python-pyside6 (or pip install
PySide6). Renders keyboard + mouse panels; refreshes every 5 s.
"""

import os
import socket
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tui  # noqa: E402  (reuses MAIN/NAV/NUM rows, load_stats, since_line, human_travel)

try:
    from PySide6.QtCore import Qt, QTimer, QSocketNotifier
    from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
    from PySide6.QtWidgets import (QApplication, QLabel, QVBoxLayout, QWidget)
except ImportError:
    sys.stderr.write(
        "PySide6 is not installed. Arch: sudo pacman -S python-pyside6 — "
        "or in any venv: pip install PySide6. The TUI (keycounter show) works without it.\n")
    sys.exit(2)

UNIT = 30          # px per 1U key
GAP = 2            # px between caps and between rows
BG = QColor(22, 22, 30)
CAP = QColor(38, 38, 50)
CAP_EDGE = QColor(58, 58, 74)
TEXT = QColor(205, 212, 220)
TEXT_DIM = QColor(120, 126, 140)

# Press-flash feedback (v0.3.5): the daemon pushes live key names over a
# unix socket; each cap pulses white for this long after a press.
FLASH_S = 0.25


def press_socket_path():
    rd = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    return os.path.join(rd, "keycounter_press.sock")


class FlashTracker:
    """name -> last-press monotonic time, pruned to the flash window."""

    def __init__(self, flash_s=FLASH_S):
        self.flash_s = flash_s
        self.flashes = {}

    def press(self, name, now=None):
        self.flashes[name] = time.monotonic() if now is None else now

    def active(self, now=None):
        now = time.monotonic() if now is None else now
        self.flashes = {n: t for n, t in self.flashes.items()
                        if now - t < self.flash_s}
        return self.flashes

# Heat bands mirroring the TUI: blue -> green -> yellow -> red
BANDS = [(0.0, QColor(96, 165, 250)), (0.20, QColor(96, 165, 250)),
         (0.45, QColor(52, 211, 153)), (0.75, QColor(250, 204, 21)),
         (1.01, QColor(248, 81, 73))]


def heat(count, max_count):
    if count <= 0 or max_count <= 0:
        return None
    ratio = count / max_count
    for hi, col in BANDS:
        if ratio < hi:
            return col
    return BANDS[-1][1]


def rows_width(rows):
    return sum(w for _, _, w in rows) / 5.0


def _count_unit(count):
    if count >= 1_000_000:
        return count / 1_000_000, "M"
    if count >= 1_000:
        return count / 1_000, "k"
    return None, ""


def compact_count(count, decimal=True):
    """User-requested shorthand: 1000 -> '1k', 6452 -> '6.5k',
    1_300_000 -> '1.3M', 2_000_000 -> '2M'. decimal=False drops the
    fraction for caps too narrow even for it."""
    x, unit = _count_unit(count)
    if not unit:
        return str(count)
    if not decimal:
        return f"{int(x)}{unit}"
    return f"{x:.1f}{unit}".replace(f".0{unit}", unit)


def count_label(count, avail_px, font_for):
    """Return (text, QFont) whose rendered width fits avail_px.

    Exact comma form first (shrunk 8 -> 6 pt), then compact k/M ('6.5k',
    then '6k' on tight caps). NEVER clip: a right-aligned label wider than
    its keycap loses its LEADING digits on the left, which read as a wrong
    (much smaller) number while the cap color still tells the true story —
    the v0.3.3 bug: the user saw '1000 displayed as 000'."""
    _, unit = _count_unit(count)
    candidates = [f"{count:,}"]
    if unit:
        candidates += [compact_count(count), compact_count(count, decimal=False)]
    for text in candidates:
        for size in (8, 7, 6):
            f = font_for(size)
            if QFontMetrics(f).horizontalAdvance(text) <= avail_px:
                return text, f
    return compact_count(count, decimal=False), font_for(6)


class KeyboardPanel(QWidget):
    """Paints MAIN + NAV + NUM blocks with heat-filled keycaps."""

    def __init__(self, counts):
        super().__init__()
        self.counts = counts
        self.flash = None  # FlashTracker set by Window; None keeps paint safe
        self.font_for = lambda size: QFont("DejaVu Sans Mono", size, QFont.Weight.Bold)
        self.main_w = max(rows_width(r) for r in tui.MAIN_ROWS)
        self.nav_w = max(rows_width(r) for r in tui.NAV_ROWS)
        self.num_w = max(rows_width(r) for r in tui.NUM_ROWS)
        total_u = self.main_w + 2 + self.nav_w + 2 + self.num_w
        rows_n = max(len(tui.MAIN_ROWS), len(tui.NAV_ROWS), len(tui.NUM_ROWS))
        self.setFixedSize(int(total_u * UNIT + 2 * UNIT),
                          int(rows_n * (UNIT + GAP) + 2 * UNIT))
        self.label_font = QFont("DejaVu Sans Mono", 8)
        self.count_font = QFont("DejaVu Sans Mono", 8, QFont.Weight.Bold)

    def set_counts(self, counts):
        self.counts = counts
        self.update()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        max_c = max(self.counts.values(), default=0)
        x0_nav = int((self.main_w + 2) * UNIT)
        x0_num = int((self.main_w + 2 + self.nav_w + 2) * UNIT)
        for rows, x0 in ((tui.MAIN_ROWS, 0), (tui.NAV_ROWS, x0_nav), (tui.NUM_ROWS, x0_num)):
            self._paint_block(p, rows, x0, max_c)
        p.end()

    def _paint_block(self, p, rows, x0, max_c):
        y = UNIT // 2
        now = time.monotonic()
        flashes = self.flash.flashes if self.flash is not None else {}
        flash_s = self.flash.flash_s if self.flash is not None else FLASH_S
        for row in rows:
            x = x0
            for code, label, w in row:
                wpx = w / 5.0 * UNIT
                if code is not None:
                    rect = (x + GAP // 2, y + GAP // 2, wpx - GAP, UNIT - GAP)
                    count = int(self.counts.get(code, 0) or 0)
                    col = heat(count, max_c)
                    p.setPen(QPen(CAP_EDGE))
                    p.setBrush(col if col else CAP)
                    p.drawRoundedRect(*rect, 4, 4)
                    lx, ly, lw, lh = int(rect[0]), int(rect[1]), int(rect[2]), int(rect[3])
                    p.setPen(TEXT if count else TEXT_DIM)
                    p.setFont(self.label_font)
                    p.drawText(lx + 4, ly + 2, lw - 8, lh - 4,
                               int(Qt.AlignLeft | Qt.AlignTop), label)
                    if count:
                        p.setPen(QColor(15, 15, 20))
                        text, cf = count_label(count, lw - 6, self.font_for)
                        p.setFont(cf)
                        p.drawText(lx + 3, ly + 2, lw - 6, lh - 4,
                                   int(Qt.AlignRight | Qt.AlignBottom), text)
                    t = flashes.get(code)
                    if t is not None:
                        age = now - t
                        if age < flash_s:
                            alpha = int(210 * (1.0 - age / flash_s))
                            if alpha > 0:
                                p.setPen(QPen(QColor(255, 255, 255, alpha), 2))
                                p.setBrush(Qt.NoBrush)
                                p.drawRoundedRect(*rect, 4, 4)
                x += wpx
            y += UNIT + GAP


def mouse_line(mouse):
    buttons = mouse.get("buttons") or {}
    wheel = mouse.get("wheel") or {}
    clicks = sum(int(v) for v in buttons.values() if isinstance(v, int))
    if not clicks and not any(wheel.values()) and not mouse.get("travel_px"):
        return "Mouse: no mouse data yet (tracker keeps counting when you move)."
    b = lambda n: int(buttons.get(n, 0) or 0)
    w = lambda n: int(wheel.get(n, 0) or 0)
    return (f"Mouse:  {clicks:,} clicks  (L {b('BTN_LEFT'):,} · R {b('BTN_RIGHT'):,} · "
            f"M {b('BTN_MIDDLE'):,} · side {b('BTN_SIDE'):,}/{b('BTN_EXTRA'):,})   |   "
            f"scroll ▲{w('up'):,} ▼{w('down'):,} ◀{w('left'):,} ▶{w('right'):,}   |   "
            f"travel {tui.human_travel(int(mouse.get('travel_px') or 0)) or '0 px'}")


class Window(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("KeyCounter")
        self.setStyleSheet(f"QWidget {{ background: {BG.name()}; color: {TEXT.name()}; }}")
        lay = QVBoxLayout(self)
        self.header = QLabel()
        self.header.setFont(QFont("DejaVu Sans", 10))
        self.panel = KeyboardPanel({})
        self.mouse_lbl = QLabel()
        for w in (self.header, self.mouse_lbl):
            w.setWordWrap(True)
        lay.addWidget(self.header)
        lay.addWidget(self.panel, 0, Qt.AlignHCenter)
        lay.addWidget(self.mouse_lbl)
        self.flash = FlashTracker()
        self.panel.flash = self.flash
        self.flash_timer = QTimer(self)
        self.flash_timer.setInterval(50)  # <=20 fps, only while flashes alive
        self.flash_timer.timeout.connect(self._flash_tick)
        self.press_sock = None
        self.press_notifier = None
        self._press_connect()
        self.reload()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.reload)
        self._apply_refresh()
        self.timer.timeout.connect(self._apply_refresh)

    def _press_connect(self):
        try:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.connect(press_socket_path())
            s.setblocking(False)
            self.press_sock = s
            self.press_notifier = QSocketNotifier(s.fileno(), QSocketNotifier.Read, self)
            self.press_notifier.activated.connect(self._press_ready)
        except OSError:
            self.press_sock = None  # daemon older/absent: retry on next reload

    def _press_disconnect(self):
        if self.press_notifier is not None:
            self.press_notifier.activated.disconnect()
            self.press_notifier.deleteLater()
            self.press_notifier = None
        if self.press_sock is not None:
            try:
                self.press_sock.close()
            except OSError:
                pass
            self.press_sock = None

    def _press_ready(self):
        try:
            data = self.press_sock.recv(65536)
        except OSError:
            data = b""
        if not data:
            self._press_disconnect()
            return
        for name in data.decode(errors="replace").splitlines():
            if name:
                self.flash.press(name)
        if not self.flash_timer.isActive():
            self.flash_timer.start()
        self.panel.update()

    def _flash_tick(self):
        if not self.flash.active():
            self.flash_timer.stop()
        self.panel.update()

    def _apply_refresh(self):
        # watch_seconds from ~/.config/keycounter/config.json, re-read each tick
        self.timer.start(int(tui.read_app_config()["watch_seconds"] * 1000))

    def reload(self):
        if self.press_sock is None:
            self._press_connect()
        counts, created, source, mouse = tui.load_stats()
        total = sum(int(v) for v in counts.values() if isinstance(v, int))
        since = tui.since_line(created) or "no lifetime data yet"
        self.header.setText(
            f"KeyCounter {tui.APP_VERSION} · AZERTY 100% · {source}   |   {since}   |   "
            f"<b>{total:,}</b> key presses · {sum(1 for v in counts.values() if int(v) > 0)} unique keys")
        self.mouse_lbl.setText(mouse_line(mouse))
        self.panel.set_counts(counts)


def main():
    app = QApplication(sys.argv)
    win = Window()
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
