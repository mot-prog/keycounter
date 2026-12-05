#!/usr/bin/env python3
"""keycounter GUI — PySide6 heatmap of the AZERTY 100% layout (ISO-105).

Reads the exact same persistent store as the TUI/daemon ($XDG_DATA_HOME/
keycounter/stats.json), so it needs no extra permissions and works while the
daemon runs. Optional dependency: pacman -S python-pyside6 (or pip install
PySide6). Renders keyboard + mouse panels; refreshes every 5 s.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tui  # noqa: E402  (reuses MAIN/NAV/NUM rows, load_stats, since_line, human_travel)

try:
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtGui import QColor, QFont, QPainter, QPen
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


class KeyboardPanel(QWidget):
    """Paints MAIN + NAV + NUM blocks with heat-filled keycaps."""

    def __init__(self, counts):
        super().__init__()
        self.counts = counts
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
                        p.setFont(self.count_font)
                        p.drawText(lx + 3, ly + 2, lw - 6, lh - 4,
                                   int(Qt.AlignRight | Qt.AlignBottom), f"{count:,}")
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
        self.reload()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.reload)
        self._apply_refresh()
        self.timer.timeout.connect(self._apply_refresh)

    def _apply_refresh(self):
        # watch_seconds from ~/.config/keycounter/config.json, re-read each tick
        self.timer.start(int(tui.read_app_config()["watch_seconds"] * 1000))

    def reload(self):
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
