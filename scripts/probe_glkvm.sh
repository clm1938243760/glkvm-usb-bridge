#!/bin/sh
set -eu

echo "=== PYTHON ==="
python3 --version
python3 - <<'PY'
import importlib.util
for name in ["aiohttp", "yaml", "PIL", "evdev", "sqlite3", "ssl"]:
    print(name, bool(importlib.util.find_spec(name)))
PY

echo "=== HID ==="
ls -l /dev/hidg* 2>/dev/null || true
for f in /sys/kernel/config/usb_gadget/rockchip/functions/hid.*; do
  echo "--- $f"
  cat "$f/protocol" "$f/subclass" "$f/report_length" 2>/dev/null || true
  [ -f "$f/report_desc" ] && od -An -tx1 "$f/report_desc" | head -10
done

echo "=== USB LINKS ==="
for l in /sys/kernel/config/usb_gadget/rockchip/configs/*/*; do
  [ -L "$l" ] && echo "$l -> $(readlink "$l")"
done

echo "=== STARTUP ==="
grep -R "/etc/kvmd/user/scripts" /etc/init.d /etc/kvmd 2>/dev/null | head -20 || true
