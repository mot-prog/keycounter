#!/usr/bin/env bash
# install.sh — deploy keycounter from this repo to the user's system.
# Safe to re-run. Restarts the systemd --user service when a user bus is
# reachable, then removes legacy files ONLY after the data migration to
# ~/.local/share/keycounter/stats.json is verified.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SHARE="$HOME/.local/share/keycounter"
BIN="$HOME/.local/bin"
UNIT_DIR="$HOME/.config/systemd/user"
SVC="keycounter.service"
RT="${XDG_RUNTIME_DIR:-/tmp}"
LEGACY_SESSION="$RT/keycounter_session.json"
LEGACY_PLAIN="$RT/keycounter_session"
LEGACY_CLI="$BIN/keycounter.py"
STATS="$SHARE/stats.json"

echo "== keycounter install (repo: $REPO)"

# Distro-aware package hints (cosmetic; this installer itself needs no OS-specific tool)
if command -v pacman >/dev/null 2>&1; then
  PKG_INSTALL="sudo pacman -S"; PYSIDE_PKG="python-pyside6"
elif command -v apt-get >/dev/null 2>&1; then
  PKG_INSTALL="sudo apt-get install"; PYSIDE_PKG="python3-pyside6"
elif command -v dnf >/dev/null 2>&1; then
  PKG_INSTALL="sudo dnf install"; PYSIDE_PKG="python3-pyside6"
elif command -v zypper >/dev/null 2>&1; then
  PKG_INSTALL="sudo zypper install"; PYSIDE_PKG="python3-pyside6"
else
  PKG_INSTALL="pip install --user"; PYSIDE_PKG="PySide6"
fi

mkdir -p "$SHARE" "$BIN" "$UNIT_DIR"

cp "$REPO/src/daemon.py"   "$SHARE/daemon.py"
cp "$REPO/src/tui.py"      "$SHARE/tui.py"
cp "$REPO/src/doctor.py"   "$SHARE/doctor.py"
cp "$REPO/src/gui.py"      "$SHARE/gui.py"
cp "$REPO/src/probe.py"    "$SHARE/probe.py"
cp "$REPO/src/keycounter.sh" "$BIN/keycounter"
chmod 755 "$BIN/keycounter"
cp "$REPO/keycounter.service" "$UNIT_DIR/$SVC"
chmod 644 "$SHARE/daemon.py" "$SHARE/tui.py" "$SHARE/doctor.py" "$SHARE/gui.py" "$SHARE/probe.py" "$UNIT_DIR/$SVC"
if python3 -c "import PySide6" >/dev/null 2>&1; then
  # Optional GUI (pacman -S python-pyside6): add a launcher to the app menu.
  mkdir -p "$HOME/.local/share/applications"
  sed "s|%h|$HOME|g" "$REPO/keycounter.desktop" > "$HOME/.local/share/applications/keycounter.desktop"
  echo "   GUI launcher installed (keycounter gui / app menu entry)."
else
  echo "   PySide6 not found — GUI skipped (optional: $PKG_INSTALL $PYSIDE_PKG)."
fi
echo "   files deployed."

bus_ok=0
if systemctl --user show-environment >/dev/null 2>&1; then
  bus_ok=1
fi

if [ "$bus_ok" = 1 ]; then
  systemctl --user daemon-reload
  systemctl --user enable "$SVC" >/dev/null 2>&1 || true
  systemctl --user restart "$SVC"
  sleep 2
  if [ -f "$STATS" ] && python3 -c "import json,sys; d=json.load(open(sys.argv[1])); sys.exit(0 if isinstance(d,dict) and 'keys' in d else 1)" "$STATS"; then
    if [ ! -f "$LEGACY_SESSION" ]; then
      # Migration ran: the daemon renamed the legacy file to *.migrated.
      rm -f "$LEGACY_SESSION.migrated" "$LEGACY_PLAIN" "$LEGACY_CLI"
      echo "   migration verified — legacy session file and prototype CLI removed."
    else
      echo "   NOTE: legacy session file still present (daemon may not have restarted"
      echo "   yet). It will be migrated on the next daemon start; nothing was deleted."
    fi
  else
    echo "   NOTE: stats.json not found/invalid yet — legacy files kept for safety."
  fi
  echo "   service: $(systemctl --user is-active "$SVC" || true)"
else
  echo "   No user systemd bus reachable from here (headless/container?)."
  echo "   Files deployed. On your desktop terminal run:"
  echo "       systemctl --user daemon-reload && systemctl --user restart $SVC"
  echo "   (or simply re-run this installer there for full setup + cleanup)"
fi

echo
echo "Next:  keycounter doctor && keycounter watch"
