#!/usr/bin/env bash
# Start the bridge on macOS/Linux: the Claude worker and the OpenAI tunnel client, in the background. Safe to run twice.
set -euo pipefail
root="$(cd "$(dirname "$0")" && pwd)"
. "$root/find-python.sh"
if [ -f "$root/state/STOP" ]; then
  echo "The bridge is emergency-stopped. To allow it again: $PY -I $root/bridge/ctl.py clear-stop"
  exit 1
fi
if [ ! -f "$root/state/tunnel/claude-bridge.yaml" ]; then
  echo "No tunnel profile yet. Run ./setup-tunnel.sh tunnel_... first."
  exit 1
fi
tc="$root/bin/tunnel-client"
[ -x "$tc" ] || tc="$(command -v tunnel-client || true)"
[ -n "$tc" ] || { echo "tunnel-client not found in bin/ or on PATH (see README)."; exit 1; }
mkdir -p "$root/state"
# Worker: a lock file keeps it to one instance, so a second start just exits.
nohup "$PY" -I "$root/bridge/worker.py" >>"$root/state/worker.log" 2>&1 &
pidfile="$root/state/tunnel.pid"
if [ -f "$pidfile" ] && kill -0 "$(cat "$pidfile")" 2>/dev/null; then
  echo "tunnel-client already running (pid $(cat "$pidfile"))."
else
  nohup "$tc" run --profile claude-bridge --profile-dir "$root/state/tunnel" --log.file "$root/state/tunnel.log" \
    >/dev/null 2>&1 &
  echo $! >"$pidfile"
fi
sleep "${BRIDGE_START_WAIT:-6}"
if curl -fsS -o /dev/null --max-time 5 http://127.0.0.1:8765/readyz; then
  echo "Bridge running. Admin UI: http://127.0.0.1:8765/ui"
else
  echo "Worker started, but the tunnel isn't ready yet. Check http://127.0.0.1:8765/ui or state/tunnel.log"
fi
