# Stop the bridge now (emergency stop): kills any running Claude task, the worker and the tunnel,
# and blocks restarts (including autostart) until you run: python bridge\ctl.py clear-stop
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
. "$root\find-python.ps1"
try { $py = Get-BridgePython -Root $root } catch { $py = $null }
if ($py) {
    & $py -I "$root\bridge\ctl.py" stop
} else {
    # No Python found: set the STOP flag directly (the worker stops its Claude run and exits when it sees it)
    New-Item -ItemType Directory -Force "$root\state" | Out-Null
    "Emergency stop at $(Get-Date -Format o) (set without Python)." | Set-Content "$root\state\STOP"
    Get-Process tunnel-client -ErrorAction SilentlyContinue | Where-Object { $_.Path -like "$root\bin\*" } | Stop-Process -Force
    Write-Host "STOP flag set and tunnel-client stopped. The worker ends its Claude run and exits within seconds."
}
