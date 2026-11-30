#!/usr/bin/env bash
# One-time on macOS/Linux: create the tunnel-client profile for the bridge, then check it.
# Usage: ./setup-tunnel.sh tunnel_xxxxxxxx
# Needs the runtime key file from the README. This script never reads or prints the key.
set -euo pipefail
root="$(cd "$(dirname "$0")" && pwd)"
tid="${1:-}"
if ! [[ "$tid" =~ ^tunnel_[A-Za-z0-9]+$ ]]; then
  echo "Usage: ./setup-tunnel.sh tunnel_xxxxxxxx  (the ID from platform.openai.com -> Tunnels)"; exit 1
fi
. "$root/find-python.sh"
tc="$root/bin/tunnel-client"
[ -x "$tc" ] || tc="$(command -v tunnel-client || true)"
[ -n "$tc" ] || { echo "tunnel-client not found in bin/ or on PATH (see README)."; exit 1; }
key="$HOME/.config/tunnel-client/runtime.key"
[ -f "$key" ] || { echo "Missing $key. Save the runtime API key first (README)."; exit 1; }
chmod 600 "$key"
# tunnel-client splits its command on spaces, so neither path may contain one.
case "$root$PY" in *" "*) echo "Move the bridge to a folder without spaces (and use a Python path without spaces)."; exit 1;; esac
"$tc" init --sample sample_mcp_stdio_local --profile claude-bridge --profile-dir "$root/state/tunnel" \
  --tunnel-id "$tid" --control-plane-api-key-ref "file:$key" \
  --health-listen-addr 127.0.0.1:8765 \
  --mcp-command "$PY -I $root/bridge/mcp_server.py" --force
"$tc" doctor --profile claude-bridge --profile-dir "$root/state/tunnel" --explain
