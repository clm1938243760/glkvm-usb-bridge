#!/bin/sh
set -eu

ROOT=/userdata/rk_gateway
mkdir -p "$ROOT/state"
cd "$ROOT"

if [ -f "$ROOT/rk_gateway.pid" ]; then
  old_pid="$(cat "$ROOT/rk_gateway.pid" 2>/dev/null || true)"
  if [ -n "$old_pid" ] && kill -0 "$old_pid" 2>/dev/null; then
    echo "already running: $old_pid"
    exit 0
  fi
fi

PYTHONPATH="$ROOT/src" nohup python3 -m glkvm_gateway --config "$ROOT/config.yaml" \
  >"$ROOT/state/gateway.log" 2>&1 &
echo "$!" >"$ROOT/rk_gateway.pid"
echo "started: $(cat "$ROOT/rk_gateway.pid")"
