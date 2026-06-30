#!/bin/sh
set -eu

ROOT=/userdata/rk_gateway
if [ ! -f "$ROOT/rk_gateway.pid" ]; then
  echo "not running"
  exit 0
fi

pid="$(cat "$ROOT/rk_gateway.pid" 2>/dev/null || true)"
if [ -n "$pid" ]; then
  kill "$pid" 2>/dev/null || true
  waited=0
  while kill -0 "$pid" 2>/dev/null && [ "$waited" -lt 15 ]; do
    sleep 1
    waited=$((waited + 1))
  done
  if kill -0 "$pid" 2>/dev/null; then
    echo "still stopping: $pid" >&2
    exit 1
  fi
fi
rm -f "$ROOT/rk_gateway.pid"
echo "stopped"
