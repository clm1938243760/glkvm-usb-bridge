#!/bin/sh
set -eu

ROOT=/userdata/rk_gateway
HOOK_DIR=/etc/kvmd/user/scripts
HOOK="$HOOK_DIR/S90rk-gateway"

mkdir -p "$HOOK_DIR"
cp "$ROOT/scripts/S90rk-gateway" "$HOOK"
chmod +x "$HOOK"
echo "installed: $HOOK"
