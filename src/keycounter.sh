#!/usr/bin/env bash
# keycounter — controller CLI for the keycounterd systemd --user service.
set -u

BASE="$HOME/.local/share/keycounter"
SVC="keycounter.service"
STATS="$BASE/stats.json"

cmd="${1:-show}"

case "$cmd" in
  start)
    systemctl --user start "$SVC" && echo "keycounter started."
    ;;
  stop)
    systemctl --user stop "$SVC" && echo "keycounter stopped."
    ;;
  restart)
    systemctl --user restart "$SVC" && echo "keycounter restarted."
    ;;
  status)
    systemctl --user status "$SVC" --no-pager
    ;;
  doctor)
    python3 "$BASE/doctor.py"
    ;;
  show)
    python3 "$BASE/tui.py"
    ;;
  gui)
    python3 "$BASE/gui.py"
    ;;
  watch)
    trap 'tput cnorm 2>/dev/null; exit 0' INT TERM
    tput civis 2>/dev/null || true
    python3 "$BASE/tui.py" --watch
    tput cnorm 2>/dev/null || true
    ;;
  probe)
    python3 "$BASE/probe.py" "${2:-20}"
    ;;
  config)
    python3 - "$HOME/.config/keycounter/config.json" "${@:2}" <<'PY'
import json, os, sys

path, pairs = sys.argv[1], sys.argv[2:]
ALIAS = {"flush": "flush_seconds", "watch": "watch_seconds"}
try:
    data = json.load(open(path, encoding="utf-8"))
    if not isinstance(data, dict):
        data = {}
except (OSError, ValueError):
    data = {}
if pairs:
    for kv in pairs:
        k, sep, v = kv.partition("=")
        if not sep:
            print(f"ignoring {kv!r} (expected key=value)")
            continue
        k = ALIAS.get(k, k)
        try:
            data[k] = float(v)
        except ValueError:
            print(f"ignoring {k}={v!r} (not a number)")
            continue
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
        f.write("\n")
    os.replace(tmp, path)
    print(f"wrote {path}")
    print("daemon picks flush_seconds up within ~1 s; watch and GUI pick "
          "watch_seconds on their next refresh.")
merged = {"flush_seconds": 0.5, "watch_seconds": 0.5}
merged.update({k: v for k, v in data.items() if k in merged and isinstance(v, (int, float))})
for k in sorted(merged):
    print(f"  {k} = {merged[k]}")
PY
    ;;
  reset)
    # Lifetime data is never wiped without an explicit confirmation flag.
    if [ "${2:-}" != "--confirm-wipe" ]; then
      echo "Refusing to erase lifetime key statistics — these are kept forever."
      echo
      echo "If you are absolutely sure, run:"
      echo "    keycounter reset --confirm-wipe"
      echo "A timestamped backup (stats.json.pre-wipe-YYYYMMDD-HHMMSS.json) is written first."
      exit 1
    fi
    systemctl --user stop "$SVC"
    python3 - "$STATS" <<'PY'
import json, os, shutil, sys, time

path = sys.argv[1]
if os.path.exists(path):
    shutil.copy2(path, path + ".pre-wipe-" + time.strftime("%Y%m%d-%H%M%S"))
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
else:
    data = {}
data.setdefault("version", 1)
data.setdefault("created_at", time.strftime("%Y-%m-%dT%H:%M:%S%z"))
data["keys"] = {}
os.makedirs(os.path.dirname(path), exist_ok=True)
tmp = path + ".tmp"
with open(tmp, "w", encoding="utf-8") as f:
    json.dump(data, f, ensure_ascii=False)
    f.flush()
    os.fsync(f.fileno())
os.replace(tmp, path)
print("Lifetime counters erased (backup kept, created_at preserved).")
PY
    systemctl --user start "$SVC"
    ;;
  *)
    echo "Usage: keycounter {start|stop|restart|status|doctor|show|gui|watch|probe [sec]|config [k=v ...]|reset --confirm-wipe}"
    exit 1
    ;;
esac
