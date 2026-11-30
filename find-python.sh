# Sourced by the other .sh scripts: sets $PY to the Python that runs the bridge.
# Order: config.json "python_exe" -> python3 on PATH -> python on PATH.
_bridge_root="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY=""
for _cand in python3 python; do
  if command -v "$_cand" >/dev/null 2>&1; then
    PY="$("$_cand" -c 'import json, sys
try:
    p = json.load(open(sys.argv[1], encoding="utf-8")).get("python_exe") or ""
except Exception:
    p = ""
print(p or sys.executable)' "$_bridge_root/config.json" 2>/dev/null)"
    break
  fi
done
if [ -z "$PY" ] || [ ! -x "$PY" ]; then
  echo "Python 3 not found. Install it, or set python_exe in config.json." >&2
  exit 1
fi
