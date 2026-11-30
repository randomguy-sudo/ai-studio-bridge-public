#!/usr/bin/env bash
# Emergency stop on macOS/Linux: kills any running Claude task, the worker and the tunnel,
# and blocks restarts until you run: python3 bridge/ctl.py clear-stop
root="$(cd "$(dirname "$0")" && pwd)"
if ( . "$root/find-python.sh" ) 2>/dev/null; then
  . "$root/find-python.sh"
  exec "$PY" -I "$root/bridge/ctl.py" stop
fi
# No Python found: set the STOP flag directly (the worker stops its Claude run and exits when it sees it)
mkdir -p "$root/state"
echo "Emergency stop at $(date) (set without Python)." >"$root/state/STOP"
[ -f "$root/state/tunnel.pid" ] && kill "$(cat "$root/state/tunnel.pid")" 2>/dev/null
pkill -f -- "--profile-dir $root/state/tunnel" || true
echo "STOP flag set and tunnel-client stopped. The worker ends its Claude run and exits within seconds."
